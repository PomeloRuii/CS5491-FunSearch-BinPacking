"""Run a separately approved paired block inside the original campaign journal."""
import argparse
import json
from pathlib import Path
from time import perf_counter

from phase3.live_pilot_v1 import runtime
from phase3.main_study_v1.controller import Campaign, MODES
from phase3.main_study_v1.journal import Journal, assert_budget, exclusive, grant, now, tree, usage
from phase3.main_study_v1.protocol import CALLS_PER_RUN, wave

from . import policy
from .safety import AutoAuthority, verify_backend, verify_sources


def maximum(first, last=None):
    """Compute upper-bound resource usage for remaining waves ``first..last``."""
    last = CALLS_PER_RUN if last is None else last
    count = last-first+1
    if not 1<=first<=last<=CALLS_PER_RUN:
        raise PermissionError('Automation wave range outside the frozen schedule')
    return dict(generation=3*count,containers=3*count,full=3*count,fingerprint=count)


def check_budget(campaign,pair,n,cost,controls):
    """Verify sequential prefix usage and enforce per-pair, normal, and total ceilings."""
    normal = campaign.normal_usage()
    pair_usage = usage(campaign.journal.pair(pair))
    if normal['generation'] != (pair*CALLS_PER_RUN+n-1)*len(MODES) or pair_usage['generation']!=(n-1)*len(MODES):
        raise PermissionError('Generation ledger differs from the completed matched prefix')
    limits = controls['budget']
    if campaign.audit_root.exists() or (campaign.root/'final_audit_request.json').exists():
        raise PermissionError('Audit state is outside normal automation')
    assert_budget(pair_usage,cost,limits['per_pair'])
    assert_budget(normal,cost,limits['normal'])
    assert_budget(normal,cost,limits['total'])
    return normal


def activation(campaign,controls,request,request_hash,pair,approval_path,generation_path):
    """Verify an exact clean checkpoint, then append a fresh operational attempt."""
    j = campaign.journal
    entries = j.lineage()
    if not entries or any(runtime.read(p)['attempt_id']==j.attempt for p in entries):
        raise PermissionError('An existing journal and fresh one-use attempt are required')
    current = j.next_wave(3,CALLS_PER_RUN)
    if current is None or current[0]!=pair or j.wave(*current).exists():
        raise PermissionError('Automation requires the next unopened wave of this pair')
    first = current[1]
    prior = runtime.read(entries[-1])
    checkpoint = j.snapshot()
    max_new = maximum(first)
    start_usage = check_budget(campaign,pair,first,max_new,controls)
    gen_hash = runtime.file_hash(generation_path)
    gen_receipt = runtime.read(generation_path)
    generation_grant = grant(generation_path,policy.BASE,'main_block_generation',j.binding,
                             attempt_id=gen_receipt['attempt_id'],pair=pair,maximum_requests=180)
    archived = j.pair(pair)/'generation_grant.json'
    if archived.exists():
        if runtime.read(archived)!=generation_grant:
            raise PermissionError('Generation approval is not the existing block grant')
    elif first!=1 or gen_receipt['attempt_id']!=j.attempt:
        raise PermissionError('A fresh separate generation grant for this pair is required')
    if pair==0 and not any(runtime.read(p).get('operational_policy_sha256')==request['operational_policy_sha256'] for p in entries):
        expected = controls['pair0_transition']
        if (prior['attempt_id']!=expected['previous_attempt_id'] or first!=expected['first_ordinal']
                or checkpoint!=expected['journal_sha256'] or start_usage!=expected['usage']
                or gen_hash!=expected['generation_grant_sha256']
                or runtime.file_hash(j.wave(0,2)/'closed.json')!=expected['wave2_closure_sha256']
                or prior.get('generation_grant')!=generation_grant):
            raise PermissionError('Pair 0 is not at the reviewed manual-to-automation checkpoint')
    auth = grant(approval_path,request_hash,'auto_source_execution',j.binding,
                 attempt_id=j.attempt,previous_attempt_id=prior['attempt_id'],pair=pair,
                 first_ordinal=first,last_ordinal=CALLS_PER_RUN,journal_sha256=checkpoint,
                 operational_policy_sha256=request['operational_policy_sha256'],
                 generation_grant_sha256=gen_hash,maximum=max_new,
                 normal_only=True,audits_authorized=False,heldout_authorized=False,
                 generation_reaffirmed=True,residual_risks_acknowledged=True)
    approved = auth['receipt']
    if (any(type(approved['maximum'][k]) is not int for k in max_new)
            or any(approved[k] is not True for k in ('normal_only','generation_reaffirmed','residual_risks_acknowledged'))
            or any(approved[k] is not False for k in ('audits_authorized','heldout_authorized'))):
        raise PermissionError('Automation budget or consent flags are not exact')
    # Replay the three existing histories from real receipts before any live I/O.
    if first>1:
        for mode in MODES:
            campaign.reconstruct(pair,first,mode)
    backend = verify_backend(controls['safety'],[dict(image=i) for i in controls['safety']['images'].values()])
    path = j.attempts/f'{len(entries):03d}-{j.attempt}.json'
    runtime.durable(path,dict(**j.binding,index=len(entries),previous_sha256=runtime.file_hash(entries[-1]),
                         attempt_id=j.attempt,predecessor=prior['attempt_id'],timestamp=now(),
                         interrupted_state_sha256=checkpoint,interruption_to_continuation_seconds=None,
                         observed_service_downtime_seconds=None,
                         recovery_scope=dict(pair=pair,ordinal=first,phase='automation_transition'),
                         operational_policy_sha256=request['operational_policy_sha256'],
                         automation_executable_sha256=request_hash,activation=auth,backend=backend,start_usage=start_usage))
    return path


def evaluate_wave(campaign,controls,pair,n,transition,pre_generation_policy_seconds=0.0):
    """Issue an archived exact-source decision and run sealed normal worker logic."""
    j = campaign.journal
    folder = campaign.current(pair,n)
    scope = campaign.scope(pair,n)
    activation_row = j.active()
    direct = activation_row['activation']['receipt']
    if (runtime.file_hash(j.lineage()[-1])!=transition or direct['pair']!=pair
            or not direct['first_ordinal']<=n<=direct['last_ordinal']):
        raise PermissionError('Active automation authority differs')
    if (folder/'workers').exists() or list(folder.glob('evaluate.*.json')) or any(
            (folder/mode/'terminal.json').exists() for mode in MODES):
        raise PermissionError('Automation never re-enters a claimed evaluation')
    start = perf_counter()
    generated = {mode:campaign.generated(folder,mode,scope) for mode in wave(pair,n)['order']}
    if any(r is None for r in generated.values()):
        raise PermissionError('Unsealed or incomplete wave generation')
    policy_time = perf_counter()-start
    reconstruction, arms = {}, {}
    for mode in MODES:
        t = perf_counter()
        arms[mode] = campaign.reconstruct(pair,n,mode)
        reconstruction[mode] = perf_counter()-t
    checks_started = perf_counter()
    saved, checks = verify_sources(campaign,pair,n,folder,scope,generated,arms,controls['safety'])
    slots = saved['dispatch_slots']
    cost = dict(generation=0,containers=len(slots),full=sum(s['task']['allow_full'] for s in slots),
                fingerprint=sum(s['task']['action']=='fused' for s in slots))
    assert_budget(dict(generation=0,containers=0,full=0,fingerprint=0),cost,maximum(n,n))
    before = campaign.normal_usage()
    if before['generation']!=(pair*CALLS_PER_RUN+n)*len(MODES):
        raise PermissionError('Unexpected consumed generation count')
    used = {k:v-activation_row['start_usage'][k] for k,v in before.items()}
    assert_budget(used,cost,direct['maximum'])
    assert_budget(before,cost,controls['budget']['normal'])
    assert_budget(usage(j.pair(pair)),cost,controls['budget']['per_pair'])
    backend = verify_backend(controls['safety'],slots)
    # Archive format is compatible with v1.1 receipt-only reconstruction.
    # No standalone manual source grant is created for reuse by the old CLI.
    receipt = dict(**scope,kind='main_source_execution',origin='auto_source_execution',
                   approved=True,attempt_id=j.attempt,manifest_sha256=runtime.file_hash(folder/'source_request.json'),
                   recorded_at_utc=now(),user_authorization_verbatim=direct['user_authorization_verbatim'],
                   residual_risks_acknowledged=True,activation_sha256=transition,
                   operational_policy_sha256=activation_row['operational_policy_sha256'],exact_slots=slots,
                   static_source_checks=checks,maximum_new_usage=cost,backend=backend)
    j.stage(folder,'evaluate',pair=pair,ordinal=n)
    approval_record = folder/f'execution_approval.{j.attempt}.json'
    runtime.durable(approval_record,dict(origin='auto_source_execution',receipt=receipt,sha256=runtime.digest(receipt)))
    policy_time += perf_counter()-checks_started
    authority = AutoAuthority(folder/'workers',slots,saved['approved_representatives'],
                              campaign.root,campaign.normal_limit,approval_record)
    pool = folder/'pool.json'
    with runtime.evaluation_guard() as observer:
        for mode,(row,req,gen) in generated.items():
            campaign.evaluate_mode(folder,scope,mode,row,req,gen,pool,arms[mode],authority,reconstruction[mode])
    after = campaign.normal_usage()
    delta = {k:v-before[k] for k,v in after.items()}
    assert_budget(dict.fromkeys(cost,0),delta,cost)
    timings = {m:runtime.read_bound(folder/m/'timing.json',**scope,mode=m,timing_incomplete=False) for m in MODES}
    active = sum(t['evaluation_active_seconds'] for t in timings.values())
    path = folder/'closed.json'
    close_start = perf_counter()
    runtime.durable(path,dict(**scope,status='closed',attempt_id=j.attempt,timestamp=now(),files=tree(folder),
                    previous_closure_sha256=saved['previous_closure_sha256'],observer=observer,timing=timings,
                    authorization_pause_seconds=0.0,post_authorization_wait_seconds=0.0,recovered_timing=False,
                    operational_policy_sha256=activation_row['operational_policy_sha256'],
                    automation_activation_sha256=transition,automatic_policy_seconds=policy_time,
                    pre_generation_policy_seconds=pre_generation_policy_seconds,
                    evaluation_host_wall_seconds=perf_counter()-start,method_evaluation_active_seconds=active,
                    normal_usage=after))
    runtime.durable(folder.parent/f'closure_timing_{n:02d}.json',
                    dict(**scope,closure_sha256=runtime.file_hash(path),closure_write_seconds=perf_counter()-close_start,
                         evaluation_through_closure_seconds=perf_counter()-start))
    j.closed(folder)
    return path


def run_block(campaign,controls,request,expected,pair,approval,generation_approval):
    """Activate automation for one pair and execute all remaining waves sequentially."""
    j = campaign.journal
    started = perf_counter()
    path = activation(campaign,controls,request,expected,pair,approval,generation_approval)
    transition = runtime.file_hash(path)
    direct = runtime.read(path)['activation']['receipt']
    evidence = j.root/'automation'/j.attempt
    evidence.mkdir(parents=True,exist_ok=False)
    runtime.durable(evidence/'started.json',dict(**j.binding,attempt_id=j.attempt,activation_sha256=transition,
                    pair=pair,first_ordinal=direct['first_ordinal'],activation_seconds=perf_counter()-started,timestamp=now()))
    phase,n = 'generation',direct['first_ordinal']
    try:
        for n in range(direct['first_ordinal'],direct['last_ordinal']+1):
            phase = 'generation'
            wave_start = perf_counter()
            if j.next_wave(3,CALLS_PER_RUN)!=(pair,n) or j.wave(pair,n).exists():
                raise PermissionError('Next automatic wave is not clean and unopened')
            if (runtime.file_hash(j.lineage()[-1])!=transition
                    or runtime.file_hash(generation_approval)!=direct['generation_grant_sha256']):
                raise PermissionError('Automation or generation approval changed')
            check_budget(campaign,pair,n,maximum(n,n),controls)
            pre_generation_policy_seconds = perf_counter()-wave_start
            campaign.generation(pair,n,generation_approval)
            phase = 'evaluation'
            closure = evaluate_wave(campaign,controls,pair,n,transition,pre_generation_policy_seconds)
            closed = runtime.read(closure)
            progress = dict(pair=pair,ordinal=n,closure_sha256=runtime.file_hash(closure),
                            automatic_policy_seconds=closed['automatic_policy_seconds'],normal_usage=closed['normal_usage'],
                            pre_generation_policy_seconds=closed['pre_generation_policy_seconds'],
                            status='closed')
            runtime.durable(evidence/f'wave_{n:02d}.json',progress)
            print(json.dumps(progress),flush=True)
        phase = 'block_close'
        result = evidence/'completed.json'
        runtime.durable(result,dict(**j.binding,pair=pair,last_ordinal=n,normal_usage=campaign.normal_usage(),
                        activation_sha256=transition,status='completed',timestamp=now()))
        return result
    except BaseException as exc:
        runtime.durable(evidence/'stopped.json',dict(**j.binding,pair=pair,ordinal=n,phase=phase,
                        activation_sha256=transition,timestamp=now(),error_type=type(exc).__name__,error=str(exc),
                        no_retry=True))
        raise


def main():
    """CLI entry point for automated paired-block execution."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('verify','status','run'))
    parser.add_argument('--expected-sha256',required=True)
    parser.add_argument('--pair',type=int,choices=(0,1,2))
    parser.add_argument('--attempt-id')
    parser.add_argument('--approval',type=Path)
    parser.add_argument('--generation-approval',type=Path)
    args = parser.parse_args()
    plan,controls,request = policy.verify(args.expected_sha256)
    if args.action=='verify':
        print('PASS: inactive normal-only automation seal')
        return
    binding = dict(main_manifest_sha256=policy.BASE,protocol_sha256=request['protocol_sha256'])
    root = policy.executable.protocol.HERE/'local_runs'/policy.BASE
    if not root.is_dir():
        raise PermissionError('Original campaign does not exist; automation cannot initialize a campaign')
    journal = Journal(root,binding,args.attempt_id or 'read-only-status')
    if args.action=='status':
        latest = runtime.read(journal.lineage()[-1])
        gap = journal.next_wave(3,CALLS_PER_RUN)
        evidence = root/'automation'/latest['attempt_id']
        result = runtime.read(evidence/'stopped.json') if (evidence/'stopped.json').exists() else None
        print(json.dumps(dict(journal_sha256=journal.snapshot(),next_wave=gap,attempt_id=latest['attempt_id'],
                              open_wave_has_state=bool(gap and journal.wave(*gap).exists()),stopped=result),indent=2))
        return
    if args.pair is None or not args.attempt_id or not args.approval or not args.generation_approval:
        raise PermissionError('Explicit paired automation and generation approvals required')
    # The lock is the same file the v1.1 controller uses.
    with exclusive(root.parent/(policy.BASE+'.lock')):
        result = run_block(Campaign(journal,plan),controls,request,args.expected_sha256,args.pair,args.approval,args.generation_approval)
    print(result,runtime.file_hash(result))


if __name__=='__main__':
    main()

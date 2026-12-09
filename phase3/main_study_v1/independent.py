"""Final audit gate, using the frozen development-only sample and worker scopes."""
from collections import Counter
from time import perf_counter

from phase3.live_pilot_v1 import run, runtime
from static_policy import validate

from .journal import assert_budget, grant, now, usage
from .operations import MainAuthority, Runner, slot
from .protocol import CALLS_PER_RUN, SKIP_TYPES, select_audit_events


def audit_request(campaign):
    """Sample six deterministic skip events per pair (18 total) and freeze audit slots."""
    j=campaign.journal
    if j.next_wave(3,CALLS_PER_RUN) is not None:
        raise PermissionError('All 180 matched waves must close before audit')
    events, sources, coverage=[],{},[]
    for pair in range(3):
        eligible=[]
        for n in range(1,CALLS_PER_RUN+1):
            folder=j.wave(pair,n)
            scope=campaign.scope(pair,n)
            row,_,_=campaign.generated(folder,'s2_n16',scope)
            if row['status']=='static_valid_pending_execution_approval':
                sources[pair,row['candidate_id']]=(row,scope,folder/'pool.json')
            outcome=runtime.read_bound(folder/'s2_n16/terminal.json',**scope,mode='s2_n16')['outcome']
            if outcome['status'] in SKIP_TYPES:
                event={k:outcome[k] for k in ('candidate_id','matched_representative_id','status',
                                              'island_id','best_before','selected_island_best_before')}
                eligible.append(dict(event,pair=pair,ordinal=n))
        selected=select_audit_events(pair,eligible)
        coverage.append(dict(pair=pair,eligible=dict(Counter(e['status'] for e in eligible)),
                             sampled=dict(Counter(e['status'] for e in selected))))
        events.extend(selected)
    unique={}
    for event in events:
        for id_key,hash_key in (('candidate_id','source_sha256'),('matched_representative_id','representative_sha256')):
            row,scope,pool=sources[event['pair'],event[id_key]]
            key=row['source_sha256']
            event[hash_key]=key
            unique.setdefault(key,(row,scope,pool))
    slots=[]
    for row,scope,pool in unique.values():
        for role in ('audit_full','validation_vector'):
            slots.append(slot(campaign.settings,row,scope,role,pool))
    cost=dict(generation=0,containers=len(slots),full=len(unique),fingerprint=len(unique))
    assert_budget(usage(campaign.audit_root),cost,campaign.audit_limit)
    assert_budget(campaign.normal_usage(),cost,campaign.plan['budget']['total'])
    return dict(**campaign.binding,schema='main-final-independent-audit-request-v1',approved=False,
                last_normal_closure_sha256=runtime.file_hash(j.wave(2,CALLS_PER_RUN)/'closed.json'),
                dispatch_slots=slots,events=events,coverage=coverage,maximum=cost,
                changes_search_database=False,heldout_access=False)


def prepare_audit(campaign):
    """Build and durably write the unapproved independent audit request after wave 60."""
    path=campaign.root/'final_audit_request.json'
    runtime.durable(path,audit_request(campaign))
    return path


def compare(event, full, vectors):
    """Compute candidate-vs-representative fitness deltas, vector diffs, and island/global margins."""
    a,b=event['source_sha256'],event['representative_sha256']
    fa,fb=full[a],full[b]
    va,vb=vectors[a],vectors[b]
    differences=None
    if va is not None and vb is not None:
        if va['state_ids']!=vb['state_ids'] or len(va['state_ids'])!=256:
            raise RuntimeError('Audit vector state order differs')
        differences=[dict(position=i,state_id=state,candidate_bin=x,representative_bin=y)
                     for i,(state,x,y) in enumerate(zip(va['state_ids'],va['decisions'],vb['decisions']),1) if x!=y]
    score=fa['score'] if fa is not None else None
    global_margin=None if score is None else score-event['best_before']
    island_margin=None if score is None else score-event['selected_island_best_before']
    family_deltas=None if fa is None or fb is None else {
        k:fa['scores_per_group'][k]-fb['scores_per_group'][k] for k in fa['scores_per_group']}
    return dict(event,complete=fa is not None and fb is not None and differences is not None,
                candidate_runtime_valid=fa is not None,representative_runtime_valid=fb is not None,
                validity_disagreement=(fa is None)!=(fb is None),
                audited_fitness=score,representative_fitness=None if fb is None else fb['score'],
                score_delta=None if fa is None or fb is None else score-fb['score'],
                family_score_deltas=family_deltas,
                validation_disagreement_count=None if differences is None else len(differences),
                disagreement_locations=differences,global_margin=global_margin,island_margin=island_margin,
                missed_global_improvement=None if global_margin is None else global_margin>1e-9,
                potential_island_improvement=None if island_margin is None else island_margin>1e-9)


def execute_audit(campaign, approval_path, expected):
    """Run 24 full + 24 validation containers across sampled skips without altering search DBs."""
    path=campaign.root/'final_audit_request.json'
    if runtime.file_hash(path)!=expected:
        raise PermissionError('Final audit manifest seal differs')
    authorized=grant(approval_path,expected,'main_independent_audit',campaign.binding,
                     attempt_id=campaign.journal.attempt)
    request=audit_request(campaign)
    if runtime.read(path)!=request:
        raise PermissionError('Audit sample, source scopes or normal history differs')
    with runtime.evaluation_guard() as observer:
        run.verify_images(request)
        bank=runtime.read(runtime.PROJECT/campaign.settings['validation_bank_path'])
        if runtime.digest(bank)!=campaign.settings['validation_bank_canonical_sha256'] or len(bank['validation'])!=256:
            raise PermissionError('Frozen validation bank differs')
        root=campaign.audit_root
        root.mkdir(exist_ok=False)
        runtime.durable(root/'started.json',dict(**campaign.binding,attempt_id=campaign.journal.attempt,
                        manifest_sha256=expected,approval=authorized,timestamp=now()))
        start=perf_counter()
        slots=request['dispatch_slots']
        authority=MainAuthority(root/'workers',slots,{},root,campaign.audit_limit,root/'started.json')
        full,vectors={},{}
        lifecycles=0.0
        for scope in slots:
            pair,n,cid=scope['pair'],scope['ordinal'],scope['source_id']
            folder=campaign.journal.wave(pair,n)
            row,_,_=campaign.generated(folder,'s2_n16',campaign.scope(pair,n))
            candidate=runtime.load_candidate(folder/'pool.json',row)
            parsed,_=validate(candidate.text,row['expected_name'],row['finish_reason'])
            vector=scope['role']=='validation_vector'
            worker=Runner(scope['image'],authority,scope['configuration'],{} if vector else campaign.groups,
                          bank['validation'] if vector else [])
            worker.select(cid)
            record=worker.run_task(candidate,parsed,scope['task']['action'],dict(fallback='F0'),[],True)
            worker.barrier()
            (vectors if vector else full)[scope['source_sha256']]=record['result'] if record['status']=='ok' else None
            lifecycles+=record['total_seconds']
        if campaign.journal.next_wave(3,CALLS_PER_RUN) is not None:
            raise PermissionError('Normal history changed during audit')
        findings=[compare(event,full,vectors) for event in request['events']]
        coverage=[dict(row,completed=dict(Counter(e['status'] for e in findings if e['pair']==row['pair'] and e['complete'])))
                  for row in request['coverage']]
        result=root/'closed.json'
        runtime.durable(result,dict(**campaign.binding,status='completed',manifest_sha256=expected,
                        findings=findings,coverage=coverage,usage=usage(root),observer=observer,
                        lifecycle_seconds=lifecycles,host_wall_seconds=perf_counter()-start,
                        normal_unchanged=True,changes_search_database=False))
        return result

"""Separately approved final test evaluation; never imports test values at startup."""

import argparse
from pathlib import Path
from time import perf_counter
import json

from phase3.live_pilot_v1 import runtime, run
from phase3.main_study_auto_v1 import policy
from phase3.main_study_auto_v1.safety import verify_backend
from phase3.main_study_v1.audit_slot_v1 import AuditAuthority
from phase3.main_study_v1.journal import exclusive, grant, now, tree, usage
from phase3.state_policy_v2.transport import verify_namespaces
from candidate_runner import CandidateRunner
from replay import accepted_full
from static_policy import validate
from . import freeze
from .worker import VERSION, validate_groups, task

STATE = freeze.HERE/'local_run'
KIND = 'main_final_heldout_v1'


def source_task(scope):
    """Load and hash-verify one held-out incumbent candidate from its wave pool."""
    pool=runtime.PROJECT/scope['pool_file']
    row, = [r for r in runtime.read(pool)['candidates'] if r['mode']==scope['original_method']
            and r['candidate_id']==scope['source_id']]
    candidate=runtime.load_candidate(pool,row)
    parsed, _=validate(candidate.text,scope['expected_name'],row['finish_reason'])
    from hashlib import sha256
    body=run.cm.rename_function_calls(parsed.body,parsed.function_name,'priority')
    if (row['source_sha256']!=scope['source_sha256'] or row['source_file']!=scope['source_file']
            or runtime.file_hash(pool)!=scope['pool_sha256'] or sha256(body.encode()).hexdigest()!=scope['body_sha256']):
        raise PermissionError('Final incumbent source/body binding differs')
    return candidate, parsed


def resolve_all(request):
    """Validate the 9-incumbent cohort, 8 unique dispatch slots, and source bindings."""
    if (len(request['cohort'])!=9 or len(request['dispatch_slots'])!=8
            or request['maximum']!=freeze.MAXIMUM):
        raise PermissionError('Held-out cohort or task ceiling differs')
    scopes=request['dispatch_slots']
    if len({s['slot_id'] for s in scopes})!=8:
        raise PermissionError('Held-out task IDs are not unique')
    authority=AuditAuthority(STATE/'workers',scopes,{},STATE,freeze.MAXIMUM,STATE/'started.json')
    tasks=[]
    for scope in scopes:
        if scope['task']!=task(request['data']) or scope['image']!=request['image'] or scope['role']!='heldout_full':
            raise PermissionError('Held-out image or full-only task contract differs')
        if authority.select_slot(scope['slot_id'])!=scope:
            raise PermissionError('Held-out slot resolution differs')
        candidate, parsed=source_task(scope)
        authority.check_source(candidate)
        tasks.append((scope,candidate,parsed))
    by_id={s['slot_id']:s for s in scopes}
    for member in request['cohort']:
        selected=by_id.get(member['slot_id'])
        if (selected is None or selected['source_sha256']!=member['source_sha256']
                or selected['body_sha256']!=member['body_sha256']):
            raise PermissionError('Incumbent-to-task provenance differs')
    return authority,tasks


def incumbent_results(request,results):
    """Project 8 container task scores onto the 9-member incumbent provenance table."""
    return [dict(member,heldout_fitness=results[member['slot_id']]['score'],
                 heldout_mean_bins={g:-v for g,v in results[member['slot_id']]['scores_per_group'].items()})
            for member in request['cohort']]


def load_test_data(request):
    """Call only after the new exact grant has been verified and durably claimed."""
    path=runtime.PROJECT/request['heldout_path']
    raw=path.read_bytes()
    from hashlib import sha256
    if sha256(raw).hexdigest()!=request['data']['file_sha256']:
        raise PermissionError('Original held-out file hash differs')
    groups=json.loads(raw)
    validate_groups(groups,request['data'])
    return groups


class HeldoutRunner(CandidateRunner):
    """Container runner executing full-only evaluations on the sealed held-out split."""
    def __init__(self,image,authority,groups):
        """Initialize runner with pinned held-out image, authority, and test groups."""
        self.authority,self.groups=authority,groups
        super().__init__(image)

    def _require_candidate_permission(self,candidate):
        """Verify incumbent source provenance before dispatching a held-out container."""
        self.authority.check_source(candidate)

    def _request_payload(self,candidate,parsed,body,job_id,body_hash):
        """Attach held-out task specification and test groups to the container payload."""
        return dict(job_id=job_id,body=body,body_sha256=body_hash,
                    task=self.task,groups=self.groups)

    def run_full(self,candidate,parsed):
        """Reserve one held-out slot, run the 10-second container, and check namespaces."""
        scope=self.authority.active
        self.task=dict(scope['task'],representatives=[])
        self.authority.reserve(candidate,self.image,self.task)
        record=self.run_candidate(candidate,parsed,10)
        record['bound_task']=self.task
        record['full_evaluation_started']=any(m.get('stage')=='full_evaluation_started'
                                             for m in record.get('worker_messages',[]))
        try:
            if record.get('body_sha256')!=scope['body_sha256']:
                raise RuntimeError('Held-out result body differs')
            verify_namespaces(record,self.task)
            result=record.get('result',{})
            if (result.get('task')!=self.task or result.get('worker_version')!=VERSION
                    or result.get('fingerprint_invocations')!=0
                    or record['container_state'].get('OOMKilled')
                    or record['container_state']['ExitCode']!=0
                    or not accepted_full(record,self.groups)):
                raise RuntimeError('Held-out worker invalid, incomplete or failed')
        finally:
            self.authority.terminal(record)
        return record


def approval_scope(request):
    """Extract the exact approval-binding dictionary from a held-out request."""
    return dict(attempt_id=freeze.ATTEMPT,maximum=freeze.MAXIMUM,
        original_archive_sha256=request['original_archive_sha256'],
        heldout_values_authorized=True,residual_risks_acknowledged=True,
        changes_search_database=False)


def execute(request,expected,approval):
    """Verify held-out grant, load test data, evaluate 8 unique incumbents, and seal results."""
    authorized=grant(approval,expected,KIND,dict(main_protocol_sha256=request['main_protocol_sha256']),
                     **approval_scope(request))
    consent=authorized['receipt']
    if (consent['heldout_values_authorized'] is not True or consent['residual_risks_acknowledged'] is not True
            or consent['changes_search_database'] is not False
            or any(type(v) is not int for v in consent['maximum'].values())):
        raise PermissionError('Explicit held-out consent and exact ceilings required')
    if STATE.exists():
        raise PermissionError('Held-out authority already claimed; no retry')
    authority,tasks=resolve_all(request)
    _,safety,_=policy.verify(freeze.AUTOMATION)
    config=dict(safety['safety'],images={'heldout':request['dispatch_slots'][0]['image']})
    backend=verify_backend(config,request['dispatch_slots'])
    if runtime.digest(tree(freeze.MAIN))!=request['original_archive_sha256']:
        raise PermissionError('Original study archive differs')
    STATE.mkdir(exist_ok=False)
    runtime.durable(STATE/'started.json',dict(attempt_id=freeze.ATTEMPT,manifest_sha256=expected,
        approval=authorized,backend=backend,timestamp=now()))
    start=perf_counter()
    current=None
    try:
        groups=load_test_data(request)
        for scope,candidate,parsed in tasks:
            body=run.cm.rename_function_calls(parsed.body,parsed.function_name,'priority')
            wire=dict(job_id='size-preflight',body=body,body_sha256=scope['body_sha256'],
                      task=dict(scope['task'],representatives=[]),groups=groups)
            if len((json.dumps(wire,ensure_ascii=False)+'\n').encode())>65536:
                raise PermissionError('Held-out payload exceeds original transport bound')
        results={}
        with runtime.evaluation_guard() as observer:
            for scope,candidate,parsed in tasks:
                current=scope['slot_id']
                authority.select_slot(current)
                runner=HeldoutRunner(scope['image'],authority,groups)
                record=runner.run_full(candidate,parsed)
                from container_runner import cli
                remaining=cli(runner.docker,['ps','--all','--quiet','--filter',
                                              'name=^/'+record['container_name']+'$']).stdout.strip()
                if remaining or not record['cleanup_verified']:
                    raise RuntimeError('Held-out cleanup uncertain')
                results[current]=record['result']
        if authority.completed!=[s['slot_id'] for s,_,_ in tasks]:
            raise PermissionError('Held-out task receipts incomplete or reordered')
        if runtime.digest(tree(freeze.MAIN))!=request['original_archive_sha256']:
            raise PermissionError('Original search or audit histories changed')
        consumed=usage(STATE)
        if consumed!=freeze.MAXIMUM:
            raise PermissionError('Held-out accounting differs from the eight tasks')
        rows=incumbent_results(request,results)
        result=STATE/'closed.json'
        runtime.durable(result,dict(status='completed',manifest_sha256=expected,cohort=rows,
            usage=consumed,observer=observer,wall_seconds=perf_counter()-start,
            original_archive_unchanged=True,changes_search_database=False))
        return result
    except BaseException as exc:
        runtime.durable(STATE/'stopped.json',dict(status='stopped',slot_id=current,error_type=type(exc).__name__,
            error=str(exc),no_retry=True,timestamp=now()))
        raise


def main():
    """CLI entry point for held-out evaluation."""
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('verify','run'))
    parser.add_argument('--expected-sha256',required=True)
    parser.add_argument('--approval',type=Path)
    args=parser.parse_args()
    request=freeze.verify(args.expected_sha256)
    with exclusive(freeze.HERE/'heldout.lock'):
        if args.action=='verify':
            resolve_all(request)
            print('PASS: nine incumbent records and eight full-evaluation slots; no test data loaded')
        else:
            if args.approval is None:
                raise PermissionError('Separate held-out source/data-bound authorization required')
            path=execute(request,args.expected_sha256,args.approval)
            print(path,runtime.file_hash(path))


if __name__=='__main__':
    main()


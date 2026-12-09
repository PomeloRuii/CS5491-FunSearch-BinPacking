"""Bound model transport and worker authority for the main controller."""
import json
from time import perf_counter
from urllib import error, request

from phase3.live_pilot_v1 import run, runtime
from phase3.state_policy_v2.transport import Authority, Runner
from static_policy import validate

from .journal import assert_budget, now, usage


def generate(directory, scope, pending, config, candidate_id, payload):
    """Reserve once before HTTP. Incomplete reservations are never replayed."""
    out=dict(**scope,candidate_id=candidate_id,origin='ollama',expected_name=pending['expected_name'],source_sha256=None,
             sampling_seed=config.seed,api_attempts=1,status='request_failed')
    mark=directory/'transport_attempt_started.json'
    runtime.durable(mark,dict(**scope,timestamp=now(),payload_sha256=runtime.digest(payload)))
    start=perf_counter()
    try:
        req=request.Request(config.base_url+'/chat/completions',
                            data=json.dumps(payload,ensure_ascii=False,allow_nan=False).encode(),
                            headers={'Content-Type':'application/json'})
        opener=request.build_opener(request.ProxyHandler({}),runtime.NoRedirect())
        try:
            with opener.open(req,timeout=config.request_timeout_seconds) as reply:
                raw=reply.read(runtime.MAX_RESPONSE_BYTES+1)
                out['http_status']=reply.status
        except error.HTTPError as exc:
            (directory/'raw_http_response.bin').write_bytes(exc.read(runtime.MAX_RESPONSE_BYTES+1))
            out.update(http_status=exc.code,http_seconds=perf_counter()-start,
                       raw_response_sha256=runtime.file_hash(directory/'raw_http_response.bin'))
            raise
        out['http_seconds']=perf_counter()-start
        parsing=perf_counter()
        (directory/'raw_http_response.bin').write_bytes(raw)
        out['raw_response_sha256']=runtime.file_hash(directory/'raw_http_response.bin')
        if len(raw)>runtime.MAX_RESPONSE_BYTES:
            raise ValueError('Response exceeds sealed limit')
        value=json.loads(raw)
        runtime.durable(directory/'response.json',value)
        choices=value.get('choices',[])
        if len(choices)!=1 or value.get('model')!=config.model:
            raise ValueError('Unexpected model or response structure')
        choice=choices[0]
        message=choice['message']
        source=message['content']
        if not isinstance(source,str) or message.get('tool_calls') or message.get('function_call'):
            raise ValueError('Unexpected assistant message')
        path=directory/'source.py.txt'
        path.write_bytes(source.encode())
        out.update(usage=value.get('usage'),response_id=value.get('id'),finish_reason=choice.get('finish_reason'),
                   source_file=path.relative_to(runtime.PROJECT).as_posix(),source_sha256=runtime.file_hash(path),
                   response_parse_seconds=perf_counter()-parsing)
        static_start=perf_counter()
        try:
            _, static=validate(source,pending['expected_name'],out['finish_reason'])
            out.update(status='static_valid_pending_execution_approval',static=static)
        except (ValueError,SyntaxError) as exc:
            out.update(status='static_rejected',failure_reason=str(exc))
        out['static_seconds']=perf_counter()-static_start
    except Exception as exc:
        out.update(failure_type=type(exc).__name__,failure_reason=str(exc))
    finally:
        out['generation_seconds']=perf_counter()-start
        runtime.durable(directory/'candidate.json',out)
    return out


def slot(settings, row, context, role, pool):
    """Construct a bound container dispatch slot and task spec for a valid candidate."""
    candidate=runtime.load_candidate(pool,row)
    parsed,_=validate(candidate.text,row['expected_name'],row['finish_reason'])
    body=run.cm.rename_function_calls(parsed.body,parsed.function_name,'priority')
    from hashlib import sha256
    mode=row['mode']
    scope=dict(**context,configuration=mode if role=='normal' else 'independent_audit/'+role,
               source_id=row['candidate_id'],role=role,source_file=row['source_file'],
               source_sha256=row['source_sha256'],expected_name=row['expected_name'],
               body_sha256=sha256(body.encode()).hexdigest(),pool_sha256=runtime.file_hash(pool),
               task=run.task(settings,role,mode),
               image=(run.image(settings,mode) if role=='normal' else settings['images'][
                   'validation' if role=='validation_vector' else 'development_s0']))
    return dict(scope,slot_id=runtime.digest(scope))


class MainAuthority(Authority):
    """Reuse exact source/body and representative transport guards."""
    def __init__(self, root, slots, reps, budget_root, ceiling, approval_record=None):
        """Verify execution approval, reserve wave directory, and bind active slots."""
        self.root=root
        self.slots=slots
        self.reps=reps
        self.pending=None
        self.completed=[]
        self.active=None
        self.budget_root=budget_root
        self.ceiling=ceiling
        self.approval_record=approval_record

    def check_source(self,candidate):
        """Verify candidate source/body hashes and static status against the active slot."""
        if self.active is None:
            raise PermissionError('No reviewed slot for this source')
        self.request={'pool_sha256':self.active['pool_sha256']}
        super().check_source(candidate)

    def reserve(self,candidate,image,task):
        """Claim exclusive dispatch reservation for the active slot before container launch."""
        if self.approval_record is None or self.approval_record.parent!=self.root.parent:
            raise PermissionError('No local phase approval bound to this dispatch')
        assert_budget(usage(self.budget_root),dict(generation=0,containers=1,full=int(task['allow_full']),
                      fingerprint=int(task['action']!='full')),self.ceiling)
        self.root.mkdir(exist_ok=True)
        super().reserve(candidate,image,task)
        runtime.durable(self.pending/'authority.json',dict(slot_id=self.active['slot_id'],
                        approval_file=self.approval_record.name,approval_sha256=runtime.file_hash(self.approval_record)))

    def prior_result(self):
        """Authenticated worker receipt for offline registration recovery only."""
        if self.active is None:
            return None
        path=self.root/self.active['slot_id']
        if not path.exists():
            return None
        dispatch=runtime.read_bound(path/'dispatch.json',scope=self.active,status='reserved_no_retry')
        evidence=runtime.read_bound(path/'authority.json',slot_id=self.active['slot_id'])
        approvals={p.name:p for p in self.root.parent.glob('execution_approval.*.json')}
        approved=approvals.get(evidence['approval_file'])
        if approved is None or runtime.file_hash(approved)!=evidence['approval_sha256']:
            raise PermissionError('Recovered worker authorization differs')
        archive=runtime.read(approved)['receipt']
        if (archive.get('kind')!='main_source_execution' or archive.get('approved') is not True
                or archive.get('residual_risks_acknowledged') is not True
                or archive.get('manifest_sha256')!=runtime.file_hash(self.root.parent/'source_request.json')):
            raise PermissionError('Recovered worker authorization does not cover this manifest')
        task=dict(self.active['task'],representatives=self.reps.get(self.active['configuration'],[])
                  if self.active['task']['action']=='fused' else [])
        if dispatch['task']!=task:
            raise PermissionError('Recovered dispatch differs from original scope')
        return runtime.read_bound(path/'result.json',cleanup_verified=True,image=self.active['image'],
                                  body_sha256=self.active['body_sha256'],bound_task=task)

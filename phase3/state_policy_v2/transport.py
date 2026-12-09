"""Future image-bound one-use transport; default inactive draft cannot execute.

Uses existing disposable-container restrictions verbatim. No transport runs at
import. No permit or approval file is minted by this implementation.
"""
import hashlib
import json
import os
from pathlib import Path

from .replay import checked_terminal
from .freeze import PROJECT, file_hash
from .states import digest
from phase3.fused_followup_v1.recovery_v1_1.windows_popen_guard import validate_popen
from candidate_runner import CandidateRunner
from static_policy import validate
from replay import accepted_full


def durable(path, value):
    """Write JSON atomically to a brand-new file with fsync durability."""
    with path.open('x',encoding='utf-8') as stream:
        stream.write(json.dumps(value,indent=2,allow_nan=False)+'\n');stream.flush();os.fsync(stream.fileno())


def verify_request(path, expected, require_complete=True):
    """Validate sealed execution request hash, budget limits, and control file digests."""
    if file_hash(path) != expected:
        raise PermissionError('Exact request seal differs')
    request = json.loads(Path(path).read_text())
    if require_complete and (request.get('complete') is not True or request.get('executable') is not True):
        raise PermissionError('Inactive draft lacks pinned, runtime-validated new images; no execution possible')
    if request['retries'] != 0 or request['parallelism'] != 1 or request['deadline_seconds'] != 10 or request['heldout_access'] is not False or request['model_calls'] != 0 or request['main_campaign_enabled'] is not False:
        raise PermissionError('Finite restrictions differ')
    if request['limits'] != dict(containers=264,full=254,fingerprint=222):
        raise PermissionError('Ceilings changed without review')
    slots = request['dispatch_slots']
    if len({s['slot_id'] for s in slots}) != len(slots):
        raise PermissionError('Duplicate task slots')
    for slot in slots:
        if slot['slot_id'] != digest({k:v for k,v in slot.items() if k!='slot_id'}):
            raise PermissionError('Source/task seal differs')
        if require_complete and (not slot['image'] or not slot['image'].startswith('sha256:')):
            raise PermissionError('Missing image binding')
        if (slot['counts_full']!=slot['task']['allow_full']
                or slot['counts_fingerprint']!=(slot['task']['action'] in ('fused','fingerprint'))):
            raise PermissionError('Declared budget differs from operations')
        if slot['role']=='audit_full' and slot['task']['action']!='full':
            raise PermissionError('Full audit must not imply an extra fingerprint')
    actual = dict(containers=len(slots),full=sum(s['counts_full'] for s in slots),fingerprint=sum(s['counts_fingerprint'] for s in slots))
    if any(actual[k] > request['limits'][k] for k in actual):
        raise PermissionError('Operation budget exceeded')
    if actual != request['limits']:
        raise PermissionError('Exact finite task reconciliation differs')
    for rel,expected_hash in request['control_sha256'].items():
        target=(PROJECT/rel).resolve()
        if not target.is_relative_to(PROJECT) or file_hash(target)!=expected_hash:
            raise PermissionError('Implementation/input seal differs: '+rel)
    return request


def verify_namespaces(record,task):
    """Confirm worker telemetry reports isolated single-use namespaces matching task branches."""
    finished=[m for m in record.get('worker_messages',[]) if m.get('stage')=='worker_finished']
    if len(finished)!=1 or finished[0].get('independent_namespaces') is not True:
        raise RuntimeError('Missing/aliased worker namespace evidence')
    full=record.get('full_evaluation_started',False)
    value=record.get('result',{})
    fp=task['action'] in ('fused','fingerprint') and task['coverage_supported']
    expected=int(fp)+int(full)
    if finished[0].get('namespace_creations')!=expected or expected<1:
        raise RuntimeError('Unexpected namespace/branch count')
    if value and (value.get('namespace_creations')!=expected or value.get('independent_namespaces') is not True):
        raise RuntimeError('Result and namespace stages disagree')


class Authority:
    """One-use slot authority binding source/image approvals to container dispatches."""
    def __init__(self, request_path, expected, approval_path):
        """Claim an approved execution manifest and create exclusive dispatch state."""
        self.request=verify_request(request_path,expected)
        approval=json.loads(Path(approval_path).read_text())
        if (approval.get('approved') is not True or approval.get('manifest_sha256')!=expected
                or not approval.get('user_authorization_verbatim') or not approval.get('recorded_at_utc')
                or approval.get('residual_risks_acknowledged') is not True):
            raise PermissionError('New finite source/image-bound explicit approval required')
        self.root=Path(request_path).parent/'dispatch_state'/expected
        self.root.mkdir(parents=True,exist_ok=False)
        durable(self.root/'campaign_started.json',dict(status='consumed_no_resume',manifest_sha256=expected))
        self.slots=self.request['dispatch_slots'];self.pending=None;self.completed=[];self.active=None;self.reps={}

    def select(self,configuration,source_id):
        """Select the unique dispatch slot matching ``configuration`` and ``source_id``."""
        if self.pending is not None:
            raise RuntimeError('Uncertain prior dispatch; no continuation')
        found=[s for s in self.slots if s['configuration']==configuration and s['source_id']==source_id]
        self.active=found[0] if len(found)==1 else None

    def check_source(self,candidate):
        """Verify candidate origin, finish reason, and exact source SHA-256 against the slot."""
        slot=self.active
        if (slot is None or candidate.finish_reason!='stop'
                or hashlib.sha256(candidate.text.encode()).hexdigest()!=slot['source_sha256']
                or file_hash(PROJECT/slot['source_file'])!=slot['source_sha256']):
            raise PermissionError('Unapproved/substituted source')
        if slot['role']!='trusted' and (candidate.origin!='ollama'
                or candidate.response_metadata.get('artifact_manifest_sha256')!=self.request['pool_sha256']):
            raise PermissionError('Frozen model-source provenance differs')
        if slot['role']=='trusted' and candidate.origin!='trusted_fixture':
            raise PermissionError('Trusted origin substituted')

    def reserve(self,candidate,image,task):
        """Persist a no-retry dispatch reservation after checking image, task, and reps."""
        self.check_source(candidate);slot=self.active
        if image!=slot['image'] or {k:v for k,v in task.items() if k!='representatives'}!=slot['task']:
            raise PermissionError('Task/image substitution')
        expected=self.reps.setdefault(slot['configuration'],[]) if task['action']=='fused' else []
        if slot.get('trusted_representatives') is not None:expected=slot['trusted_representatives']
        if task['representatives']!=expected:
            raise PermissionError('Cross-arm/unaccepted representative contamination')
        directory=self.root/slot['slot_id'];directory.mkdir(exist_ok=False)
        durable(directory/'dispatch.json',dict(scope=slot,task=task,status='reserved_no_retry'))
        self.pending=directory

    def terminal(self,record):
        """Record the terminal worker receipt and release the active slot reservation."""
        if self.pending is None:raise RuntimeError('Missing reservation')
        durable(self.pending/'result.json',record)
        self.completed.append(self.active['slot_id']);self.pending=None

    def accept(self,candidate_id,record,groups):
        """Verify a completed evaluation record before updating representative state."""
        if not accepted_full(record,groups):raise RuntimeError('Unverified result cannot register representative')
        value=record['result']
        if value.get('fingerprint_valid'):
            reps=self.reps.setdefault(self.active['configuration'],[])
            if not any(r['decisions']==value['decisions'] for r in reps):
                reps.append(dict(candidate_id=candidate_id,decisions=value['decisions']))


class Runner(CandidateRunner):
    """Host-side ``CandidateRunner`` bound to a one-use :class:`Authority`."""
    offline=False
    def __init__(self, image, authority, configuration, groups, states):
        # Caller must verify pinned image metadata and observer before creating
        # this runner. Incomplete drafts cannot instantiate an Authority at all.
        """Bind Docker image, authority ledger, configuration name, dataset, and states."""
        self.authority=authority;self.configuration=configuration;self.data={'development':groups}
        self.states=states;self.task=None;self.records=[]
        super().__init__(image)

    def select(self,cid):
        """Delegate slot selection for candidate ID ``cid`` to the authority."""
        self.authority.select(self.configuration,cid)
    def check_candidate(self,candidate):
        """Verify candidate source provenance against the active authority slot."""
        self.authority.check_source(candidate)
    def _require_candidate_permission(self,candidate):
        """Enforce authority source verification prior to container launch."""
        self.check_candidate(candidate)
    def _request_payload(self,candidate,parsed,body,job_id,body_hash):
        """Assemble the JSON worker payload carrying candidate body, hash, and task."""
        return dict(job_id=job_id,body=body,body_sha256=body_hash,task=self.task)

    def run_task(self,candidate,parsed,action,setting,representatives,coverage_supported):
        """Reserve authority, invoke the isolated container, and verify terminal namespaces."""
        self.check_candidate(candidate)
        slot=self.authority.active
        validate(candidate.text,slot['expected_name'],candidate.finish_reason)
        if slot['task']['action']!=action or slot['task']['fallback']!=setting['fallback'] or slot['task']['coverage_supported']!=coverage_supported:
            raise PermissionError('Setting outside task slot')
        self.task=dict(slot['task'],representatives=representatives if action=='fused' else [])
        self.authority.reserve(candidate,self.image,self.task)
        record=self.run_candidate(candidate,parsed,10)
        record['bound_task']=self.task
        try:
            if record.get('body_sha256')!=slot['body_sha256']:raise RuntimeError('Body seal differs')
            stages=[m for m in record.get('worker_messages',[]) if m.get('kind')=='task_stage']
            record['full_evaluation_started']=any(m.get('stage')=='full_evaluation_started' for m in stages)
            verify_namespaces(record,self.task)
            checked_terminal(record,self.task,self.states,self.data['development'])
        finally:self.authority.terminal(record)
        self.records.append(record)
        return record

    def accept(self,cid,record):
        """Forward accepted candidate receipts to the authority for accounting."""
        self.authority.accept(cid,record,self.data['development'])

    def barrier(self):
        """Ensure no pending reservation remains open before advancing to the next task."""
        if self.authority.pending is not None:raise RuntimeError('Uncertain reservation')
        if any(r.get('cleanup_verified') is not True for r in self.records):raise RuntimeError('Cleanup uncertain')
        from container_runner import cli
        current=set(cli(self.docker,['ps','--all','--format','{{.Names}}']).stdout.splitlines())
        if current & {r['container_name'] for r in self.records}:raise RuntimeError('Container cleanup incomplete')
        for slot in self.authority.completed:
            if not (self.authority.root/slot/'dispatch.json').is_file() or not (self.authority.root/slot/'result.json').is_file():
                raise RuntimeError('Missing terminal receipt')

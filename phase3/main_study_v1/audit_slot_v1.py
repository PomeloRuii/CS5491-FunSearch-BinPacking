"""Audit-only continuation of the sealed main study, keyed by exact slot ID."""

import argparse
from collections import Counter
from hashlib import sha256
from pathlib import Path
from time import perf_counter

from phase3.live_pilot_v1 import run, runtime
from phase3.main_study_auto_v1 import policy
from phase3.main_study_auto_v1.safety import verify_backend
from static_policy import validate

from . import independent, protocol
from .controller import Campaign
from .journal import Journal, assert_budget, exclusive, grant, now, tree, usage
from .operations import MainAuthority, Runner


HERE = Path(__file__).resolve().parent
ROOT = HERE / 'local_runs' / policy.BASE
SEAL = HERE / 'inactive_audit_executable_slot_v1.json'
OLD_DRAFT = ROOT.parent / 'independent_audit_authorization_review' / 'inactive_independent_audit_grant.json'
OLD_DRAFT_SHA256 = 'f6f3d327ca33de61b13a50b8473de4e5e09ba78f9cca3c4c847e103b3fac9c9d'
MANIFEST_SHA256 = '0b69deb638636f0a7224e1d9dd80892136c7c040876d920fd451e5a073d432ba'
AUTOMATION_SHA256 = 'abfeacde05e6f8b3b27f74e6d9bc154f0f62ab8c7fb0fe679cf5380bca53492e'
JOURNAL_SHA256 = '7c5b412ff3485c23d53b654d8c66ccf1711a76b3d77fccd327fb0d5152bb66f9'
PREDECESSOR = 'main-auto-pair2-01'
AUDIT_ATTEMPT = 'main-independent-audit-slot-v1-01'
APPROVAL_KIND = 'main_independent_audit_slot_v1'
MAXIMUM = dict(generation=0, containers=48, full=24, fingerprint=24)


def manifest(root):
    """Assemble the independent-audit request pinning 48 container slots and 0 model calls."""
    path = root / 'final_audit_request.json'
    if runtime.file_hash(path) != MANIFEST_SHA256:
        raise PermissionError('Frozen audit manifest seal differs')
    return runtime.read(path)


def executable_request():
    """Build the unapproved audit-slot executable wrapper with pinned source hashes."""
    plan, controls, base_request = policy.verify(AUTOMATION_SHA256)
    manifest(ROOT)
    if runtime.file_hash(OLD_DRAFT) != OLD_DRAFT_SHA256:
        raise PermissionError('Previous inactive audit authorization differs')
    files = (HERE / 'audit_slot_v1.py', HERE / 'test_audit_slot_v1.py')
    settings = plan['shared_settings']
    images = {role: settings['images'][role] for role in ('development_s0', 'validation')}
    return dict(schema='cs5491-independent-audit-executable-slot-v1', approved=False,
                entrypoint='phase3.main_study_v1.audit_slot_v1', automation_executable_sha256=AUTOMATION_SHA256,
                main_manifest_sha256=policy.BASE, protocol_sha256=base_request['protocol_sha256'],
                manifest_sha256=MANIFEST_SHA256, previous_inactive_authorization_sha256=OLD_DRAFT_SHA256,
                journal_sha256=JOURNAL_SHA256, attempt_id=PREDECESSOR, audit_attempt_id=AUDIT_ATTEMPT,
                approval_kind=APPROVAL_KIND, maximum=MAXIMUM,
                controls={p.relative_to(runtime.PROJECT).as_posix(): runtime.file_hash(p) for p in files},
                safety=dict(controls['safety'], images=images,
                            validation_bank_sha256=settings['validation_bank_canonical_sha256']),
                generation_authorized=False, heldout_access=False, changes_search_database=False,
                retries=0, parallelism=1)


def verify_executable(expected):
    """Verify the audit-slot executable wrapper and underlying audit request hashes."""
    if not expected or runtime.file_hash(SEAL) != expected:
        raise PermissionError('Audit executable seal differs')
    sealed = runtime.read(SEAL)
    if sealed != executable_request():
        raise PermissionError('Audit controls or authorization scope differ')
    return sealed


class AuditAuthority(MainAuthority):
    """Keep the original worker/receipt checks and replace only audit selection."""

    def select_slot(self, slot_id):
        """Select the unique audit dispatch slot matching ``slot_id``."""
        self.active = None
        if self.pending is not None or slot_id in self.completed:
            raise PermissionError('Audit slot already used or prior reservation uncertain')
        matches = [scope for scope in self.slots if scope['slot_id'] == slot_id]
        if len(matches) != 1:
            raise PermissionError('Audit slot must resolve to exactly one manifest entry')
        scope = matches[0]
        if slot_id != runtime.digest({k: v for k, v in scope.items() if k != 'slot_id'}):
            raise PermissionError('Audit slot identity does not match its scope')
        self.active = scope
        return scope


def preflight(campaign, request, authority):
    """Resolve every source, canonical body and task before any reservation."""
    j = campaign.journal
    j.active()
    if campaign.audit_root.exists() or j.snapshot() != JOURNAL_SHA256:
        raise PermissionError('Audit already claimed or normal journal differs')
    if request != manifest(j.root) or request != independent.audit_request(campaign):
        raise PermissionError('Frozen audit sample or source/task scope differs')
    slots = request['dispatch_slots']
    if len(slots) != 48 or len({s['slot_id'] for s in slots}) != 48:
        raise PermissionError('Expected 48 unique audit slot IDs')
    cost = dict(generation=0, containers=len(slots),
                full=sum(s['task']['allow_full'] for s in slots),
                fingerprint=sum(s['task']['action'] == 'fingerprint' for s in slots))
    if cost != request['maximum'] or cost != MAXIMUM or len(request['events']) != 18:
        raise PermissionError('Frozen audit event or task budget differs')
    assert_budget(usage(campaign.audit_root), cost, campaign.audit_limit)
    assert_budget(campaign.normal_usage(), cost, campaign.plan['budget']['total'])
    settings = campaign.settings
    bank = runtime.read(runtime.PROJECT / settings['validation_bank_path'])
    if (runtime.digest(bank) != settings['validation_bank_canonical_sha256']
            or len(bank['validation']) != 256):
        raise PermissionError('Frozen validation bank differs')
    if runtime.digest(campaign.groups) != settings['development_canonical_sha256']:
        raise PermissionError('Frozen development dataset differs')

    tasks = []
    for expected_scope in slots:
        scope = authority.select_slot(expected_scope['slot_id'])
        if scope != expected_scope:
            raise PermissionError('Audit slot selected a different manifest scope')
        pair, ordinal = scope['pair'], scope['ordinal']
        folder = j.wave(pair, ordinal)
        row, _, _ = campaign.generated(folder, 's2_n16', campaign.scope(pair, ordinal))
        if (row['candidate_id'] != scope['source_id'] or row['source_file'] != scope['source_file']
                or row['source_sha256'] != scope['source_sha256'] or row['expected_name'] != scope['expected_name']):
            raise PermissionError('Audit source differs from its pair-local generation receipt')
        candidate = runtime.load_candidate(folder / 'pool.json', row)
        authority.check_source(candidate)
        parsed, _ = validate(candidate.text, row['expected_name'], row['finish_reason'])
        body = run.cm.rename_function_calls(parsed.body, parsed.function_name, 'priority')
        if sha256(body.encode()).hexdigest() != scope['body_sha256']:
            raise PermissionError('Audit canonical body differs from the slot')
        tasks.append((scope, candidate, parsed))
    return tasks, bank['validation']


def approval_scope(executable_sha256):
    """Extract the exact approval-binding dictionary from an audit request."""
    return dict(attempt_id=PREDECESSOR, audit_attempt_id=AUDIT_ATTEMPT,
                audit_executable_sha256=executable_sha256, journal_sha256=JOURNAL_SHA256,
                maximum=MAXIMUM, residual_risks_acknowledged=True, heldout_access=False,
                changes_search_database=False)


def execute(campaign, sealed, executable_sha256, approval_path):
    """Execute all 48 independent audit containers and seal ``audit_closed.json``."""
    authorized = grant(approval_path, MANIFEST_SHA256, APPROVAL_KIND, campaign.binding,
                       **approval_scope(executable_sha256))
    if (authorized['receipt']['residual_risks_acknowledged'] is not True
            or any(type(value) is not int for value in authorized['receipt']['maximum'].values())
            or any(authorized['receipt'][k] is not False for k in ('heldout_access', 'changes_search_database'))):
        raise PermissionError('Audit approval flags and budget must be exact')
    j = campaign.journal
    request = manifest(j.root)
    root = campaign.audit_root
    started = root / 'started.json'
    authority = AuditAuthority(root / 'workers', request['dispatch_slots'], {},
                               root, campaign.audit_limit, started)
    tasks, validation_states = preflight(campaign, request, authority)
    safety = sealed['safety']
    backend = verify_backend(safety, request['dispatch_slots'])
    if j.snapshot() != JOURNAL_SHA256 or root.exists():
        raise PermissionError('Audit inputs changed after preflight')
    with runtime.evaluation_guard() as observer:
        root.mkdir(exist_ok=False)
        runtime.durable(started, dict(**campaign.binding, attempt_id=j.attempt,
                        audit_attempt_id=AUDIT_ATTEMPT, manifest_sha256=MANIFEST_SHA256,
                        audit_executable_sha256=executable_sha256, approval=authorized,
                        verified_slots=len(tasks), backend=backend, timestamp=now()))
        start = perf_counter()
        full, vectors = {}, {}
        lifecycles = 0.0
        slot_id = None
        try:
            for scope, candidate, parsed in tasks:
                slot_id = scope['slot_id']
                authority.select_slot(slot_id)
                vector = scope['role'] == 'validation_vector'
                worker = Runner(scope['image'], authority, scope['configuration'],
                                {} if vector else campaign.groups, validation_states if vector else [])
                record = worker.run_task(candidate, parsed, scope['task']['action'], dict(fallback='F0'), [], True)
                worker.barrier()
                (vectors if vector else full)[scope['source_sha256']] = (
                    record['result'] if record['status'] == 'ok' else None)
                lifecycles += record['total_seconds']
            if authority.completed != [scope['slot_id'] for scope, _, _ in tasks]:
                raise PermissionError('Incomplete or reordered audit worker receipts')
            after = {path: digest for path, digest in tree(j.root).items() if not path.startswith('audit/')}
            if runtime.digest(after) != JOURNAL_SHA256:
                raise PermissionError('Normal study evidence changed during audit')
            consumed = usage(root)
            assert_budget(dict.fromkeys(MAXIMUM, 0), consumed, MAXIMUM)
            findings = [independent.compare(event, full, vectors) for event in request['events']]
            coverage = [dict(row, completed=dict(Counter(
                e['status'] for e in findings if e['pair'] == row['pair'] and e['complete'])))
                for row in request['coverage']]
            result = root / 'closed.json'
            runtime.durable(result, dict(**campaign.binding, status='completed', manifest_sha256=MANIFEST_SHA256,
                            audit_executable_sha256=executable_sha256, findings=findings, coverage=coverage,
                            usage=consumed, observer=observer, lifecycle_seconds=lifecycles,
                            host_wall_seconds=perf_counter()-start, normal_unchanged=True,
                            changes_search_database=False))
            return result
        except BaseException as exc:
            runtime.durable(root / 'stopped.json', dict(**campaign.binding, status='stopped',
                            audit_attempt_id=AUDIT_ATTEMPT, manifest_sha256=MANIFEST_SHA256,
                            audit_executable_sha256=executable_sha256, slot_id=slot_id,
                            error_type=type(exc).__name__, error=str(exc), no_retry=True, timestamp=now()))
            raise


def main():
    """CLI entry point for preparing, verifying, or executing independent skip audits."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('verify', 'run'))
    parser.add_argument('--expected-sha256', required=True)
    parser.add_argument('--approval', type=Path)
    args = parser.parse_args()
    sealed = verify_executable(args.expected_sha256)
    if args.action == 'run' and args.approval is None:
        raise PermissionError('Explicit separate audit approval required')
    plan = runtime.read(protocol.PROTOCOL)
    binding = dict(main_manifest_sha256=policy.BASE, protocol_sha256=sealed['protocol_sha256'])
    j = Journal(ROOT, binding, PREDECESSOR)
    with exclusive(ROOT.parent / (policy.BASE + '.lock')):
        campaign = Campaign(j, plan)
        if args.action == 'verify':
            request = manifest(ROOT)
            authority = AuditAuthority(campaign.audit_root / 'workers', request['dispatch_slots'],
                                       {}, campaign.audit_root, campaign.audit_limit)
            tasks, _ = preflight(campaign, request, authority)
            print(f'PASS: {len(tasks)} sealed audit slots resolved without reservation or dispatch')
        else:
            result = execute(campaign, sealed, args.expected_sha256, args.approval)
            print(result, runtime.file_hash(result))


if __name__ == '__main__':
    main()


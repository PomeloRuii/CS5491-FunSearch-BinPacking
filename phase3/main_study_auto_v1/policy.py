"""Seal and verify the inactive normal-search automation amendment."""
import argparse
from pathlib import Path

from phase3.live_pilot_v1 import runtime
from phase3.main_study_v1 import executable


HERE = Path(__file__).resolve().parent
PREVIOUS_POLICY = HERE / 'operational_policy.json'
PREVIOUS_REQUEST = HERE / 'inactive_execution_request.json'
PREVIOUS_POLICY_SHA256 = '81fc90bdd3356b41fe9422ac6d9f5d0a48402b9faa38152c0b4fbb1fd8d48d67'
PREVIOUS_REQUEST_SHA256 = '2af49e36aecf0ed53760cf84b4fc770efde1fad67d5ff9a082bb604c64890ae5'
POLICY = HERE / 'operational_policy_v1_1.json'
REQUEST = HERE / 'inactive_execution_request_v1_1.json'
BASE = 'a7eda8d0fe333b114d0fd6a1b5f65cb11f18ff90f7db4d328185a78c5c6a7959'
CONTROLS = ('policy.py', 'controller.py', 'safety.py', 'test_offline.py', 'README.md')


def expected_policy(plan):
    """Return the canonical operational safety, budget, and timing policy dict for v1.1 automation."""
    return dict(
        schema='cs5491-auto-source-execution-v1.1',
        previous_operational_policy_sha256=PREVIOUS_POLICY_SHA256,
        base_executable_sha256=BASE, protocol_sha256=executable.PROTOCOL_SHA256,
        controller='phase3.main_study_auto_v1.controller', original_journal_namespace=BASE,
        pair0_transition=dict(previous_attempt_id='main-pair0-wave1-01', first_ordinal=3,
            journal_sha256='3a62714fcd85970d6e302ae761dc40ca5db285fec0501a3708947b152d6df91d',
            wave2_closure_sha256='650af828ba2a020c074285f88196dbc8f2d325052267870124903679b8d7d0d9',
            generation_grant_sha256='081cdbfb48f3ed191b610230f42387a74ea683553c54f6b31c95aecbc1304277',
            usage=dict(generation=6,containers=6,full=6,fingerprint=2)),
        authorization=dict(kind='auto_source_execution', per_pair=True, one_use=True,
            binds=['amendment','policy','base executable','scientific protocol','journal snapshot',
                   'predecessor and fresh attempt ID','pair and exact remaining wave range','generation grant bytes',
                   'maximum new resource usage','residual Docker risks'],
            generation='Pair 0 existing generation-only grant, with explicit reaffirmation; fresh separate grant for a new pair.',
            scopes='Only exact statically valid saved normal slots. Persist source/body/slot checks and origin in the wave approval archive.',
            recovery='Halt on first exception. A new grant at a clean boundary or separately authorized manual reconciliation is required. No automatic recovery.'),
        selection='Unchanged v1.1 prompt, model, seed schedule, filtering, registration and database replay.',
        safety=dict(static_policy=plan['shared_settings']['static_policy'], runtime_validity=plan['shared_settings']['runtime_validity'],
            daemon_endpoint='npipe:////./pipe/dockerDesktopLinuxEngine',
            images={k:v for k,v in plan['shared_settings']['images'].items() if k.startswith('development_')},
            development_sha256=plan['shared_settings']['development_canonical_sha256'],
            state_bank_sha256=plan['shared_settings']['s2_bank_canonical_sha256'],
            worker_deadline_seconds=10, fresh_workers=True, network='none', nonroot='65532:65532',
            cpu=1, memory_bytes=536870912, memory_plus_swap_bytes=536870912, pids=64,
            read_only=True, no_new_privileges=True, drop_all_capabilities=True, cgroup='v2/private',
            seccomp=True, mounts='sealed /tmp tmpfs only; no host binds, credentials or Docker socket',
            runtime_error_rule='Save the receipt before reusing the sealed checked_terminal predicate. Only recognized numerical validity rejections may continue.'),
        budget=dict(normal=plan['budget']['normal'], independent_audit=plan['budget']['independent_audit'],
                    total=plan['budget']['total'], per_pair=dict(generation=180,containers=180,full=180,fingerprint=60)),
        timing='Preserve method-owned time. Machine policy verification is measured as shared overhead; automated waves have no human source-review wait.',
        normal_only=True, audit_authorized=False, heldout_authorized=False, retries=0, parallelism=1,
    )


def expected_request(plan, base):
    """Build the unapproved automation request pinning policy and controller file hashes."""
    if (runtime.file_hash(PREVIOUS_POLICY)!=PREVIOUS_POLICY_SHA256
            or runtime.file_hash(PREVIOUS_REQUEST)!=PREVIOUS_REQUEST_SHA256):
        raise PermissionError('Prior automation seals differ')
    controls = dict(base['controls'])
    for path in (executable.TARGET, POLICY, PREVIOUS_POLICY, PREVIOUS_REQUEST, *(HERE/name for name in CONTROLS)):
        controls[path.relative_to(runtime.PROJECT).as_posix()] = runtime.file_hash(path)
    return dict(schema='cs5491-main-automation-request-v1.1', operational_policy_sha256=runtime.file_hash(POLICY),
                previous_execution_request_sha256=PREVIOUS_REQUEST_SHA256,
                base_executable_sha256=BASE, protocol_sha256=executable.PROTOCOL_SHA256, controls=controls,
                approved=False, activation=False, generation_authorized=False,
                execution_authorized=False, audits_authorized=False, heldout_authorized=False)


def verify(expected):
    """Verify automation policy and executable request hashes against sealed expectations."""
    if not expected or runtime.file_hash(REQUEST) != expected:
        raise PermissionError('Automation executable seal differs')
    plan, base = executable.verify_executable(BASE)
    request, policy = runtime.read(REQUEST), runtime.read(POLICY)
    if policy != expected_policy(plan) or request != expected_request(plan, base):
        raise PermissionError('Automation policy or controls differ')
    return plan, policy, request


def main():
    """CLI entry point to freeze or verify the automation policy seal."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('freeze','verify'))
    parser.add_argument('--expected-sha256')
    args = parser.parse_args()
    if args.action == 'freeze':
        if POLICY.exists() or REQUEST.exists():
            raise PermissionError('Do not regenerate existing seals')
        plan, base = executable.verify_executable(BASE)
        runtime.durable(POLICY, expected_policy(plan))
        runtime.durable(REQUEST, expected_request(plan, base))
    expected = runtime.file_hash(REQUEST) if args.action=='freeze' else args.expected_sha256
    _,_,request = verify(expected)
    print('Operational policy SHA-256',request['operational_policy_sha256'])
    print('Inactive executable SHA-256',expected)
    print('Sealed controls',len(request['controls']))


if __name__ == '__main__':
    main()

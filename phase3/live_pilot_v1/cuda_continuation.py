"""Seal one Round 5 continuation of the stopped V4 attempt."""
from pathlib import Path

from .runtime import (HERE, PROJECT, approval, attempt_binding, attempt_root, digest, durable,
                      file_hash, read, read_bound)

ORIGINAL = HERE / 'inactive_prompt_v4_attempt_request.json'
ORIGINAL_SHA256 = 'b90aa5033dddd736cb19f7e979a01f70a23478b74080a44676fee9e46de4314b'
ORIGINAL_COMMIT = '49149c34def8cef860e2dcd1a00521e2b32f89ba'
ATTEMPT_ID = 'round5-cuda-continuation-01'
TARGET = HERE / 'inactive_cuda_continuation_request.json'
STOP_SHA256 = '80c2a3990dcadf3d96f4336fe96c1e8fd09299c18b9ea96cba30b47c558c46ce'
DIAGNOSTIC = HERE / 'local_runs/diagnostics/round5_cuda_restart_01'


def original_plan():
    """Verify and load the sealed original V4 pilot plan JSON."""
    if file_hash(ORIGINAL) != ORIGINAL_SHA256:
        raise PermissionError('Original V4 plan changed')
    return read(ORIGINAL)


def tree_seal(root):
    """Hash every file inside ``root`` and return canonical directory tree provenance."""
    if root.resolve() != root or not root.is_dir():
        raise PermissionError('Historical evidence directory is missing or aliased')
    files = {}
    for path in sorted(root.rglob('*')):
        if path.resolve() != path:
            raise PermissionError('Aliased historical evidence: ' + str(path))
        if path.is_file():
            files[path.relative_to(root).as_posix()] = file_hash(path)
    return dict(path=root.relative_to(PROJECT).as_posix(), file_count=len(files),
                tree_sha256=digest(files))


def evidence(plan):
    """Verify Rounds 1-4 evidence and Round 5 preload stop before continuation sealing."""
    origin = attempt_binding(plan, ORIGINAL_SHA256)
    root = attempt_root(origin)
    closed_stop = read_bound(root / 'stopped.json', **origin, stage='generation', round=5,
                             no_retry=True, completed_request_outcomes=[],
                             error='HTTP Error 500: Internal Server Error')
    stopped = root / 'round_05/exact/service_preload'
    read_bound(stopped / 'readiness.json', status='FAIL', error=closed_stop['error'],
               candidate_generation_requests=0, candidate_source_executions=0, preload_attempts=1)
    read_bound(stopped / 'preload_response_transport.json', http_status=500, attempts=1)
    if (file_hash(root / 'stopped.json') != STOP_SHA256 or (root / 'round_06').exists()
            or any(p.exists() for p in (root / 'campaign_closed.json', root / 'independent_audit'))
            or any(p.name in ('normal_state', 'audit_state', 'pool.json', 'request.json',
                              'dispatch.json', 'result.json', 'transport_attempt_started.json')
                   for p in (root / 'round_05').rglob('*'))):
        raise PermissionError('Original Round 5 is not the sealed zero-dispatch preload stop')

    generation_grants = ('round1_prompt_contract_v4_01', 'round2_prompt_contract_v4_generation',
                         'round3_prompt_contract_v4_generation', 'round4_prompt_contract_v4_generation',
                         'round5_prompt_contract_v4_generation')
    used = dict(generation=0, containers=0, full=0, fingerprint=0)
    approvals = {}
    s2_sources = {}
    skips = {}
    for number, name in enumerate(generation_grants, 1):
        folder = root / f'round_{number:02d}'
        path = HERE / 'approvals' / (name + '.json')
        approval(path, ORIGINAL_SHA256, 'live_pilot_generation', **origin, authorized_round=number,
                 maximum_requests_this_direction=3)
        read_bound(folder / 'generation_approval_binding.json', **origin, authorized_round=number,
                   maximum_requests_this_direction=3, approval_sha256=file_hash(path))
        if number == 1:
            read_bound(root / 'generation_grant_started.json', **origin, allocation=plan['generation_calls'],
                       no_resume_after_failure=True, approval_sha256=file_hash(path))
        approvals[path.relative_to(PROJECT).as_posix()] = file_hash(path)
        if number == 5:
            break
        pool_path = folder / 'pool.json'
        scope_hash = file_hash(folder / 'execution_request.json')
        read_bound(folder / 'execution_request.json', **origin, round=number, pool_sha256=file_hash(pool_path))
        closed = read_bound(folder / 'normal_closed.json', **origin, round=number, status='PASS',
                            manifest_sha256=scope_hash)
        grant = PROJECT / closed['approval_file']
        approval(grant, scope_hash, 'live_source_execution', **origin, round=number)
        state = folder / 'normal_state'
        read_bound(state / 'campaign_started.json', **origin, round=number, manifest_sha256=scope_hash,
                   approval_sha256=file_hash(grant))
        approvals[closed['approval_file']] = file_hash(grant)
        rows = read_bound(pool_path, **origin, round=number)['candidates']
        if ([r['mode'] for r in rows] != plan['round_orders'][number - 1]
                or any(r['api_attempts'] != 1 or not (folder / r['mode'] / 'transport_attempt_started.json').is_file()
                       for r in rows)):
            raise PermissionError('Inherited generation ledger differs')
        used['generation'] += len(rows)
        reservations = [p for p in state.iterdir() if p.is_dir()]
        if len(reservations) != closed['used'] or (folder / 'audit_state').exists():
            raise PermissionError('Inherited dispatch/audit ledger differs')
        for reservation in reservations:
            read_bound(reservation / 'dispatch.json', status='reserved_no_retry')
            result = read_bound(reservation / 'result.json', cleanup_verified=True)
            used['containers'] += 1
            used['full'] += int(result['full_evaluation_started'])
            used['fingerprint'] += result['result'].get('fingerprint_invocations', 0)
        s2 = next(row for row in rows if row['mode'] == 's2_n16')
        s2_sources[s2['candidate_id']] = s2['source_sha256']
        event = read_bound(folder / 's2_n16/terminal.json', **origin, round=number)['outcome']
        if event['status'] in ('skipped_behavioral', 'exact_repeat_of_behavioral_skip'):
            skips[event['candidate_id']] = event['matched_representative_id']
    if used != dict(generation=12, containers=11, full=9, fingerprint=3) or skips != {14: 13, 15: 13, 16: 13}:
        raise PermissionError('Unexpected inherited usage or audit obligations')
    pending = {}
    for candidate in sorted(set(skips) | set(skips.values())):
        pending.setdefault(s2_sources[candidate], []).append(candidate)
    if len(pending) != 3 or len(list(root.rglob('transport_attempt_started.json'))) != used['generation']:
        raise PermissionError('Inherited unique-source audit or request count differs')
    total = dict(plan['limits'], generation=plan['generation_calls'])
    remaining = {key: total[key] - used[key] for key in total}
    future_rounds = len(plan['round_orders']) - 4
    future_normal = dict(containers=3 * future_rounds, full=3 * future_rounds, fingerprint=future_rounds)
    audits = plan['budget_breakdown']['independent_audit']
    if (future_rounds * len(plan['modes']) != remaining['generation']
            or any(used[key] + limit > plan['budget_breakdown']['normal'][key]
                   or limit + audits[key] > remaining[key] for key, limit in future_normal.items())
            or len(pending) + future_rounds > min(audits['containers'] // 2, audits['full'], audits['fingerprint'])):
        raise PermissionError('Remaining rounds or independent audit cannot fit the cumulative allocation')

    settings = plan['generation_settings']
    ready = read_bound(DIAGNOSTIC / 'readiness.json', status='PASS', preload_attempts=1,
                       candidate_generation_requests=0, candidate_source_executions=0,
                       expected_runtime_context=plan['context_length'])
    response = read_bound(DIAGNOSTIC / 'preload_response_transport.json', http_status=200, attempts=1)
    resident = ready['resident_model']
    if (response['payload']['messages'] != [] or resident['model'] != settings['model']
            or resident['digest'] != settings['expected_digest']
            or resident['details']['quantization_level'] != settings['expected_quantization']
            or resident['context_length'] != plan['context_length']
            or not 0 < resident['size'] == resident['size_vram']
            or '100% GPU' not in (DIAGNOSTIC / 'ollama_ps.txt').read_text(encoding='utf-8')):
        raise PermissionError('Diagnostic is not the pinned, non-generating GPU load')
    return dict(origin=origin, origin_controller_commit=ORIGINAL_COMMIT, start_round=5,
                original_evidence=tree_seal(root), prior_approval_sha256=approvals, stopped_sha256=STOP_SHA256,
                stopped_round_generation=0, stopped_round_dispatches=0, used=used, remaining=remaining,
                pending_audit_source_ids_by_hash=pending, diagnostic=tree_seal(DIAGNOSTIC))


def freeze():
    """Seal the Round 5 continuation request after verifying unchanged V4 controls."""
    if TARGET.exists():
        raise PermissionError('Continuation request already frozen')
    original = original_plan()
    controls = dict(original['control_sha256'])
    revised = {(HERE / name).relative_to(PROJECT).as_posix() for name in ('run.py', 'runtime.py', 'audit.py')}
    for rel, expected in controls.items():
        actual = file_hash(PROJECT / rel)
        if rel in revised:
            controls[rel] = actual
        elif actual != expected:
            raise PermissionError('Unrelated V4 control changed: ' + rel)
    for path in (ORIGINAL, Path(__file__), HERE / 'test_cuda_continuation.py'):
        controls[path.relative_to(PROJECT).as_posix()] = file_hash(path)
    plan = dict(original, control_sha256=controls, attempt_id=ATTEMPT_ID, continuation=evidence(original))
    if attempt_root(attempt_binding(plan, '')).exists():
        raise PermissionError('Continuation identity already used')
    durable(TARGET, plan)
    print(f'{ATTEMPT_ID} {file_hash(TARGET)} {len(controls)} controls')


if __name__ == '__main__':
    freeze()

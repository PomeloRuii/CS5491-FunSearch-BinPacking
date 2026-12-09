"""Six paused live rounds, three independent databases, source-bound execution.

No operation happens at import. `verify` is read-only. Generation and execution
are different commands/grants. A stopped operation can never be resumed/retried.
"""
import argparse
from dataclasses import asdict, replace
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
from time import perf_counter

from .engine import LiveArm, MODES, RecordedRunner, logical, prompt_dict, stable_database
from .runtime import (HERE, PROJECT, SourceAuthority, Runner, approval, durable,
                      evaluation_guard, file_hash, generate_once, load_candidate,
                      read, read_bound, verify_plan, digest, preload, OllamaAdapter, EventLog, fixed_config,
                      attempt_binding, attempt_root, first_round, round_origin, grant_fields,
                      verify_round_budget, CONTRACT_SCHEMA)
from generation_policy_v4 import messages_for as contract_messages_for
from database_state import snapshot
from static_policy import validate
from phase1b.development_data_v1 import load_development
from implementation import code_manipulation as cm


class SilentLog:
    """Minimal no-op logger satisfying ``PolicyReplay`` interface."""
    def emit(self, *args, **kwargs):
        """Discard emitted events during silent replay reconstruction."""
        pass


def round_dir(root, number):
    """Return the directory path for pilot round ``number``."""
    return root / f'round_{number:02d}'
def source_path(root, number):
    """Return the execution request JSON path for pilot round ``number``."""
    return round_dir(root, number) / 'execution_request.json'
def image(plan, mode):
    """Select the S2 or S0 Docker worker image ID for ``mode``."""
    return plan['images']['development_s2' if mode == 's2_n16' else 'development_s0']
def cid(mode, ordinal):
    """Map ``(mode, ordinal)`` to the 1-based V4 pilot candidate ID."""
    return MODES.index(mode) * 6 + ordinal


def attempt_context(args, plan):
    """Load and verify the active V4 pilot plan and attempt origin metadata."""
    binding = attempt_binding(plan, args.expected_sha256)
    if args.attempt_id != binding['attempt_id']:
        raise PermissionError('Explicit attempt ID must match the sealed replacement request')
    return attempt_root(binding), binding


def prior_rounds(root, binding, completed, plan=None):
    """Reconstruct live arm histories across completed pilot rounds ``1..completed``."""
    if (root / 'stopped.json').exists() or not 0 <= completed <= 6:
        raise PermissionError('Stopped/excess campaign; no reset or resume')
    for n in range(1, completed + 1):
        origin, scope_binding = round_origin(plan or {}, root, binding, n)
        folder = round_dir(origin, n)
        closed = read_bound(folder / 'normal_closed.json', **scope_binding, round=n)
        if closed['status'] != 'PASS': raise PermissionError('Missing verified feedback round')
        reservations = [p for p in (folder / 'normal_state').iterdir() if p.is_dir()]
        if len(reservations) != closed['used'] or any(not (p / 'dispatch.json').is_file() for p in reservations):
            raise PermissionError('Uncertain dispatch or cleanup in previous round')
        for reservation in reservations:
            read_bound(reservation / 'result.json', cleanup_verified=True)


def reconstruct(plan, plan_hash, root, mode, number, groups, states):
    """Replay receipt-backed AST registrations, not candidate execution or model calls."""
    binding = attempt_binding(plan, plan_hash)
    original = read(PROJECT / plan['checkpoint_path']); original_hash = digest(original)
    prompt_policy = {'prompt_builder': contract_messages_for} if plan['schema'] == CONTRACT_SCHEMA else {}
    replay = LiveArm(mode, original, plan['initial_feedback'],
                     RecordedRunner(image(plan, mode), groups), SilentLog(), states,
                     plan['s2_bank_canonical_sha256'], **prompt_policy)
    for n in range(1, number):
        origin, scope_binding = round_origin(plan, root, binding, n)
        folder = round_dir(origin, n); pool_path = folder / 'pool.json'
        row = next(r for r in read_bound(pool_path, **scope_binding, round=n)['candidates'] if r['mode'] == mode)
        request_path = source_path(origin, n); request_hash = file_hash(request_path)
        closed = read_bound(folder / 'normal_closed.json', **scope_binding, round=n, manifest_sha256=request_hash)
        scoped = read_bound(request_path, **scope_binding, round=n, pool_sha256=file_hash(pool_path))
        # The immutable terminal marker binds the exact approval used for this round.
        state = folder / 'normal_state'
        grant = read_bound(state / 'campaign_started.json', **scope_binding, round=n, manifest_sha256=request_hash)
        approval_file = PROJECT / closed['approval_file']
        approval(approval_file, request_hash, 'live_source_execution', **scope_binding, round=n)
        if file_hash(approval_file) != grant['approval_sha256']: raise PermissionError('Prior approval changed')
        saved = read_bound(folder / mode / 'request.json', **scope_binding, mode=mode, ordinal=n)
        pending = replay.prepare(n)
        if pending['database_prompt'] != saved['database_prompt'] or pending['messages'] != saved['payload']['messages']:
            raise RuntimeError('Real prompt/RNG reconstruction differs')
        previous = read_bound(folder / mode / 'terminal.json', **scope_binding, round=n)
        runner = RecordedRunner(image(plan, mode), groups, row['source_sha256'], previous['worker'])
        rebuilt = replay.apply(load_candidate(pool_path, row), row['candidate_id'], runner)
        if (logical(rebuilt['outcome']) != logical(previous['outcome'])
                or digest(stable_database(rebuilt['database'])) != digest(stable_database(previous['database']))
                or rebuilt['feedback'] != previous['feedback']):
            raise RuntimeError('History/cache/database reconstruction differs')
        if previous['worker'] is not None:
            slot = next(s for s in scoped['dispatch_slots'] if s['role'] == 'normal' and s['source_id'] == row['candidate_id'])
            dispatch = read_bound(state / slot['slot_id'] / 'dispatch.json', scope=slot)
            terminal = read_bound(state / slot['slot_id'] / 'result.json', cleanup_verified=True)
            if dispatch['scope'] != slot or terminal != previous['worker']:
                raise PermissionError('Missing/substituted primary terminal receipt')
    if digest(original) != original_hash: raise RuntimeError('Initial checkpoint mutated')
    return replay


def task(plan, role, mode):
    """Build a pinned worker task specification for a pilot round candidate."""
    vector = role == 'validation_vector'
    fused = role == 'normal' and mode == 's2_n16'
    return dict(worker_version=plan['worker_version'], action='fingerprint' if vector else 'fused' if fused else 'full',
                dataset='validation' if vector else 'development',
                dataset_sha256=digest({}) if vector else plan['development_canonical_sha256'],
                state_bank_sha256=plan['validation_bank_canonical_sha256'] if vector else plan['s2_bank_canonical_sha256'] if fused else None,
                state_set='validation' if vector else 'fingerprint', fingerprint_size=256 if vector else 16 if fused else 0,
                allow_full=not vector, fallback='F1' if fused else 'F0', coverage_supported=True,
                deadline_seconds=10, required_branch=None)


def make_source_request(plan, plan_hash, pool_path, representatives, number):
    """Build the per-round source execution manifest from static-valid candidates."""
    if not 1 <= number <= len(plan['round_orders']):
        raise PermissionError('Source round is outside the finite allocation')
    binding = attempt_binding(plan, plan_hash)
    rows = read_bound(pool_path, **binding, round=number)['candidates']
    order = plan['round_orders'][number - 1]
    if ([row['mode'] for row in rows] != order
            or any(row['candidate_id'] != cid(row['mode'], number) or row['api_attempts'] != 1 for row in rows)):
        raise PermissionError('Generation ledger differs from the fixed round allocation')
    slots = []
    for row in rows:
        if row['status'] != 'static_valid_pending_execution_approval': continue
        source_path = PROJECT / row['source_file']
        if source_path != pool_path.parent / row['mode'] / 'source.py.txt':
            raise PermissionError('Source path is outside its attempt and round')
        source = source_path.read_bytes().decode('utf-8')
        if hashlib.sha256(source.encode()).hexdigest() != row['source_sha256']: raise PermissionError('Source changed')
        parsed, _ = validate(source, row['expected_name'], row['finish_reason'])
        body = cm.rename_function_calls(parsed.body, parsed.function_name, 'priority')
        roles = ('normal', 'audit_full', 'validation_vector') if row['mode'] == 's2_n16' else ('normal',)
        for role in roles:
            slot = dict(**binding, round=number,
                        configuration=row['mode'] if role == 'normal' else 'independent_audit/' + role,
                        role=role, source_id=row['candidate_id'], source_file=row['source_file'],
                        source_sha256=row['source_sha256'], expected_name=row['expected_name'],
                        body_sha256=hashlib.sha256(body.encode()).hexdigest(), task=task(plan, role, row['mode']),
                        image=plan['images']['validation'] if role == 'validation_vector' else image(plan, row['mode']) if role == 'normal' else plan['images']['development_s0'])
            slot['slot_id'] = digest(slot); slots.append(slot)
    verify_round_budget(slots, plan)
    return dict(schema='live-source-round-v1', approved=False, execution_authorized=False,
                **binding, round=number, pool_path=pool_path.relative_to(PROJECT).as_posix(),
                pool_sha256=file_hash(pool_path), dispatch_slots=slots,
                approved_representatives=representatives,
                audit_eligibility='Only behavioral-origin skips and their representatives, after all normal rounds; unique sources only')


def inputs(plan):
    """Load canonical Development datasets and frozen S2 state banks by hash."""
    groups = load_development()
    if digest(groups) != plan['development_canonical_sha256']: raise PermissionError('Development identity differs')
    states = read(PROJECT / plan['s2_bank_path'])['fingerprint'][:16]
    return groups, states


def generate_round(args, plan):
    """Run one round of live Ollama generation across the rotated method schedule."""
    root, binding = attempt_context(args, plan)
    start_round = first_round(plan)
    if args.round < start_round:
        raise PermissionError('Cannot regenerate a closed ancestor round')
    round_scope = dict(authorized_round=args.round, maximum_requests_this_direction=3) if plan['schema'] == CONTRACT_SCHEMA else {}
    approval(args.approval, args.expected_sha256, 'live_pilot_generation', **binding, **round_scope)
    prior_rounds(root, binding, args.round - 1, plan)
    if args.round == start_round:
        if start_round == 1:
            root.parent.mkdir(parents=True, exist_ok=False)
        # The frozen continuation has its own one-use directory.
        root.mkdir(exist_ok=False)
        durable(root / 'generation_grant_started.json', dict(**binding,
                started_at_utc=datetime.now(timezone.utc).isoformat(),
                approval_sha256=file_hash(args.approval), **grant_fields(plan),
                previous_evidence_sha256=plan['previous_attempt']['evidence_sha256'], no_resume_after_failure=True))
    else:
        same_grant = {} if round_scope else {'approval_sha256': file_hash(args.approval)}
        read_bound(root / 'generation_grant_started.json', **binding, **grant_fields(plan), **same_grant)
    folder = round_dir(root, args.round); folder.mkdir(exist_ok=False)
    started = perf_counter(); candidates = []; representatives = {}
    try:
        if round_scope:
            durable(folder / 'generation_approval_binding.json', dict(**binding, **round_scope,
                    approval_sha256=file_hash(args.approval)))
        groups, states = inputs(plan)
        for mode in plan['round_orders'][args.round - 1]:
            mode_started = perf_counter()
            arm = reconstruct(plan, args.expected_sha256, root, mode, args.round, groups, states)
            pending = arm.prepare(args.round)
            directory = folder / mode; directory.mkdir()
            cfg = replace(fixed_config(), seed=plan['sampling_seeds'][args.round - 1])
            metadata = OllamaAdapter(cfg, EventLog(directory / 'events.jsonl')).model_metadata()
            ready = preload(directory / 'service_preload', expected_context=32768)
            if ready['status'] != 'PASS' or ready['resident_model']['context_length'] != 32768:
                raise PermissionError('Pinned GPU/model/context readiness failed before request consumption')
            payload = dict(model=cfg.model, messages=pending['messages'], n=1, stream=False,
                           temperature=cfg.temperature, top_p=cfg.top_p, max_tokens=cfg.max_tokens,
                           seed=cfg.seed, reasoning_effort=cfg.reasoning_effort)
            durable(directory / 'request.json', dict(**binding, payload=payload, generation_settings=asdict(cfg),
                    prompt_id_actual=plan['generation_settings']['prompt_id_actual'],
                    generation_manifest_sha256=args.expected_sha256, mode=mode, ordinal=args.round,
                    database_prompt=pending['database_prompt'], database_before_prompt=pending['database_before_prompt'],
                    database_after_prompt=pending['database_after_prompt'], feedback=pending['feedback'],
                    model_metadata=metadata, service_readiness_sha256=file_hash(directory / 'service_preload/readiness.json')))
            row = generate_once(directory, pending, cfg, cid(mode, args.round), payload)
            row.update(mode=mode, ordinal=args.round, readiness_seconds=ready['seconds'],
                       generation_step_wall_seconds=perf_counter() - mode_started)
            candidates.append(row); representatives[mode] = arm.replay.reps.wire()
            if row.get('hard_stop'): raise RuntimeError('Generation failed; consumed attempt retained, no retry/replacement')
        pool_path = folder / 'pool.json'
        durable(pool_path, dict(**binding, round=args.round, candidates=candidates, generation_wall_seconds=perf_counter() - started,
                              source_execution_authorized=False))
        scoped = make_source_request(plan, args.expected_sha256, pool_path, representatives, args.round)
        durable(source_path(root, args.round), scoped)
        print(json.dumps(dict(status='AWAIT_SOURCE_BOUND_APPROVAL', manifest=str(source_path(root, args.round)),
                              sha256=file_hash(source_path(root, args.round)), calls=len(candidates))))
    except BaseException as exc:
        durable(root / 'stopped.json', dict(**binding, stage='generation', round=args.round, error=str(exc), no_retry=True,
                                          completed_request_outcomes=candidates))
        raise


def verify_images(scoped):
    """Verify container worker images match the sealed pilot plan."""
    from container_runner import cli, docker_path
    docker = docker_path()
    for name in {s['image'] for s in scoped['dispatch_slots']}:
        info = json.loads(cli(docker, ['image', 'inspect', name]).stdout)[0]
        if info['Id'] != name or info['Os'] != 'linux' or info['Config']['User'] != '65532:65532':
            raise PermissionError('Pinned local image identity differs')


def evaluate_round(args, plan):
    """Execute approved container evaluations for one pilot round and update state."""
    root, binding = attempt_context(args, plan)
    if args.round < first_round(plan):
        raise PermissionError('Cannot re-evaluate a closed ancestor round')
    prior_rounds(root, binding, args.round - 1, plan)
    read_bound(root / 'generation_grant_started.json', **binding, **grant_fields(plan))
    path = source_path(root, args.round)
    if file_hash(path) != args.source_sha256: raise PermissionError('Source manifest seal differs')
    approval(args.approval, args.source_sha256, 'live_source_execution', **binding, round=args.round)
    read_bound(path, **binding, round=args.round)
    folder = path.parent
    if (folder / 'normal_state').exists():
        raise PermissionError('Round evaluation authority already consumed')
    round_started = perf_counter()
    try:
        with evaluation_guard() as observed:
            groups, states = inputs(plan); all_rows = []
            expected_reps = {}
            for mode in MODES:
                previous = reconstruct(plan, args.expected_sha256, root, mode, args.round, groups, states)
                expected_reps[mode] = previous.replay.reps.wire()
            expected_scope = make_source_request(plan, args.expected_sha256, folder / 'pool.json', expected_reps, args.round)
            if read_bound(path, **binding, round=args.round) != expected_scope:
                raise PermissionError('Source tasks/representatives differ from the frozen live protocol')
            verify_images(expected_scope)
            authority = SourceAuthority(path, args.source_sha256, args.approval, plan, binding, args.round, 'normal')
            for mode in plan['round_orders'][args.round - 1]:
                before = perf_counter()
                arm = reconstruct(plan, args.expected_sha256, root, mode, args.round, groups, states)
                pending = arm.prepare(args.round)
                request = read_bound(folder / mode / 'request.json', **binding, mode=mode, ordinal=args.round)
                if pending['database_prompt'] != request['database_prompt'] or pending['messages'] != request['payload']['messages']:
                    raise RuntimeError('Generation feedback/prompt state differs')
                pool_path = folder / 'pool.json'
                row = next(r for r in read_bound(pool_path, **binding, round=args.round)['candidates'] if r['mode'] == mode)
                runner = Runner(image(plan, mode), authority, mode, groups, states if mode == 's2_n16' else [])
                runner.select(row['candidate_id'])
                terminal = arm.apply(load_candidate(pool_path, row), row['candidate_id'], runner)
                terminal.update(binding, round=args.round)
                terminal['normal_evaluation_wall_seconds'] = perf_counter() - before
                durable(folder / mode / 'terminal.json', terminal); all_rows.append(terminal['outcome'])
            if authority.pending is not None: raise RuntimeError('Uncertain dispatch')
            durable(folder / 'normal_closed.json', dict(**binding, round=args.round, status='PASS', manifest_sha256=args.source_sha256,
                    approval_file=Path(args.approval).resolve().relative_to(PROJECT).as_posix(),
                    used=len(authority.completed), outcomes=all_rows, observer=observed,
                    finished_at_utc=datetime.now(timezone.utc).isoformat(),
                    normal_round_wall_seconds=perf_counter() - round_started))
    except BaseException as exc:
        durable(root / 'stopped.json', dict(**binding, stage='evaluation', round=args.round, error=str(exc), no_retry=True))
        raise


def main():
    """CLI entry point for V4 pilot round generation, evaluation, and audit."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('verify', 'generate-round', 'evaluate-round', 'audit'))
    parser.add_argument('--manifest', type=Path, default=HERE / 'inactive_request.json')
    parser.add_argument('--expected-sha256', required=True)
    parser.add_argument('--attempt-id')
    parser.add_argument('--round', type=int)
    parser.add_argument('--approval', type=Path)
    parser.add_argument('--source-sha256')
    args = parser.parse_args(); plan = verify_plan(args.manifest, args.expected_sha256)
    if args.action == 'verify': print('PASS: inactive protocol seals; no generation or execution'); return
    if args.action == 'audit':
        from .audit import execute
        execute(args, plan); return
    if args.round not in range(1, 7) or args.approval is None:
        raise PermissionError('Explicit finite grant and round required')
    (generate_round if args.action == 'generate-round' else evaluate_round)(args, plan)


if __name__ == '__main__': main()

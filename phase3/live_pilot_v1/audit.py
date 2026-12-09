"""Independent development audits, with no database or source cache mutation."""
from time import perf_counter
from datetime import datetime, timezone

from .engine import MODES
from .runtime import (SourceAuthority, Runner, durable, evaluation_guard, file_hash, load_candidate,
                      read, read_bound, round_origin, grant_fields, PROJECT)
from .run import (attempt_context, prior_rounds, round_dir, source_path, inputs, reconstruct,
                  verify_images)
from static_policy import validate


def compare(event, full_a, full_b, vector_a, vector_b):
    """Compare audited skip evaluation against representative fitness and validation vector."""
    valid_full = all(r.get('full_evaluation_performed') is True for r in (full_a, full_b))
    vector_ok = all(r.get('fingerprint_valid') is True for r in (vector_a, vector_b))
    result = dict(candidate_id=event['candidate_id'], representative_id=event['matched_representative_id'],
                  complete=valid_full and vector_ok,
                  validity_disagreement=valid_full is False,
                  changes_search_database=False)
    if vector_ok:
        if vector_a['state_ids'] != vector_b['state_ids'] or len(vector_a['decisions']) != 256 or len(vector_b['decisions']) != 256:
            raise RuntimeError('Independent audit vector coverage differs')
        result['outside_state_disagreements'] = sum(a != b for a, b in zip(vector_a['decisions'], vector_b['decisions']))
    if valid_full:
        groups_a, groups_b = full_a['scores_per_group'], full_b['scores_per_group']
        if set(groups_a) != set(groups_b): raise RuntimeError('Audit family coverage differs')
        score = sum(groups_a.values()) / len(groups_a)
        result.update(fitness_disagreement=any(abs(groups_a[k] - groups_b[k]) > 1e-9 for k in groups_a),
                      audited_score=score, missed_global_best=score > event['best_before'] + 1e-9,
                      selected_island_opportunity=score > event['selected_island_best_before'] + 1e-9)
    return result


def execute(args, plan):
    """Run independent full and 256-state validation audits on V4 pilot skips."""
    root, binding = attempt_context(args, plan)
    grant = read_bound(root / 'generation_grant_started.json', **binding, **grant_fields(plan))
    prior_rounds(root, binding, len(plan['round_orders']), plan)
    # This is an audit-specific one-use entry marker, not a reset/resume mechanism.
    directory = root / 'independent_audit'; directory.mkdir(exist_ok=False)
    durable(directory / 'started.json', dict(**binding, status='consumed_no_retry', normal_rounds=6))
    started = perf_counter(); records = []; full = {}; vectors = {}; authorities = {}
    try:
        with evaluation_guard() as observed:
            groups, construction = inputs(plan)
            # Recheck all three actual histories before loading validation inputs.
            for mode in MODES: reconstruct(plan, args.expected_sha256, root, mode, 7, groups, construction)
            protected = {}
            closed_rounds = []
            states = read(PROJECT / plan['validation_bank_path'])['validation']
            events = []; sources = {}
            for n in range(1, 7):
                origin, scope_binding = round_origin(plan, root, binding, n)
                folder = round_dir(origin, n); pool_path = folder / 'pool.json'
                pool = read_bound(pool_path, **scope_binding, round=n)
                closed_rounds.append((pool, read_bound(folder / 'normal_closed.json', **scope_binding, round=n)))
                protected.update((p, file_hash(p)) for p in folder.glob('*/terminal.json'))
                row = next(r for r in pool['candidates'] if r['mode'] == 's2_n16')
                if row['status'] == 'static_valid_pending_execution_approval':
                    sources[row['candidate_id']] = (n, row, pool_path)
                event = read_bound(folder / 's2_n16/terminal.json', **scope_binding, round=n)['outcome']
                if event['status'] in ('skipped_behavioral', 'exact_repeat_of_behavioral_skip'):
                    events.append(event)
            needed = {i for event in events for i in (event['candidate_id'], event['matched_representative_id'])}
            unique = len({sources[i][1]['source_sha256'] for i in needed})
            limits = plan['budget_breakdown']['independent_audit']
            if unique > min(limits['full'], limits['fingerprint'], limits['containers'] // 2):
                raise PermissionError('Complete independent audit exceeds frozen budget')
            for candidate_id in sorted(needed):
                n, row, pool_path = sources[candidate_id]; key = row['source_sha256']
                if key in full: continue  # Same source bytes, not behavioral reuse of audit fitness.
                origin, scope_binding = round_origin(plan, root, binding, n)
                path = source_path(origin, n)
                if n not in authorities:
                    closed = read_bound(path.parent / 'normal_closed.json', **scope_binding, round=n,
                                        manifest_sha256=file_hash(path))
                    verify_images(read(path))
                    authorities[n] = SourceAuthority(path, file_hash(path), PROJECT / closed['approval_file'],
                                                     plan, binding, n, 'audit')
                authority = authorities[n]
                candidate = load_candidate(pool_path, row)
                parsed, _ = validate(candidate.text, row['expected_name'], row['finish_reason'])
                for role, bank in (('audit_full', []), ('validation_vector', states)):
                    configuration = 'independent_audit/' + role
                    authority.select(configuration, candidate_id); slot = authority.active
                    if slot is None: raise PermissionError('Missing source-bound audit task')
                    runner = Runner(slot['image'], authority, configuration, {} if bank else groups, bank)
                    record = runner.run_task(candidate, parsed, slot['task']['action'], dict(fallback='F0'), [], True)
                    runner.barrier(); records.append(record)
                    (vectors if bank else full)[key] = record.get('result', {}) if record['status'] == 'ok' else {}
            findings = []
            for event in events:
                a = sources[event['candidate_id']][1]['source_sha256']
                b = sources[event['matched_representative_id']][1]['source_sha256']
                findings.append(compare(event, full[a], full[b], vectors[a], vectors[b]))
            if any(file_hash(p) != expected for p, expected in protected.items()):
                raise RuntimeError('Independent audit changed a normal trajectory')
            durable(directory / 'results.json', dict(**binding, events=findings, normal_trajectories_unchanged=True,
                    unique_full_audits=len(full), unique_validation_vectors=len(vectors),
                    containers=len(records), lifecycle_seconds=sum(r['total_seconds'] for r in records),
                    complete_audit_host_wall_seconds=perf_counter() - started, observer=observed,
                    measurement_kind='actual_docker', no_fitness_import_into_search=True))
            finished = datetime.now(timezone.utc)
            if 'continuation' in plan:
                origin, origin_binding = round_origin(plan, root, binding, 1)
                grant = read_bound(origin / 'generation_grant_started.json', **origin_binding)
            began = datetime.fromisoformat(grant['started_at_utc'])
            durable(root / 'campaign_closed.json', dict(**binding, status='completed',
                    generation_calls=sum(row['api_attempts'] for pool, _ in closed_rounds for row in pool['candidates']),
                    finished_at_utc=finished.isoformat(), calendar_wall_seconds_including_review=(finished - began).total_seconds(),
                    normal_active_wall_seconds=sum(pool['generation_wall_seconds'] + closed['normal_round_wall_seconds']
                                                   for pool, closed in closed_rounds),
                    independent_audit_host_wall_seconds=perf_counter() - started,
                    normal_containers=sum(closed['used'] for _, closed in closed_rounds),
                    audit_containers=len(records), main_calls=0, heldout_access=False))
    except BaseException as exc:
        durable(root / 'stopped.json', dict(**binding, stage='independent_audit', error=str(exc), no_retry=True))
        raise

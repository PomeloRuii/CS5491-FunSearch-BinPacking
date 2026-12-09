"""Freeze or verify the inactive main-study proposal. No dispatch entry point."""
import argparse
from copy import deepcopy
from pathlib import Path
import random

import numpy as np

from phase3.live_pilot_v1 import run, runtime
from phase3.live_pilot_v1.cuda_continuation import TARGET as V4_PLAN
from phase3.live_pilot_v1.engine import SETTINGS
from generation_policy_v3 import policy, sampling_seed

from .prompt import PROMPT_ID


HERE = Path(__file__).resolve().parent
PROTOCOL = HERE / 'protocol.json'
MANIFEST = HERE / 'inactive_execution_request.json'
V4_PLAN_SHA256 = 'b8b7ad4321b08f2c142e234eb69030742b6e94856a3d0fbac6d4d23ebf41820c'
V4_CLOSURE_SHA256 = '5c0b5dfed1c7a130325ee232ab5034337c119351117dd3622b6904b10dfa3ef1'
AUDIT_SEED = 54922001
SKIP_TYPES = ('skipped_behavioral', 'exact_repeat_of_behavioral_skip')
AUDIT_EVENTS_PER_PAIR = 6
CALLS_PER_RUN = 60


def seeded_checkpoint(base, seed):
    """Derive a pair-specific initial island checkpoint by mutating only the RNG seed."""
    checkpoint = deepcopy(base)
    state = np.random.RandomState(seed).get_state()
    checkpoint['numpy_rng'] = [state[0], state[1].tolist(), *state[2:]]
    checkpoint['python_rng'] = random.Random(seed).getstate()
    return checkpoint


def wave(pair, ordinal):
    """One matched ordinal, in serial order, with a common decoding seed."""
    seed = sampling_seed(pair, ordinal)
    if pair not in (0, 1, 2):
        raise ValueError('Not a main-study pair')
    offset = (pair + ordinal - 1) % len(run.MODES)
    return dict(ordinal=ordinal, seed=seed, order=list(run.MODES[offset:] + run.MODES[:offset]))


def select_audit_events(pair, outcomes):
    """Rank by predeclared seed and ordinal alone, before viewing audit outcomes."""
    if type(pair) is not int or pair not in (0, 1, 2):
        raise ValueError('Unknown main-study pair')
    ordinals = [event['ordinal'] for event in outcomes]
    if (any(type(n) is not int or not 1 <= n <= CALLS_PER_RUN for n in ordinals)
            or len(set(ordinals)) != len(ordinals)):
        raise ValueError('Audit sampling requires one outcome per actual ordinal')
    eligible = [event for event in outcomes if event['status'] in SKIP_TYPES]
    return sorted(eligible, key=lambda e: (runtime.digest([AUDIT_SEED, pair, e['ordinal']]), e['ordinal']))[
        :AUDIT_EVENTS_PER_PAIR]


def build_protocol(pilot):
    """Assemble the frozen 540-request, 3-pair, 60-wave matched main-study specification."""
    base_path = runtime.PROJECT / pilot['checkpoint_path']
    if runtime.file_hash(base_path) != pilot['checkpoint_sha256']:
        raise PermissionError('Initial checkpoint changed')
    base = runtime.read(base_path)
    policy_v3 = policy()
    pairs = []
    for pair, db_seed in zip(policy_v3['main_run_stream_ids'], policy_v3['main_database_seeds_by_run'], strict=True):
        initial = seeded_checkpoint(base, db_seed)
        pairs.append(dict(pair=pair, database_seed=db_seed, sampling_seed_first=wave(pair, 1)['seed'],
                          sampling_seed_last=wave(pair, CALLS_PER_RUN)['seed'],
                          initial_checkpoint_canonical_sha256=runtime.digest(initial),
                          first_method_order=wave(pair, 1)['order']))
    if [(p['pair'], p['database_seed']) for p in pairs] != [(0, 5491), (1, 5492), (2, 5493)]:
        raise PermissionError('Originally declared paired seeds changed')
    total = len(pairs) * len(run.MODES) * CALLS_PER_RUN
    max_unique_audit = 2 * len(pairs) * AUDIT_EVENTS_PER_PAIR
    normal = dict(generation=total, containers=total, full=total, fingerprint=len(pairs)*CALLS_PER_RUN)
    audit = dict(generation=0, containers=2*max_unique_audit, full=max_unique_audit, fingerprint=max_unique_audit)
    return dict(
        schema='cs5491-main-study-protocol-v1',
        question='At matched generation budgets, how does S2-N16 affect full evaluations, search time and packing quality relative to Exact and Standard?',
        proposal_sha256=pilot['proposal_sha256'],
        v4_closeout_commit='45dd475d6d3aca2ea024f1c5104cbad98777538a',
        v4_protocol_sha256=pilot['protocol_sha256'],
        v4_continuation_plan_sha256=V4_PLAN_SHA256,
        v4_campaign_closure_sha256=V4_CLOSURE_SHA256,
        model=dict(pilot['generation_settings'], prompt_id_actual=PROMPT_ID),
        context_length=pilot['context_length'],
        shared_settings={key: pilot[key] for key in ('worker_version','static_policy','runtime_validity',
                         'images','development_canonical_sha256','s2_bank_path','s2_bank_canonical_sha256',
                         'validation_bank_path','validation_bank_canonical_sha256','preload_keep_alive_seconds',
                         'maximum_request_response_bytes','deadline_seconds','checkpoint_path','checkpoint_sha256')},
        initial_feedback=pilot['initial_feedback'],
        modes=SETTINGS,
        calls_per_run=CALLS_PER_RUN,
        pairs=pairs,
        schedule='Complete pairs in ascending order. At each ordinal, rotate Standard/Exact/S2 left by (pair + ordinal - 1) modulo 3. Both generation and processing use that order; close all three decisions before the next ordinal.',
        checkpoint_rule='Preserve base checkpoint contents except both RNG states, independently seeded by the pair database seed. Record separate initial checkpoint files and fresh databases, caches and ledgers for all nine runs. Preserve upstream island-reset rules and exclude paused time from the database active clock.',
        budget=dict(normal=normal, independent_audit=audit, total={k:normal[k]+audit[k] for k in normal},
                    known_logged_pilot_calls=51, earlier_connectivity_count=None, main_calls_consumed=0,
                    max_service_preloads=total, max_generation_http_seconds=total*pilot['generation_settings']['request_timeout_seconds'],
                    summed_worker_deadline_seconds=(normal['containers']+audit['containers'])*pilot['deadline_seconds']),
        quality_metrics=dict(
            full_evaluations='Count full-start stages as attempts and accepted complete group coverage as valid completions; report rejected/failed full attempts separately.',
            full_avoided='Count static-valid candidate events with skipped_exact, skipped_behavioral or exact_repeat_of_behavioral_skip; report each separately. Exclude static/runtime failures and missing dispatches from skip savings.',
            fingerprint='Count started invocations, recoverable F1 full fallbacks, fallback fraction over fingerprint attempts, pure decision time and enclosing phase time.',
            global_best='Save aggregate incumbent and both family scores at ordinal 0 and every terminal ordinal. Compare at 10/20/30/40/50/60 on complete matched prefixes. Select the best registered program with lowest island ID on a tie.',
            island_best='Capture selected island and its best immediately before each skip, and the contemporaneous global best.',
            missed_opportunity='For each audited skip event report independent fitness minus each historical threshold; positive if margin > 1e-9. Compare family scores and validation decisions against its representative, and retain invalid/incomplete audits as such.',
            registration_diversity='Report cumulative new registration events and unique normalized exact-source identities per island and per run, plus unique identities in final island populations. Archive reset and prompt transitions separately.',
            packing_quality='Report positive mean bins for OR3 and Weibull separately for the recorded global incumbent. Preserve original equal-family aggregate fitness. Reuse same-data trusted First Fit/Best Fit anchors where verified.',
        ),
        audit=dict(eligible_statuses=list(SKIP_TYPES), seed=AUDIT_SEED, max_events_per_s2_run=AUDIT_EVENTS_PER_PAIR,
                   order='For each S2 run, sort eligible events by canonical SHA-256 of [seed, pair, ordinal], then ordinal. Select the first six after normal search closes.',
                   deduplication='Keep every selected event and its historical thresholds. Deduplicate full and validation tasks by raw source SHA-256 across the sample under identical audited inputs and policy; bind one original source and its representative per event.',
                   coverage='One independent full development evaluation and one validation-only 256-state fingerprint per unique source. Report eligible, sampled and complete denominators by run and skip type. No replacement for failed tasks.',
                   isolation='Only development inputs and the frozen development-side validation bank. Audit cannot alter search state or prompts. No held-out access. No counterfactual descendants measured.'),
        timing=dict(
            primary='Sum exclusive method-owned monotonic intervals from prompt construction for each attempted ordinal through durable normal closure. Includes readiness, request, host and worker processing; excludes time other methods are running, human review pauses, documented downtime and independent audit.',
            components=['database restore and prompt construction','readiness','generation HTTP','response parsing and extraction',
                        'static validation','exact/C1 lookup','fingerprint phase','Docker startup and policy checks',
                        'full evaluation phase','Docker cleanup','registration, checkpoint and durable receipt writes'],
            nested=['pure fingerprint decision compute','pure packing compute','complete container lifecycle and non-compute overhead'],
            exclusions=['human authorization and waiting pauses','infrastructure downtime and recovery','independent audit wall and worker timings'],
            calendar='Report first prompt start to final normal closure for each run, including interleaving and pauses. Report shared wave orchestration and full campaign calendar separately, without allocating shared time to methods.',
            analysis='Report per-run totals and three matched-pair differences for S2 minus Exact and S2 minus Standard, with mean and range. Report incomplete prefixes separately; do not replace missing calls or pool unmatched endpoints.',
        ),
        authority=dict(generation='Separate direct approval binds the main protocol, one-use attempt identity and at most one paired block (180 calls). A single campaign-wide grant is possible only with explicit per-block sublimits.',
                       execution='At each live wave, separately review actual raw source and body hashes and approve one exact-hash manifest covering up to three normal scopes. No unknown-source dispatch. Prior identical bytes may be referenced only with a fresh binding to this slot, image, task, inputs and policy.',
                       audit='After all normal runs close, freeze a separate deduplicated source/task manifest and obtain a separate exact-hash audit approval.',
                       ledger='Reserve generation immediately before transport and tasks before worker dispatch. Atomically bind attempt, pair, mode, ordinal, budgets, exact scope and previous receipt chain. Missing or uncertain receipts never free reservations.',
                       stop='On HTTP/protocol, authority, seal, cleanup or history failure, halt all dispatch under the active grant. Preserve bytes and counters. Only a newly approved continuation can use remaining unreserved ordinals, after verified reconciliation. Never retry or replay a consumed or uncertain request.',
                       rejection='An invalid/truncated candidate counts as its generation; a confirmed runtime-invalid result may close without registration after verified cleanup. No replacement or synthetic fitness.',
                       worker='Reuse pinned Docker isolation, serial disposable workers, original deadlines and validity. No generated code on host. No retries or reset of consumed authority.'),
        launch_ready=False, main_campaign_enabled=False, heldout_access=False, retries=0, parallelism=1,
    )


def verified_v4():
    """Verify V4 mini-pilot archive seals before building the main-study protocol."""
    pilot = runtime.verify_plan(V4_PLAN, V4_PLAN_SHA256)
    root = runtime.attempt_root(runtime.attempt_binding(pilot, V4_PLAN_SHA256))
    closure = root / 'campaign_closed.json'
    if runtime.file_hash(closure) != V4_CLOSURE_SHA256:
        raise PermissionError('Closed V4 evidence changed')
    run.inputs(pilot)
    return pilot


def build_request(pilot):
    """Build the unapproved main-study request pinning protocol, scripts, and V4 evidence."""
    controls = dict(pilot['control_sha256'])
    for path in (V4_PLAN, HERE/'prompt.py', HERE/'protocol.py', HERE/'test_offline.py', HERE/'README.md'):
        controls[path.relative_to(runtime.PROJECT).as_posix()] = runtime.file_hash(path)
    return dict(schema='cs5491-main-study-inactive-request-v1',
                protocol_path=PROTOCOL.relative_to(runtime.PROJECT).as_posix(),
                protocol_sha256=runtime.file_hash(PROTOCOL), controls=controls,
                approved=False, generation_authorized=False, execution_authorized=False,
                audits_authorized=False, heldout_authorized=False, launch_ready=False,
                requires_new_verified_main_controller_and_fresh_grants=True)


def verify(expected):
    """Verify frozen main-study request and protocol hashes against expected constants."""
    if runtime.file_hash(MANIFEST) != expected:
        raise PermissionError('Inactive manifest seal changed')
    pilot = verified_v4()
    if runtime.read(MANIFEST) != build_request(pilot) or runtime.read(PROTOCOL) != build_protocol(pilot):
        raise PermissionError('Inactive protocol, controls or limits differ')
    return runtime.file_hash(PROTOCOL)


def main():
    """CLI entry point for freezing or verifying the main-study protocol."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('freeze', 'verify'))
    parser.add_argument('--expected-sha256')
    args = parser.parse_args()
    if args.action == 'freeze':
        if PROTOCOL.exists() or MANIFEST.exists():
            raise PermissionError('Do not regenerate an existing frozen request')
        pilot = verified_v4()
        runtime.durable(PROTOCOL, build_protocol(pilot))
        runtime.durable(MANIFEST, build_request(pilot))
    expected = args.expected_sha256 if args.action == 'verify' else runtime.file_hash(MANIFEST)
    print('Protocol SHA-256', verify(expected))
    print('Inactive manifest SHA-256', expected)


if __name__ == '__main__':
    main()

"""Reuse the existing one-use Docker transport with newly reviewed source scopes."""
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import importlib.abc
import json
import os
from pathlib import Path
import re
import subprocess
import sys
from time import perf_counter
from urllib import request, error

from phase3.state_policy_v2.transport import Authority as ExistingAuthority, Runner, durable
from phase3.state_policy_v2.freeze import PROJECT, file_hash
from phase3.state_policy_v2.states import digest
from generation3 import fixed_config, EventLog
from ollama_adapter import OllamaAdapter, NoRedirect, MAX_RESPONSE_BYTES
from ollama_readiness import preload
from static_policy import validate
from candidates import Candidate
from generation_policy_v4 import PROMPT_ID as CONTRACT_PROMPT_ID

HERE = Path(__file__).resolve().parent
PROTOCOL_SHA256 = 'ed8b23c1d6822e224a3454ca1467dafd707f70fc839108c894cfe51a07ec4e08'
V3_ATTEMPT_SHA256 = '7e5c821e660ba61772443e5110738ac2557b33158bb05a435b64d77eb2288b88'
CONTRACT_SCHEMA = 'live-feedback-mini-pilot-attempt-prompt-v4'
IDENTITY_FIELDS = {'schema', 'control_sha256', 'protocol_sha256', 'attempt_id', 'previous_attempt',
                   'prior_round1', 'continuation'}


def read(path):
    """Read and parse a UTF-8 JSON file from ``path``."""
    return json.loads(Path(path).read_text(encoding='utf-8'))


def read_bound(path, **binding):
    """Read a JSON file and assert every ``binding`` key-value pair matches."""
    value = read(path)
    if any(value.get(key) != expected for key, expected in binding.items()):
        raise PermissionError('Attempt or round binding differs: ' + str(path))
    return value


def approval(path, expected, kind, **binding):
    """Verify a single-use JSON approval receipt against manifest hash and fields."""
    value = read_bound(path, **binding)
    if (value.get('approved') is not True or value.get('manifest_sha256') != expected
            or value.get('kind') != kind or not value.get('user_authorization_verbatim')
            or not value.get('recorded_at_utc')
            or kind == 'live_source_execution' and value.get('residual_risks_acknowledged') is not True):
        raise PermissionError('Fresh explicit approval of this exact finite scope is required')
    return value


def attempt_binding(plan, request_hash):
    """Extract attempt provenance fields from a verified pilot plan."""
    return dict(protocol_sha256=plan['protocol_sha256'], attempt_id=plan['attempt_id'],
                plan_sha256=request_hash)


def attempt_root(binding):
    """Resolve and return the attempt output directory under ``local_runs``."""
    return HERE / 'local_runs' / 'attempts' / binding['protocol_sha256'] / binding['attempt_id']


def first_round(plan):
    """Initialize the round-1 attempt directory and checkpoint binding."""
    return plan['continuation']['start_round'] if 'continuation' in plan else 1


def round_origin(plan, root, binding, number):
    """Return the bound round metadata dictionary for pilot round ``number``."""
    if number < first_round(plan):
        origin = plan['continuation']['origin']
        return attempt_root(origin), origin
    return root, binding


def grant_fields(plan):
    """Validate and normalize the pilot generation grant fields."""
    fields = dict(allocation=plan['generation_calls'])
    if 'continuation' in plan:
        continuation = plan['continuation']
        fields.update(continuation_sha256=digest(continuation), inherited_usage=continuation['used'],
                      remaining_at_start=continuation['remaining'])
    return fields


def previous_evidence():
    """Accept only the preserved Round 1 readiness stop with zero reservations."""
    root = HERE / 'local_runs' / PROTOCOL_SHA256
    grant_path = HERE / 'approvals/generation_round1_logger_recovery.json'
    marker = read(root / 'generation_grant_started.json')
    stop = read(root / 'stopped.json')
    ready = read(root / 'round_01/standard/service_preload/readiness.json')
    if (marker['manifest_sha256'] != PROTOCOL_SHA256 or marker['allocation'] != 18
            or marker['no_resume_after_failure'] is not True
            or marker['approval_sha256'] != file_hash(grant_path)
            or stop != dict(stage='generation', round=1, error='Resident digest, VRAM or declared context differs',
                            no_retry=True, completed_request_outcomes=[])
            or ready['status'] != 'FAIL' or ready['error'] != stop['error']
            or ready['candidate_generation_requests'] != 0 or ready['candidate_source_executions'] != 0):
        raise PermissionError('Previous attempt is not the zero-dispatch readiness stop')
    service_files = {'ollama_ps.txt', 'preload_request.json'} | {
        name + suffix for name in ('preload_response', 'ps_after', 'ps_before', 'tags', 'version')
        for suffix in ('.bin', '_transport.json')}
    allowed = {'generation_grant_started.json', 'stopped.json', 'round_01/standard/events.jsonl',
               'round_01/standard/service_preload/readiness.json'} | {
        'round_01/standard/service_preload/' + name for name in service_files}
    entries = {p.relative_to(root).as_posix(): p for p in root.rglob('*')}
    directories = {'round_01', 'round_01/standard', 'round_01/standard/service_preload'}
    if (set(entries) != allowed | directories or any(not entries[p].is_dir() for p in directories)
            or any(not p.resolve().is_relative_to(root.resolve()) for p in entries.values())):
        raise PermissionError('Previous attempt contains unexpected generation or dispatch evidence')
    evidence = {rel: file_hash(entries[rel]) for rel in sorted(allowed)}
    return dict(state_dir=root.relative_to(PROJECT).as_posix(),
                stopped_sha256=evidence['stopped.json'], evidence_sha256=digest(evidence),
                files_sha256=evidence, approval_sha256=marker['approval_sha256'],
                candidate_generation_requests=0, candidate_execution_dispatches=0)


def contract_protocol(original):
    """Verify V4 prompt contract and protocol alignment against baseline."""
    protocol = {k: v for k, v in original.items() if k not in IDENTITY_FIELDS}
    protocol['generation_settings'] = dict(protocol['generation_settings'], prompt_id_actual=CONTRACT_PROMPT_ID)
    protocol['known_logged_calls_before'] += 3
    protocol['known_logged_maximum_after'] += 3
    return protocol


def prior_round1_evidence():
    """Verify and load archived Round 1 evidence before Round 2 continuation."""
    path = HERE / 'inactive_attempt_request.json'
    if file_hash(path) != V3_ATTEMPT_SHA256:
        raise PermissionError('Preserved v3 attempt request changed')
    v3 = read(path)
    binding = attempt_binding(v3, V3_ATTEMPT_SHA256)
    root = attempt_root(binding)
    grant = HERE / 'approvals/round1_context32768_recovery_01.json'
    marker = read_bound(root / 'generation_grant_started.json', **binding, approval_sha256=file_hash(grant))
    round_dir = root / 'round_01'
    pool = round_dir / 'pool.json'
    source_request = round_dir / 'execution_request.json'
    rows = read_bound(pool, **binding, round=1)['candidates']
    scoped = read_bound(source_request, **binding, round=1, pool_sha256=file_hash(pool))
    attempts = set(root.rglob('transport_attempt_started.json'))
    if ([row['mode'] for row in rows] != v3['round_orders'][0]
            or any(row['status'] != 'static_rejected' or row['api_attempts'] != 1
                   or row['http_status'] != 200 or row['finish_reason'] != 'stop' for row in rows)
            or {row['source_sha256'] for row in rows} != {
                '58c51ac9e6dcf49ce66b59f00341236c54d82b47c09a63d3be7224cb25d6ad73'}
            or scoped['dispatch_slots']
            or attempts != {round_dir / mode / 'transport_attempt_started.json' for mode in v3['modes']}
            or any(p.name in ('stopped.json', 'normal_state', 'audit_state', 'dispatch.json', 'terminal.json')
                   for p in root.rglob('*'))):
        raise PermissionError('Prior v3 Round 1 accounting differs')
    files = {p.relative_to(root).as_posix(): file_hash(p) for p in sorted(root.rglob('*')) if p.is_file()}
    return dict(**binding, state_dir=root.relative_to(PROJECT).as_posix(), evidence_sha256=digest(files),
                approval_sha256=marker['approval_sha256'], source_manifest_sha256=file_hash(source_request),
                files_sha256=files, generation_requests=3, successful_responses=3,
                static_rejected=3, unique_source_sha256=rows[0]['source_sha256'],
                candidate_evaluations=0, registrations=0)


def verify_plan(path, expected):
    """Verify the sealed V4 pilot plan hash and all pinned source dependencies."""
    if file_hash(path) != expected:
        raise PermissionError('Live attempt request seal changed')
    plan = read(path)
    schema = plan.get('schema')
    if (schema not in ('live-feedback-mini-pilot-attempt-v1', CONTRACT_SCHEMA)
            or not re.fullmatch(r'[a-z0-9][a-z0-9-]{0,63}', plan.get('attempt_id', ''))):
        raise PermissionError('A sealed replacement request with an explicit attempt ID is required')
    original_path = HERE / 'inactive_request.json'
    if file_hash(original_path) != PROTOCOL_SHA256:
        raise PermissionError('Original protocol seal changed')
    original = read(original_path)
    if schema == CONTRACT_SCHEMA:
        protocol = contract_protocol(original)
        protocol_sha256 = digest(protocol)
        if plan['prior_round1'] != prior_round1_evidence():
            raise PermissionError('Preserved v3 Round 1 evidence changed')
    else:
        protocol = {k: v for k, v in original.items() if k not in IDENTITY_FIELDS}
        protocol_sha256 = PROTOCOL_SHA256
    if (plan['protocol_sha256'] != protocol_sha256
            or {k: v for k, v in plan.items() if k not in IDENTITY_FIELDS} != protocol):
        raise PermissionError('Frozen research protocol differs')
    if not original['control_sha256'].keys() <= plan['control_sha256'].keys():
        raise PermissionError('Replacement request omitted original controls')
    if plan['previous_attempt'] != previous_evidence():
        raise PermissionError('Preserved previous attempt evidence changed')
    if 'continuation' in plan:
        from .cuda_continuation import ATTEMPT_ID, evidence, original_plan
        origin = original_plan()
        if (schema != CONTRACT_SCHEMA or plan['attempt_id'] != ATTEMPT_ID
                or not origin['control_sha256'].keys() <= plan['control_sha256'].keys()
                or plan['continuation'] != evidence(origin)):
            raise PermissionError('Sealed continuation lineage or accounting differs')
    for rel, expected_hash in plan['control_sha256'].items():
        target = (PROJECT / rel).resolve()
        if not target.is_relative_to(PROJECT) or file_hash(target) != expected_hash:
            raise PermissionError('Sealed dependency changed: ' + rel)
    return plan


def load_candidate(pool_path, row):
    """Load a saved candidate source file and verify its SHA-256 digest."""
    path = (PROJECT / row['source_file']).resolve()
    if not path.is_relative_to(PROJECT) or file_hash(path) != row['source_sha256']:
        raise PermissionError('Generated source changed')
    return Candidate(path.read_bytes().decode('utf-8'), 'ollama', row['finish_reason'],
                     row['generation_seconds'], row.get('usage'),
                     dict(row, artifact_manifest_sha256=file_hash(pool_path)))


def generate_once(directory, pending, cfg, candidate_id, payload):
    """One generation only, after authorized caller's readiness check. Never repair."""
    outcome = dict(candidate_id=candidate_id, origin='ollama', status='request_failed',
                   expected_name=pending['expected_name'], source_sha256=None,
                   sampling_seed=cfg.seed, api_attempts=1)
    durable(directory / 'transport_attempt_started.json',
            dict(payload_sha256=digest(payload), timestamp=datetime.now(timezone.utc).isoformat()))
    start = perf_counter()
    try:
        req = request.Request(cfg.base_url + '/chat/completions',
              data=json.dumps(payload, ensure_ascii=False, allow_nan=False).encode(),
              headers={'Content-Type': 'application/json'})
        opener = request.build_opener(request.ProxyHandler({}), NoRedirect())
        try:
            with opener.open(req, timeout=cfg.request_timeout_seconds) as response:
                raw = response.read(MAX_RESPONSE_BYTES + 1); outcome['http_status'] = response.status
        except error.HTTPError as exc:
            raw = exc.read(MAX_RESPONSE_BYTES + 1)
            (directory / 'raw_http_response.bin').write_bytes(raw)
            outcome['http_status'] = exc.code
            raise
        (directory / 'raw_http_response.bin').write_bytes(raw)
        outcome['raw_response_sha256'] = hashlib.sha256(raw).hexdigest()
        if len(raw) > MAX_RESPONSE_BYTES: raise ValueError('Response exceeds 1 MiB')
        value = json.loads(raw); durable(directory / 'response.json', value)
        # Preserve text/usage even if subsequent protocol/static checks reject it.
        outcome.update(usage=value.get('usage'), response_model=value.get('model'), response_id=value.get('id'))
        choices = value.get('choices')
        if not isinstance(choices, list) or len(choices) != 1: raise ValueError('Expected one candidate')
        choice = choices[0]; message = choice.get('message', {})
        text = message.get('content')
        if isinstance(text, str):
            source = directory / 'source.py.txt'; source.write_bytes(text.encode('utf-8'))
            outcome.update(source_file=source.relative_to(PROJECT).as_posix(),
                           source_sha256=file_hash(source), finish_reason=choice.get('finish_reason'))
        if value.get('model') != cfg.model or message.get('tool_calls') or message.get('function_call') or not isinstance(text, str):
            raise ValueError('Unexpected model/message structure')
        try:
            parsed, static = validate(text, pending['expected_name'], choice.get('finish_reason'))
            outcome.update(status='static_valid_pending_execution_approval', static=static)
        except (ValueError, SyntaxError) as exc:
            outcome.update(status='static_rejected', failure_reason=str(exc))
    except Exception as exc:
        outcome.update(failure_type=type(exc).__name__, failure_reason=str(exc), hard_stop=True)
    finally:
        outcome['generation_seconds'] = perf_counter() - start
        durable(directory / 'candidate.json', outcome)
    return outcome


def verify_round_budget(slots, plan):
    """Enforce per-round container, full-eval, and fingerprint budget limits."""
    if len({s['slot_id'] for s in slots}) != len(slots):
        raise PermissionError('Duplicate task slot')
    if any(s['role'] not in ('normal', 'audit_full', 'validation_vector') for s in slots):
        raise PermissionError('Unknown task role')
    for phase, limits in plan['budget_breakdown'].items():
        part = [s for s in slots if (s['role'] == 'normal') == (phase == 'normal')]
        usage = dict(containers=len(part), full=sum(s['task']['allow_full'] for s in part),
                     fingerprint=sum(s['task']['action'] != 'full' for s in part))
        if any(usage[key] * len(plan['round_orders']) > limit for key, limit in limits.items()):
            raise PermissionError('Round tasks exceed the shared Pilot budget')


class SourceAuthority(ExistingAuthority):
    """Same reserve/terminal/accept checks; new exact-source finite round grant."""
    def __init__(self, source_path, expected, approval_path, plan, binding, number, phase):
        """Verify round approval and lock exclusive container dispatch directory."""
        root = attempt_root(binding)
        origin, scope_binding = round_origin(plan, root, binding, number)
        folder = origin / f'round_{number:02d}'
        inherited = origin != root
        if (not 1 <= number <= 6 or Path(source_path) != folder / 'execution_request.json'
                or phase not in ('normal', 'audit') or (root / 'stopped.json').exists()
                or inherited and phase != 'audit'):
            raise PermissionError('Source scope is outside the active attempt')
        read_bound(root / 'generation_grant_started.json', **binding, **grant_fields(plan))
        if inherited:
            read_bound(root / 'independent_audit/started.json', **binding, status='consumed_no_retry',
                       normal_rounds=len(plan['round_orders']))
            closed = read_bound(folder / 'normal_closed.json', **scope_binding, round=number,
                                manifest_sha256=expected, status='PASS')
            grant = read_bound(folder / 'normal_state/campaign_started.json', **scope_binding,
                               round=number, manifest_sha256=expected)
            if (Path(approval_path).resolve() != PROJECT / closed['approval_file']
                    or file_hash(approval_path) != grant['approval_sha256']):
                raise PermissionError('Inherited audit approval changed')
        if file_hash(source_path) != expected: raise PermissionError('Source manifest changed')
        approval(approval_path, expected, 'live_source_execution', **scope_binding, round=number)
        self.request = read_bound(source_path, **scope_binding, round=number)
        pool = folder / 'pool.json'
        if (self.request['pool_path'] != pool.relative_to(PROJECT).as_posix()
                or file_hash(pool) != self.request['pool_sha256']):
            raise PermissionError('Wrong live session/source pool')
        slots = self.request['dispatch_slots']
        verify_round_budget(slots, plan)
        for slot in slots:
            if (slot['slot_id'] != digest({k: v for k, v in slot.items() if k != 'slot_id'})
                    or any(slot.get(k) != v for k, v in dict(scope_binding, round=number).items())):
                raise PermissionError('Source task seal differs')
        self.root = (root / 'independent_audit' / f'round_{number:02d}' if inherited
                     else folder / (phase + '_state'))
        self.root.mkdir(exist_ok=False)
        durable(self.root / 'campaign_started.json', dict(status='consumed_no_resume',
                **binding, round=number, manifest_sha256=expected, phase=phase,
                approval_sha256=file_hash(approval_path),
                **({'scope_origin': scope_binding} if inherited else {})))
        self.slots = [s for s in slots if (s['role'] == 'normal') == (phase == 'normal')]
        self.pending = None; self.completed = []; self.active = None
        self.reps = self.request['approved_representatives']


@contextmanager
def evaluation_guard():
    """Docker-only subprocesses, no network or legacy/held-out host data reads."""
    from container_runner import docker_path
    from phase3.fused_followup_v1.recovery_v1_1.windows_popen_guard import validate_popen
    docker = docker_path()
    if not docker: raise PermissionError('Existing Docker CLI unavailable')
    active = [True]; evidence = dict(blocked=[], docker_commands=[])
    class NoLegacy(importlib.abc.MetaPathFinder):
        """Meta-path import blocker preventing legacy or held-out dataset imports."""
        def find_spec(self, fullname, path=None, target=None):
            """Raise ``ImportError`` if any blocked legacy dataset module is imported."""
            if active[0] and 'bin_packing_utils' in fullname:
                raise PermissionError('Legacy data import forbidden')
    finder = NoLegacy(); sys.meta_path.insert(0, finder)
    def hook(event, args):
        """Audit hook blocking host writes/opens to sealed data or held-out paths."""
        if not active[0]: return
        if event == 'socket.connect': raise PermissionError('No network during evaluation/audit')
        if event == 'subprocess.Popen':
            evidence['docker_commands'].append(validate_popen(args[0], args[1], docker))
        if event == 'open' and isinstance(args[0], (str, bytes)):
            path = Path(os.fsdecode(args[0])).resolve()
            if path.is_relative_to(PROJECT):
                rel = path.relative_to(PROJECT).as_posix().lower()
                if ('bin_packing_utils' in rel or 'heldout' in rel or rel.startswith('phase2/data/')
                        or rel.startswith('phase3/build_contexts/audit/')):
                    evidence['blocked'].append(rel)
                    raise PermissionError('Nondevelopment legacy data access forbidden')
    sys.addaudithook(hook)
    try: yield evidence
    finally:
        active[0] = False; sys.meta_path.remove(finder)

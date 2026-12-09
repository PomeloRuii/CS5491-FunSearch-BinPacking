"""Minimal live wiring. Sources are parsed, never called by this controller."""
from copy import deepcopy
from pathlib import Path
from time import perf_counter

from phase3.state_policy_v2.replay import PolicyReplay
from phase3.state_policy_v2.states import digest
from database_state import snapshot, restore
from generation_policy_v3 import messages_for
from interface import expected_name

MODES = ('standard', 'exact', 's2_n16')
SETTINGS = {
    'standard': dict(name='standard', bank=None, size=0, cache='C0', fallback='F0'),
    'exact': dict(name='exact', bank=None, size=0, cache='C0', fallback='F0'),
    's2_n16': dict(name='s2_n16', bank='S2', size=16, cache='C1', fallback='F1'),
}


class NoFiltering:
    """Standard evaluates repeats; no evaluated or terminal duplicate cache."""
    all = ()

    def exact(self, key):
        """Return ``None`` (Exact filter disabled for Standard mode)."""
        return None
    def wire(self):
        """Return empty representative list for Standard mode."""
        return []
    def retain(self, *args):
        """No-op representative retention for Standard mode."""
        pass


def prompt_dict(prompt):
    """Serialize a FunSearch ``Prompt`` object into JSON metadata."""
    return dict(code=prompt.code, island_id=int(prompt.island_id),
                version_generated=prompt.version_generated)


def stable_database(value):
    """Normalize an island database snapshot using canonical sorted program lists."""
    return {k: v for k, v in value.items() if k != 'reset_age_seconds'}


def logical(row):
    """Extract method-invariant logical fields from an outcome row for comparison."""
    keys = ('candidate_id', 'island_id', 'version_generated', 'status', 'registered',
            'score', 'scores_per_group', 'matched_representative_id', 'fingerprint',
            'provenance', 'best_before', 'best_after', 'selected_island_best_before')
    return {key: row.get(key) for key in keys}


class LiveArm:
    """Single-arm live search engine maintaining independent database and filter caches."""
    def __init__(self, mode, initial, feedback, runner, log, states, bank_hash, prompt_builder=messages_for):
        """Restore checkpoint database and configure Exact or S2-N16+C1+F1 replay state."""
        if mode not in MODES:
            raise ValueError('Unknown live method')
        self.mode = mode
        self.replay = PolicyReplay(runner, SETTINGS[mode], log, initial,
                                   states if mode == 's2_n16' else [],
                                   bank_hash if mode == 's2_n16' else None, True)
        if mode == 'standard': self.replay.reps = NoFiltering()
        self.feedback = deepcopy(feedback)
        self.prompt_builder = prompt_builder
        self.checkpoint = deepcopy(initial)
        self.pending = None

    def prepare(self, ordinal):
        """Sample the next database prompt and build LLM request messages."""
        if self.pending is not None or ordinal != len(self.replay.records) + 1 or not 1 <= ordinal <= 6:
            raise PermissionError('No overlapping, replaced or additional generation')
        # Upstream uses process-global RNGs. Restore this arm before each draw;
        # another arm or the HTTP client must not advance its random stream.
        self.replay.database = restore(self.checkpoint)
        before = snapshot(self.replay.database)
        prompt = self.replay.database.get_prompt()
        context = dict(self.feedback, selected_next_island_id=int(prompt.island_id))
        messages = self.prompt_builder(prompt, context)
        self.pending = dict(ordinal=ordinal, prompt=prompt,
                            database_before_prompt=before,
                            database_after_prompt=snapshot(self.replay.database),
                            database_prompt=prompt_dict(prompt), messages=messages,
                            feedback=context, expected_name=expected_name(prompt))
        return self.pending

    def apply(self, candidate, candidate_id, runner):
        """Run filtering/container evaluation and update checkpoint if accepted."""
        if self.pending is None:
            raise PermissionError('No actual database prompt for this source')
        if candidate.response_metadata.get('expected_name') != self.pending['expected_name']:
            raise PermissionError('Source/version is not this arm\'s requested function')
        self.replay.database = restore(self.pending['database_after_prompt'])
        self.replay.runner = runner
        started = perf_counter()
        row = self.replay.process(candidate, self.pending['prompt'], candidate_id)
        runner.barrier()
        after = snapshot(self.replay.database)
        self.checkpoint = deepcopy(after)
        if row['registered']:
            record = self.replay.executions[-1]
            self.feedback = dict(verified_real_model_feedback=True, candidate_id=candidate_id,
                source_sha256=candidate.response_metadata['source_sha256'],
                evaluated_island_id=row['island_id'], score=row['score'],
                scores_per_group=row['scores_per_group'],
                feedback_receipt_sha256=digest(dict(outcome=logical(row),
                    job_id=record['job_id'], body_sha256=record['body_sha256'],
                    checkpoint=stable_database(after))))
        result = dict(outcome=row, database=after, feedback=deepcopy(self.feedback),
                      evaluation_registration_wall_seconds=perf_counter()-started,
                      worker=(self.replay.executions[-1]
                              if row['status'] in ('evaluated', 'runtime_rejected', 'skipped_behavioral') else None))
        self.pending = None
        return result


class RecordedRunner:
    """AST/database reconstruction only; returns an already verified terminal record."""
    offline = True

    def __init__(self, image, groups, source_hash=None, record=None):
        """Bind an inert recorded container result for deterministic offline replay."""
        self.image = image; self.data = {'development': groups}
        self.source_hash = source_hash; self.record = record; self.calls = 0

    def check_candidate(self, candidate):
        """Verify candidate source hash matches the recorded candidate."""
        import hashlib
        if hashlib.sha256(candidate.text.encode()).hexdigest() != self.source_hash:
            raise PermissionError('Recorded source substitution')

    def run_task(self, candidate, parsed, action, setting, representatives, coverage_supported):
        """Validate task contract and return the deep-copied recorded result."""
        self.check_candidate(candidate)
        if self.record is None or self.calls:
            raise PermissionError('Missing or reused recorded outcome; never execute on host')
        task = self.record['bound_task']
        if (task['action'] != action or task['representatives'] != (representatives if action == 'fused' else [])
                or task['fallback'] != setting['fallback'] or self.record['image'] != self.image):
            raise PermissionError('Recorded task/state contamination')
        self.calls += 1
        return deepcopy(self.record)

    def accept(self, candidate_id, record):
        """No-op acceptance hook for offline recorded replay."""
        pass
    def barrier(self):
        """No-op synchronization barrier for offline recorded replay."""
        if self.record is not None and self.record.get('cleanup_verified') is not True:
            raise RuntimeError('Recorded cleanup uncertain')

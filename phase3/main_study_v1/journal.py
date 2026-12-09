"""Exclusive campaign journal. All scientific receipts are create-only."""
from contextlib import contextmanager
from datetime import datetime, timezone
from math import isfinite
import os
import re

from phase3.live_pilot_v1.runtime import digest, durable, file_hash, read, read_bound


def now():
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).isoformat()


def elapsed(start, end):
    """Compute elapsed seconds between two ISO-8601 timestamps."""
    return max(0.0, (datetime.fromisoformat(end) - datetime.fromisoformat(start)).total_seconds())


def tree(path, omit=()):
    """Hash every regular file in a directory tree for tamper-evident snapshots."""
    return {p.relative_to(path).as_posix(): file_hash(p)
            for p in sorted(path.rglob('*')) if p.is_file() and p.relative_to(path).as_posix() not in omit}


@contextmanager
def exclusive(path):
    """OS lock releases on process death. Durable phase claims still remain."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('a+b') as handle:
        if os.name == 'nt':
            import msvcrt
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield


def grant(path, expected, kind, binding, **scope):
    """Load and verify an explicit single-use approval receipt against expected fields."""
    data = read_bound(path, **binding, **scope, kind=kind, manifest_sha256=expected, approved=True)
    if data.get('approved') is not True or not data.get('user_authorization_verbatim') or not data.get('recorded_at_utc'):
        raise PermissionError('Fresh direct authorization required')
    if datetime.fromisoformat(data['recorded_at_utc']).tzinfo is None:
        raise PermissionError('Authorization timestamp requires a timezone')
    if kind in ('main_source_execution', 'main_independent_audit') and data.get('residual_risks_acknowledged') is not True:
        raise PermissionError('Exact-source worker risk acknowledgement required')
    return dict(receipt=data, sha256=file_hash(path))


class Journal:
    """Append-only campaign directory manager tracking attempts, pairs, waves, and usage."""
    def __init__(self, root, binding, attempt):
        """Bind root directory, manifest provenance, and current attempt identifier."""
        if not re.fullmatch('[a-z0-9][a-z0-9-]{0,63}', attempt or ''):
            raise PermissionError('Explicit one-use attempt ID required')
        self.root, self.binding, self.attempt = root, binding, attempt
        self.attempts = root / 'attempts'

    def pair(self, pair):
        """Return the directory path for matched pair ``pair``."""
        return self.root / f'pair_{pair:02d}'

    def wave(self, pair, ordinal):
        """Return the directory path for wave ``n`` inside ``pair``."""
        return self.pair(pair) / f'wave_{ordinal:02d}'

    def lineage(self):
        """Return ordered attempt-activation JSON paths after checking chain integrity."""
        entries = []
        if self.attempts.exists():
            for i, path in enumerate(sorted(self.attempts.glob('*.json'))):
                row = read_bound(path, **self.binding, index=i,
                                 previous_sha256=file_hash(entries[-1]) if entries else None)
                if path.name != f'{i:03d}-{row["attempt_id"]}.json':
                    raise PermissionError('Attempt chain path differs')
                entries.append(path)
        return entries

    def active(self):
        """Return the latest verified attempt-activation record."""
        entries = self.lineage()
        if not entries or read(entries[-1])['attempt_id'] != self.attempt:
            raise PermissionError('Attempt is missing, superseded, or reused')
        return read(entries[-1])

    def claim(self, generation_grant):
        """Atomically record the initial attempt activation file if no attempts exist yet."""
        if self.root.exists():
            raise PermissionError('Campaign already exists')
        self.attempts.mkdir(parents=True, exist_ok=False)
        durable(self.attempts/f'000-{self.attempt}.json',
                dict(**self.binding, index=0, previous_sha256=None, attempt_id=self.attempt,
                     timestamp=now(), generation_grant=generation_grant))

    def snapshot(self):
        """Compute the canonical SHA-256 tree digest of the campaign journal."""
        return digest(tree(self.root))

    def continue_from(self, approval_path, expected, pair, ordinal, phase):
        """Verify clean interruption recovery and record a continuation attempt entry."""
        entries = self.lineage()
        if not entries or any(read(p)['attempt_id']==self.attempt for p in entries):
            raise PermissionError('Continuation ID reused or missing predecessor')
        old = read(entries[-1])['attempt_id']
        snapshot = self.snapshot()
        if snapshot != expected:
            raise PermissionError('Approved interrupted-state seal differs')
        auth = grant(approval_path, expected, 'main_continuation', self.binding, attempt_id=self.attempt,
                     previous_attempt_id=old, pair=pair, ordinal=ordinal, phase=phase)
        folder=self.wave(pair,ordinal)
        failures=[read(p)['timestamp'] for p in folder.glob('failure.*.json')]
        interrupted=auth['receipt'].get('interrupted_at_utc') or (max(failures) if failures else None)
        downtime=auth['receipt'].get('observed_service_downtime_seconds')
        if downtime is not None and (type(downtime) not in (int,float) or downtime<0 or not isfinite(downtime)):
            raise PermissionError('Observed downtime must be a finite nonnegative measurement')
        timestamp=now()
        durable(self.attempts/f'{len(entries):03d}-{self.attempt}.json',
                dict(**self.binding,index=len(entries),previous_sha256=file_hash(entries[-1]),
                     attempt_id=self.attempt, timestamp=timestamp, predecessor=old,
                     interrupted_state_sha256=snapshot, recovery_scope=dict(pair=pair,ordinal=ordinal,phase=phase),
                     interruption_to_continuation_seconds=elapsed(interrupted,timestamp) if interrupted else None,
                     observed_service_downtime_seconds=downtime,
                     continuation_grant=auth))

    def stage(self, folder, phase, **scope):
        """Record a wave phase transition receipt after checking prior stage seals."""
        current = self.active()
        prior = sorted(folder.glob(f'{phase}.*.json'))
        if prior and (not current.get('recovery_scope') or current['recovery_scope']!=dict(**scope,phase=phase)):
            raise PermissionError('Interrupted phase requires a new exact-state continuation')
        durable(folder/f'{phase}.{self.attempt}.json',dict(**self.binding,**scope,phase=phase,
                                                          attempt_id=self.attempt,timestamp=now()))

    def closed(self, folder):
        """Read and verify a wave's ``closed.json`` seal, or return ``None`` if open."""
        path=folder/'closed.json'
        if not path.exists():
            return None
        value=read_bound(path,**self.binding,status='closed')
        if value['files'] != tree(folder,omit=('closed.json',)):
            raise PermissionError('Closed wave evidence changed')
        if read(folder/'source_request.json')['block_grant_sha256']!=file_hash(folder.parent/'generation_grant.json'):
            raise PermissionError('Closed wave generation grant changed')
        return value

    def next_wave(self, pairs, rounds):
        """Locate the first unclosed ``(pair, ordinal)`` wave or return ``None`` when complete."""
        gap = None
        previous = None
        for pair in range(pairs):
            for n in range(1,rounds+1):
                folder=self.wave(pair,n)
                if gap is None:
                    closure = self.closed(folder)
                    if closure is None:
                        gap=(pair,n)
                    elif (closure.get('previous_closure_sha256')!=previous
                          or (closure.get('pair'),closure.get('ordinal'))!=(pair,n)):
                        raise PermissionError('Matched-wave closure chain differs')
                    else:
                        previous=file_hash(folder/'closed.json')
                elif folder.exists():
                    raise PermissionError('State exists after the first open wave')
        return gap

    def previous_closure(self,pair,ordinal,rounds):
        """Return the closure record for wave ``n - 1`` when ``n > 1``."""
        if ordinal>1:
            return file_hash(self.wave(pair,ordinal-1)/'closed.json')
        if pair>0:
            return file_hash(self.wave(pair-1,rounds)/'closed.json')
        return None


def assert_budget(used, cost, ceiling):
    """Verify that adding ``delta`` to ``used`` stays within every ``limit`` ceiling."""
    if set(used)!=set(ceiling) or set(cost)!=set(ceiling):
        raise PermissionError('Resource counters differ from sealed schema')
    for key, limit in ceiling.items():
        if (type(used[key]) is not int or type(cost[key]) is not int
                or min(used[key],cost[key])<0 or used[key]+cost[key]>limit):
            raise PermissionError('Resource ceiling exceeded: '+key)


def usage(root):
    """Charge uncertain worker reservations at their maximum permitted cost."""
    result=dict(generation=0,containers=0,full=0,fingerprint=0)
    result['generation']=sum(1 for p in root.rglob('transport_attempt_started.json'))
    for directory in root.rglob('workers'):
        for slot in directory.iterdir():
            if not slot.is_dir():
                continue
            reservation=read(slot/'dispatch.json')
            task=reservation['scope']['task']
            result['containers']+=1
            record=slot/'result.json'
            if record.is_file():
                saved=read(record)
                errors=[m.get('error',{}) for m in saved.get('worker_messages',[]) if m.get('kind')=='error']
                confirmed_rejection=(saved.get('status')=='runtime_error' and errors
                    and all(e.get('type')=='ValueError' and e.get('message') in (
                        'Priority scores must be finite real numbers under obp-validity-v1',
                        'priority must return one score for each feasible bin.') for e in errors))
                if (saved.get('cleanup_verified') is True and 'full_evaluation_started' in saved
                        and (saved.get('status')=='ok' or confirmed_rejection)):
                    result['full']+=int(saved['full_evaluation_started'])
                    stages=[m for m in saved.get('worker_messages',[]) if m.get('stage')=='fingerprint_finished']
                    result['fingerprint']+=saved.get('result',{}).get('fingerprint_invocations',
                          max([m.get('fingerprint_invocations',0) for m in stages] or
                              [int(task['action']!='full' and saved.get('status')!='ok')]))
                    continue
            result['full']+=int(task['allow_full'])
            result['fingerprint']+=int(task['action']!='full')
    return result

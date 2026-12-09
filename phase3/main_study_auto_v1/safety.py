"""Deterministic source checks and the existing isolated worker boundary."""
import json
import os

from phase3.live_pilot_v1 import run, runtime
from phase3.main_study_v1.operations import MainAuthority
from phase3.state_policy_v2.replay import checked_terminal
from candidate_runner import verify_candidate_config
from container_runner import cli, discover, docker_path
from static_policy import validate


def verify_backend(safety, slots):
    # Refuse Docker overrides and remote contexts before contacting a daemon.
    """Verify clean local Docker Desktop endpoint and pinned Linux worker images."""
    if any(os.environ.get(name) for name in ('DOCKER_HOST','DOCKER_CONTEXT','DOCKER_API_VERSION')):
        raise PermissionError('Docker endpoint or API overrides are outside this policy')
    docker = docker_path()
    if not docker:
        raise PermissionError('Existing Docker Desktop CLI unavailable')
    endpoint = cli(docker,['context','inspect','--format','{{.Endpoints.docker.Host}}']).stdout.strip()
    if endpoint != safety['daemon_endpoint']:
        raise PermissionError('Pinned local Docker Desktop endpoint differs')
    with runtime.evaluation_guard():
        backend = discover()
        if not backend['usable']:
            raise PermissionError('Docker Linux isolation prerequisites failed: '+backend['reason'])
        images = sorted({s['image'] for s in slots})
        if not set(images) <= set(safety['images'].values()):
            raise PermissionError('Image outside the two approved development workers')
        for image in images:
            item = json.loads(cli(docker,['image','inspect',image]).stdout)[0]
            if (item['Id']!=image or item['Os']!='linux' or item['Config']['User']!=safety['nonroot']
                    or item['Config'].get('Volumes')):
                raise PermissionError('Pinned worker image identity or configuration differs')
    return dict(endpoint=endpoint, images=images, daemon=backend['daemon'])


def verify_sources(campaign, pair, n, folder, scope, generated, arms, safety):
    """Verify wave HTTP responses, prompt feedback, AST policy, and slot manifests."""
    path, pool = folder/'source_request.json', folder/'pool.json'
    rows = [record[0] for record in generated.values()]
    if runtime.read_bound(pool,**scope)['candidates'] != rows:
        raise PermissionError('Saved wave candidate ledger differs')
    saved = runtime.read_bound(path,**scope,approved=False,pool_sha256=runtime.file_hash(pool))
    expected = campaign.source_request(scope,pool,rows,{m:a.replay.reps.wire() for m,a in arms.items()})
    if saved != expected:
        raise PermissionError('Rebuilt exact-source manifest differs')
    by_mode = {slot['configuration']:slot for slot in saved['dispatch_slots']}
    if len(by_mode)!=len(saved['dispatch_slots']) or not set(by_mode)<=set(generated):
        raise PermissionError('Extra or duplicate worker scope')
    checks = []
    for mode,(row,req,_) in generated.items():
        source = (runtime.PROJECT/row['source_file']).resolve()
        if not source.is_relative_to(folder/mode/'generation') or source.name!='source.py.txt':
            raise PermissionError('Candidate source path substitution')
        candidate = runtime.load_candidate(pool,row)
        raw = json.loads((source.parent/'raw_http_response.bin').read_bytes())
        choice = raw['choices'][0]
        if (row['http_status']!=200 or raw['model']!=campaign.plan['model']['model'] or len(raw['choices'])!=1
                or raw != runtime.read(source.parent/'response.json')
                or candidate.text != choice['message']['content']
                or row['finish_reason']!=choice.get('finish_reason')):
            raise PermissionError('Source differs from the sealed model response')
        # Verify this run's independently measured feedback and requested function.
        pending = campaign.pending(arms[mode],req,n)
        arms[mode].pending = None  # The sealed evaluator prepares from the same checkpoint.
        if row['expected_name'] != pending['expected_name']:
            raise PermissionError('Requested priority signature differs')
        try:
            _, static = validate(candidate.text,row['expected_name'],row['finish_reason'])
        except (ValueError,SyntaxError):
            if row['status']!='static_rejected' or mode in by_mode:
                raise PermissionError('Invalid source cannot obtain a worker slot')
            continue
        if row['status']!='static_valid_pending_execution_approval' or static!=row['static'] or static['policy']!=safety['static_policy']:
            raise PermissionError('Static decision differs from saved evidence')
        slot = by_mode[mode]
        task = slot['task']
        if (slot['role']!='normal' or slot['pair']!=pair or slot['ordinal']!=n
                or slot['source_id']!=campaign.candidate_id(mode,n) or slot['source_sha256']!=runtime.file_hash(source)
                or task['dataset']!='development' or task['dataset_sha256']!=safety['development_sha256']
                or task['deadline_seconds']!=safety['worker_deadline_seconds']
                or task['action']!=('fused' if mode=='s2_n16' else 'full')
                or (mode=='s2_n16' and (task['fingerprint_size']!=16 or task['state_bank_sha256']!=safety['state_bank_sha256']))):
            raise PermissionError('Normal slot outside automation policy')
        checks.append(dict(mode=mode,source_id=slot['source_id'],slot_id=slot['slot_id'],
                           source_sha256=slot['source_sha256'],body_sha256=slot['body_sha256']))
    return saved, checks


class AutoAuthority(MainAuthority):
    """Automation authority enforcing per-wave exact-slot approval and isolation telemetry."""
    def reserve(self,candidate,image,task):
        """Verify auto-execution slot approval before reserving a container launch."""
        approval = runtime.read(self.approval_record)
        if (approval.get('origin')!='auto_source_execution'
                or self.active not in approval['receipt']['exact_slots']
                or approval['sha256']!=runtime.digest(approval['receipt'])):
            raise PermissionError('No exact automation authority for this worker')
        super().reserve(candidate,image,task)

    def terminal(self,record):
        # Preserve the worker's actual receipt even when it reveals a failure.
        """Validate worker exit state, container config, cgroup limits, and cleanup."""
        super().terminal(record)
        if record.get('status') not in ('ok','runtime_error') or record.get('cleanup_verified') is not True:
            raise PermissionError('Unexpected worker failure or uncertain cleanup')
        if record['status']=='runtime_error':
            # The frozen predicate classifies errors without consulting data or states.
            checked_terminal(record,record['bound_task'],(),{})
        expected_exit = 0 if record['status']=='ok' else 1
        if record['container_state']['ExitCode']!=expected_exit or record['container_state'].get('OOMKilled'):
            raise PermissionError('Worker exit or resource-limit failure')
        verify_candidate_config(record['inspected_configuration'],self.active['image'])
        contexts = [m['context'] for m in record.get('worker_messages',[]) if m.get('kind')=='context']
        if len(contexts)!=1:
            raise PermissionError('Worker isolation evidence is incomplete')
        context = contexts[0]
        limits = context['limits']
        quota,period = map(int,limits['cpu.max'].split())
        if (context['uid']!=65532 or context['gid']!=65532 or int(context['cap_eff'],16)!=0
                or any(context[key] is not True for key in ('root_read_only','no_new_privileges','seccomp_filtering'))
                or not 0<int(limits['memory.max'])<=536870912 or int(limits['memory.swap.max'])!=0
                or not 1<=int(limits['pids.max'])<=64 or not 0<quota<=period):
            raise PermissionError('Worker isolation evidence differs from the sealed policy')

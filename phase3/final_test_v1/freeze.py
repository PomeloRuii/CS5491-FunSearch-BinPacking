"""Freeze metadata and incumbent identities without reading held-out values."""

from hashlib import sha256
from pathlib import Path

from phase3.live_pilot_v1 import runtime, run
from phase3.main_study_auto_v1 import policy
from phase3.main_study_v1 import protocol
from phase3.main_study_v1.controller import Campaign
from phase3.main_study_v1.journal import Journal
from static_policy import validate
from .worker import task

HERE = Path(__file__).resolve().parent
MAIN = protocol.HERE/'local_runs'/policy.BASE
REQUEST = HERE/'execution_request.json'
MAXIMUM = dict(generation=0, containers=8, full=8, fingerprint=0)
ATTEMPT = 'main-heldout-final-v1-01'
PARTITION_SHA256 = '4814a489ce46634099968a664a761a702c9c02e0ed34a0cdb31ec9c8eec86d03'
AUTOMATION = 'abfeacde05e6f8b3b27f74e6d9bc154f0f62ab8c7fb0fe679cf5380bca53492e'
SOURCES = ('worker.py', 'freeze.py', 'controller.py', 'build_image.py', 'test_final_test.py', 'README.md', '.gitignore')


def contract():
    """Verify partition manifest provenance and return the sealed held-out data contract."""
    meta = runtime.PROJECT/'phase2/data/manifest.json'
    if runtime.file_hash(meta) != PARTITION_SHA256:
        raise PermissionError('Original partition metadata differs')
    value = runtime.read(meta)
    # This request predates the main study and already binds the same split.
    old = runtime.read(runtime.PROJECT/'phase3/generation_request.json')
    if old['control_sha256']['phase2/data/manifest.json'] != PARTITION_SHA256:
        raise PermissionError('Pre-study split provenance differs')
    ids = {g: value['instance_ids'][g]['heldout'] for g in ('OR3', 'Weibull 5k')}
    for group, held in ids.items():
        parts = value['instance_ids'][group]
        if set(held) & (set(parts['development']) | set(parts['audit'])):
            raise PermissionError('Held-out membership overlaps Development or audit')
    if ids != {'OR3':['u500_16','u500_03','u500_17','u500_19'], 'Weibull 5k':['test_4']}:
        raise PermissionError('Previously designated held-out membership changed')
    return dict(dataset_sha256=value['partition_hashes']['heldout'],
                file_sha256=value['files_sha256']['heldout.json'],
                instance_ids=ids, items_per_instance={'OR3':500,'Weibull 5k':5000},
                partition_seed=value['partition_seed'])


def campaign():
    """Load and verify completion of the 60-wave matched main study journal."""
    plan, _, _ = policy.verify(AUTOMATION)
    binding = dict(main_manifest_sha256=policy.BASE, protocol_sha256=runtime.file_hash(protocol.PROTOCOL))
    journal = Journal(MAIN, binding, 'main-auto-pair2-01')
    journal.active()
    if journal.next_wave(3,60) is not None:
        raise PermissionError('Main study is incomplete')
    return Campaign(journal, plan)


def cohort(c):
    """Extract the 9 final Development incumbents (8 unique sources) with full provenance."""
    rows = []
    for pair in range(3):
        for mode in c.plan['modes']:
            final = runtime.read(c.journal.wave(pair,60)/mode/'terminal.json')['database']
            score = max(final['best_scores'])
            island = final['best_scores'].index(score)
            program = final['best_programs'][island]
            prior = runtime.read(c.journal.pair(pair)/f'{mode}.initial.json')['best_scores'][island]
            matches = []
            for n in range(1,61):
                folder = c.journal.wave(pair,n)
                terminal = runtime.read(folder/mode/'terminal.json')
                outcome = terminal['outcome']
                current = terminal['database']['best_scores'][island]
                if (outcome['registered'] and outcome['island_id']==island and current>prior
                        and current==score and terminal['database']['best_programs'][island]==program):
                    row, _, _ = c.generated(folder, mode, c.scope(pair,n))
                    candidate = runtime.load_candidate(folder/'pool.json',row)
                    parsed, static = validate(candidate.text,row['expected_name'],row['finish_reason'])
                    body = run.cm.rename_function_calls(parsed.body,parsed.function_name,'priority')
                    body_hash = sha256(body.encode()).hexdigest()
                    if (body_hash!=terminal['worker']['body_sha256']
                            or run.cm.text_to_function(program).body.strip()!=body.strip()):
                        raise PermissionError('Incumbent body provenance differs')
                    matches.append(dict(pair=pair,method=mode,candidate_id=row['candidate_id'],ordinal=n,island=island,
                        source_file=row['source_file'],source_sha256=row['source_sha256'],body_sha256=body_hash,
                        expected_name=row['expected_name'],pool_file=(folder/'pool.json').relative_to(runtime.PROJECT).as_posix(),
                        pool_sha256=runtime.file_hash(folder/'pool.json'),development_fitness=score,
                        development_scores=outcome['scores_per_group'],static=static,
                        registration_receipt_sha256=runtime.file_hash(folder/mode/'terminal.json')))
                prior=current
            if len(matches)!=1:
                raise PermissionError('Final incumbent has no unique original registration')
            rows.extend(matches)
    if len(rows)!=9 or len({r['source_sha256'] for r in rows})!=8:
        raise PermissionError('Expected nine incumbent provenances and eight raw sources')
    return rows


def make_request():
    """Build the unapproved held-out execution request binding cohort and image."""
    c = campaign()
    data = contract()
    receipt = runtime.read(HERE/'image_receipt.json')
    if receipt['data_values_in_context'] is not False or receipt['contract'] != data:
        raise PermissionError('Data-free image contract differs')
    controls = dict(runtime.read(policy.REQUEST)['controls'])
    for path in (policy.REQUEST, HERE/'image_receipt.json', *(HERE/name for name in SOURCES),
                 runtime.PROJECT/'phase2/data/manifest.json', runtime.PROJECT/'phase3/generation_request.json'):
        controls[path.relative_to(runtime.PROJECT).as_posix()] = runtime.file_hash(path)
    controls.update(receipt['source_sha256'])
    for name, expected in receipt['context_sha256'].items():
        if runtime.file_hash(HERE/'.context'/name)!=expected:
            raise PermissionError('Image build context changed')
    members = cohort(c)
    unique = {}
    for row in members:
        old = unique.setdefault(row['source_sha256'],row)
        if old['body_sha256']!=row['body_sha256']:
            raise PermissionError('Identical raw source has different canonical body')
    slots = []
    for row in unique.values():
        scope = dict(configuration='heldout_full',role='heldout_full',source_id=row['candidate_id'],original_method=row['method'],
            pair=row['pair'],ordinal=row['ordinal'],source_file=row['source_file'],
            source_sha256=row['source_sha256'],body_sha256=row['body_sha256'],expected_name=row['expected_name'],
            pool_sha256=row['pool_sha256'],pool_file=row['pool_file'],task=task(data),
            image=receipt['image'])
        slots.append(dict(scope,slot_id=runtime.digest(scope)))
    by_hash={s['source_sha256']:s['slot_id'] for s in slots}
    for row in members:
        row['slot_id']=by_hash[row['source_sha256']]
    return dict(schema='cs5491-final-heldout-addendum-v1',approved=False,attempt_id=ATTEMPT,
        main_protocol_sha256=runtime.file_hash(protocol.PROTOCOL),automation_sha256=AUTOMATION,
        original_archive_sha256=c.journal.snapshot(),data=data,image=receipt['image'],
        heldout_path='phase2/data/heldout.json',cohort_rule='Final Development incumbent per pair/method; lowest island ID on a Fitness tie.',
        cohort=members,dispatch_slots=slots,maximum=MAXIMUM,controls=controls,
        reuse_rule='Exact raw source and canonical body under identical held-out input, deterministic evaluator, NumPy and image. Preserve all nine provenance rows.',
        comparisons='Compare the nine final incumbents by pair and method at 60 generation attempts. Report OR3 and Weibull mean bins and the unchanged negative equal-family average. No selection or optimization from test outcomes.',
        historical_exposure='Retrospective OR3 split follows earlier whole-OR3 baseline runs and legacy host literal initialization. No claim of pristine historical isolation.',
        timing='Record startup, pure packing, full worker lifecycle, controller wall and cleanup. Held-out costs remain outside normal-search and audit ledgers.',
        changes_search_database=False,model_calls=0,fingerprint_calls=0,retries=0,parallelism=1,
        addendum_after_main=True,entrypoint='phase3.final_test_v1.controller')


def verify(expected):
    """Verify an existing held-out execution request matches the deterministic build."""
    if not expected or runtime.file_hash(REQUEST)!=expected:
        raise PermissionError('Held-out executable request seal differs')
    request=runtime.read(REQUEST)
    if request!=make_request():
        raise PermissionError('Held-out controls, archive, cohort or task bindings differ')
    return request


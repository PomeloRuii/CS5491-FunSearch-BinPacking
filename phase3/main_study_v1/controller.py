"""Serial 60-wave paired search. No action is authorized by a frozen request alone."""
import argparse
from dataclasses import asdict, replace
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace

from phase3.live_pilot_v1 import run, runtime
from phase3.live_pilot_v1.engine import LiveArm, RecordedRunner, logical, stable_database
from database_state import restore
from implementation import programs_database
from interface import expected_name

from .journal import Journal, assert_budget, elapsed, exclusive, grant, now, tree, usage
from .operations import MainAuthority, Runner, generate, slot
from .prompt import messages_for
from .protocol import CALLS_PER_RUN, seeded_checkpoint, wave
from phase3.state_policy_v2.replay import checked_terminal


MODES=run.MODES
SKIPS=('skipped_exact','skipped_behavioral','exact_repeat_of_behavioral_skip')
SERVICE_RECOVERY_PER_RUN=1


def service_readiness_limits(plan):
    """Compute planned and per-run recovery service preload ceilings from the protocol."""
    return dict(planned=plan['budget']['max_service_preloads'],
                recovery=len(plan['pairs'])*len(MODES)*SERVICE_RECOVERY_PER_RUN,
                recovery_per_run=SERVICE_RECOVERY_PER_RUN,recovery_per_ordinal=1)


class MainArm(LiveArm):
    """Live search arm using active search time for upstream FunSearch island resets."""
    def prepare(self, ordinal):
        """Restore checkpoint, sample database prompt, and format V4 substantive feedback."""
        if self.pending is not None or ordinal!=len(self.replay.records)+1 or not 1<=ordinal<=CALLS_PER_RUN:
            raise PermissionError('Ordinal does not follow the measured history')
        self.replay.database=restore(self.checkpoint)
        before=run.snapshot(self.replay.database)
        prompt=self.replay.database.get_prompt()
        context=dict(self.feedback,selected_next_island_id=int(prompt.island_id))
        self.pending=dict(ordinal=ordinal,prompt=prompt,database_before_prompt=before,
                          database_after_prompt=run.snapshot(self.replay.database),
                          database_prompt=run.prompt_dict(prompt),messages=messages_for(prompt,context),
                          feedback=context,expected_name=expected_name(prompt))
        return self.pending

    def apply_measured(self,candidate,candidate_id,runner,active_age,recorded_age=None):
        """Use an explicit active-time clock at upstream registration and replay it exactly."""
        start=perf_counter()
        observation=dict(registration_seconds=0.0,reset_triggered=False,registration_clock_age=None,
                         seconds_since_reset=None)
        register=self.replay.register

        def timed_register(*args):
            """Temporarily patch upstream wall clock with measured active search age during registration."""
            before=perf_counter()
            age=recorded_age if recorded_age is not None else active_age+before-start
            database=self.replay.database
            old_clock=programs_database.time
            reset_islands=database.reset_islands
            # The audited registration guard expects exactly one insertion.
            # Apply the upstream reset immediately after it verifies that insertion.
            database.reset_islands=lambda:None
            database._last_reset_time=0.0
            programs_database.time=SimpleNamespace(time=lambda:age)
            try:
                result=register(*args)
                if database._last_reset_time!=0.0:
                    reset_islands()
                return result
            finally:
                reset=database._last_reset_time!=0.0
                del database.reset_islands
                programs_database.time=old_clock
                database._last_reset_time=old_clock.time()-(0.0 if reset else age)
                observation.update(registration_seconds=perf_counter()-before,reset_triggered=reset,
                                   registration_clock_age=age)
                if reset:
                    observation['reset_perf_counter']=before

        self.replay.register=timed_register
        try:
            result=self.apply(candidate,candidate_id,runner)
        finally:
            self.replay.register=register
        if observation['reset_triggered']:
            observation['seconds_since_reset']=perf_counter()-observation.pop('reset_perf_counter')
        result.update(observation)
        return result


class Campaign:
    """Stateful coordinator managing paired main-study waves, budgets, and receipts."""
    def __init__(self, journal, plan):
        """Bind journal, frozen plan limits, and Development datasets/state banks."""
        self.journal=journal
        self.plan=plan
        self.settings=plan['shared_settings']
        self.root=journal.root
        self.binding=journal.binding
        self.normal_limit=plan['budget']['normal']
        self.audit_limit=plan['budget']['independent_audit']
        self.readiness_limits=service_readiness_limits(plan)
        self.audit_root=self.root/'audit'
        self.groups,self.states=run.inputs(self.settings)

    def scope(self,pair,n):
        """Return the bound provenance dictionary for a ``(pair, ordinal)`` wave."""
        return dict(**self.binding,pair=pair,ordinal=n)

    def current(self,pair,n):
        """Assert journal activity and sequential wave ordering, returning wave directory."""
        self.journal.active()
        if self.journal.next_wave(len(self.plan['pairs']),CALLS_PER_RUN)!=(pair,n):
            raise PermissionError('Only the next open matched wave may advance')
        return self.journal.wave(pair,n)

    def block(self,pair,approval_path):
        """Verify or claim a per-pair generation grant up to 180 requests."""
        directory=self.journal.pair(pair)
        record=directory/'generation_grant.json'
        if not record.exists():
            auth=grant(approval_path,self.binding['main_manifest_sha256'],'main_block_generation',self.binding,
                       attempt_id=self.journal.attempt,pair=pair,maximum_requests=180)
            directory.mkdir(exist_ok=True)
            runtime.durable(record,auth)
        saved=runtime.read(record)
        scope=saved['receipt']
        if (scope.get('kind')!='main_block_generation' or scope.get('approved') is not True
                or scope.get('maximum_requests')!=180 or scope.get('pair')!=pair
                or any(scope.get(k)!=v for k,v in self.binding.items())):
            raise PermissionError('Invalid paired block grant')
        base=runtime.read(runtime.PROJECT/self.settings['checkpoint_path'])
        initial=seeded_checkpoint(base,self.plan['pairs'][pair]['database_seed'])
        expected=self.plan['pairs'][pair]['initial_checkpoint_canonical_sha256']
        if runtime.digest(initial)!=expected:
            raise PermissionError('Paired initial state differs')
        for mode in MODES:
            path=directory/f'{mode}.initial.json'
            if not path.exists():
                runtime.durable(path,initial)
            if runtime.digest(runtime.read(path))!=expected:
                raise PermissionError('Run initial checkpoint changed')

    def generated(self,folder,mode,scope):
        """Return a complete consumed generation; refuse uncertain/failed reservations."""
        path=folder/mode/'generation'
        markers=list(path.rglob('transport_attempt_started.json'))
        if not markers:
            return None
        if len(markers)!=1:
            raise PermissionError('Multiple transport reservations for one run ordinal')
        attempt=markers[0].parent
        closed=runtime.read_bound(attempt/'generated.json',**scope,mode=mode)
        if closed['files']!=tree(attempt,omit=('generated.json',)):
            raise PermissionError('Generation evidence differs')
        req=runtime.read_bound(attempt/'request.json',**scope,mode=mode)
        runtime.read_bound(markers[0],**scope,mode=mode,payload_sha256=runtime.digest(req['payload']))
        row=runtime.read_bound(attempt/'candidate.json',**scope,mode=mode,api_attempts=1,
                               candidate_id=self.candidate_id(mode,scope['ordinal']))
        if (row['status'] not in ('static_rejected','static_valid_pending_execution_approval')
                or row['sampling_seed']!=wave(scope['pair'],scope['ordinal'])['seed']
                or row['source_sha256']!=runtime.file_hash(attempt/'source.py.txt')
                or row['raw_response_sha256']!=runtime.file_hash(attempt/'raw_http_response.bin')):
            raise PermissionError('Previously consumed request is failed or uncertain')
        return row,req,closed

    @staticmethod
    def candidate_id(mode,n):
        """Compute deterministic candidate ID from method index and 1-based ordinal."""
        return MODES.index(mode)*CALLS_PER_RUN+n

    def arm(self,pair,mode):
        """Instantiate a fresh :class:`MainArm` for a given pair and method mode."""
        checkpoint=runtime.read(self.journal.pair(pair)/f'{mode}.initial.json')
        if runtime.digest(checkpoint)!=self.plan['pairs'][pair]['initial_checkpoint_canonical_sha256']:
            raise PermissionError('Initial run state differs')
        return MainArm(mode,checkpoint,self.plan['initial_feedback'],
                       RecordedRunner(run.image(self.settings,mode),self.groups),run.SilentLog(),self.states,
                       self.settings['s2_bank_canonical_sha256'],prompt_builder=messages_for)

    def reconstruct(self,pair,n,mode):
        """Replay closed waves ``1..n-1`` from receipts to rebuild exact database/cache state."""
        arm=self.arm(pair,mode)
        for ordinal in range(1,n):
            folder=self.journal.wave(pair,ordinal)
            scope=self.scope(pair,ordinal)
            if self.journal.closed(folder) is None:
                raise PermissionError('Previous matched wave is open')
            row, req, gen=self.generated(folder,mode,scope)
            pool=folder/'pool.json'
            terminal=runtime.read_bound(folder/mode/'terminal.json',**scope,mode=mode)
            self.recover_outcome(arm,folder,scope,mode,row,req,gen,pool,terminal)
        return arm

    def pending(self,arm,req,n):
        """Reconstruct the expected prompt and feedback context for wave ``n``."""
        pending=arm.prepare(n)
        if (pending['database_prompt']!=req['database_prompt'] or pending['messages']!=req['payload']['messages']
                or pending['feedback']!=req['feedback']
                or runtime.digest(stable_database(pending['database_after_prompt']))!=
                    runtime.digest(stable_database(req['database_after_prompt']))):
            raise PermissionError('Database, RNG, prompt or private feedback differs')
        return pending

    def recover_outcome(self,arm,folder,scope,mode,row,req,gen,pool,terminal):
        """Verify or recover an interrupted terminal outcome from recorded worker receipts."""
        self.pending(arm,req,scope['ordinal'])
        manifest=runtime.read_bound(folder/'source_request.json',**scope,pool_sha256=runtime.file_hash(pool))
        slots=[s for s in manifest['dispatch_slots'] if s['configuration']==mode]
        authority=MainAuthority(folder/'workers',slots,{mode:arm.replay.reps.wire()},self.root,self.normal_limit)
        authority.select(mode,row['candidate_id'])
        worker=authority.prior_result()
        if terminal['worker']!=worker:
            raise PermissionError('Saved normal decision lacks its original worker receipt')
        candidate=runtime.load_candidate(pool,row)
        replay=RecordedRunner(run.image(self.settings,mode),self.groups,row['source_sha256'],worker)
        restored=arm.apply_measured(candidate,row['candidate_id'],replay,0.0,terminal['registration_clock_age'])
        if (logical(restored['outcome'])!=logical(terminal['outcome']) or restored['feedback']!=terminal['feedback']
                or restored['reset_triggered']!=terminal['reset_triggered']
                or runtime.digest(stable_database(restored['database']))!=runtime.digest(stable_database(terminal['database']))):
            raise PermissionError('Offline reconstruction differs')
        arm.checkpoint=terminal['database']

    def readiness_usage(self):
        """Count recorded Ollama readiness and recovery preloads across the journal."""
        usage=dict(planned=0,recovery=0)
        for path in self.root.rglob('readiness_started.json'):
            usage[runtime.read(path)['budget_class']]+=1
        return usage

    def reserve_readiness(self,directory,scope,mode):
        """Reserve and verify bounded Ollama readiness preload slots before generation."""
        generation=directory.parent
        if any(generation.rglob('transport_attempt_started.json')):
            raise PermissionError('Generation already consumed or uncertain')
        reservations=list(generation.glob('*/readiness_started.json'))
        used=self.readiness_usage()
        if reservations:
            recovery_scope=dict(pair=scope['pair'],ordinal=scope['ordinal'],phase='generate')
            if self.journal.active().get('recovery_scope')!=recovery_scope:
                raise PermissionError('Readiness recovery requires an explicit continuation')
            if len(reservations)!=1 or runtime.read_bound(
                    reservations[0],**scope,mode=mode)['budget_class']!='planned':
                raise PermissionError('Readiness recovery already reserved for this ordinal')
            run_reservations=self.journal.pair(scope['pair']).glob(f'wave_*/{mode}/generation/*/readiness_started.json')
            run_recoveries=sum(runtime.read(path)['budget_class']=='recovery' for path in run_reservations)
            if (run_recoveries>=self.readiness_limits['recovery_per_run']
                    or used['recovery']>=self.readiness_limits['recovery']):
                raise PermissionError('Service-only recovery reserve exhausted')
            category='recovery'
        else:
            if used['planned']>=self.readiness_limits['planned']:
                raise PermissionError('Planned readiness reservation ceiling reached')
            category='planned'
        runtime.durable(directory/'readiness_started.json',dict(**scope,mode=mode,attempt_id=self.journal.attempt,
                        timestamp=now(),budget_class=category))

    def generation(self,pair,n,approval_path):
        """Run rotating serial LLM generation for one wave across all three methods."""
        folder=self.current(pair,n)
        scope=self.scope(pair,n)
        if (folder/'source_request.json').exists():
            raise PermissionError('This wave already awaits source approval')
        self.block(pair,approval_path)
        folder.mkdir(exist_ok=True)
        self.journal.stage(folder,'generate',pair=pair,ordinal=n)
        start=perf_counter()
        schedule=wave(pair,n)
        rows=[]
        reps={}
        reconstruction={}
        prior={mode:self.generated(folder,mode,scope) for mode in schedule['order']}
        missing=False
        for record in prior.values():
            if record is None:
                missing=True
            elif missing:
                raise PermissionError('Recovered generation is not a serial prefix')
        for mode in schedule['order']:
            method_started_at=now()
            begin=perf_counter()
            arm=self.reconstruct(pair,n,mode)
            reconstructed=perf_counter()
            reconstruction[mode]=reconstructed-begin
            reps[mode]=arm.replay.reps.wire()
            old=prior[mode]
            if old is not None:
                rows.append(old[0])
                continue
            prompt_started_at=now()
            prompt_start=perf_counter()
            pending=arm.prepare(n)
            after_prompt=perf_counter()
            directory=folder/mode/'generation'/self.journal.attempt
            directory.mkdir(parents=True,exist_ok=False)
            cfg=replace(runtime.fixed_config(),seed=schedule['seed'])
            frozen=self.plan['model']
            if any(getattr(cfg,k)!=v for k,v in frozen.items() if k not in ('n','stream','prompt_id_actual')):
                raise PermissionError('Model settings differ')
            assert_budget(self.normal_usage(),dict(generation=1,containers=0,full=0,fingerprint=0),self.normal_limit)
            if usage(self.journal.pair(pair))['generation']>=3*CALLS_PER_RUN:
                raise PermissionError('Paired block generation ceiling reached')
            self.reserve_readiness(directory,scope,mode)
            ready_start=perf_counter()
            metadata=runtime.OllamaAdapter(cfg,runtime.EventLog(directory/'events.jsonl')).model_metadata()
            ready=runtime.preload(directory/'service_preload',expected_context=self.plan['context_length'])
            if ready['status']!='PASS':
                raise PermissionError('Model/GPU/context readiness failed')
            ready_seconds=perf_counter()-ready_start
            payload=dict(model=cfg.model,messages=pending['messages'],n=frozen['n'],stream=frozen['stream'],
                         temperature=cfg.temperature,top_p=cfg.top_p,max_tokens=cfg.max_tokens,
                         seed=cfg.seed,reasoning_effort=cfg.reasoning_effort)
            runtime.durable(directory/'request.json',dict(**scope,mode=mode,attempt_id=self.journal.attempt,
                            payload=payload,generation_settings=asdict(cfg),database_prompt=pending['database_prompt'],
                            database_before_prompt=pending['database_before_prompt'],
                            database_after_prompt=pending['database_after_prompt'],feedback=pending['feedback'],
                            method_started_at=method_started_at,prompt_started_at=prompt_started_at,
                            model_metadata=metadata,readiness_sha256=runtime.file_hash(directory/'service_preload/readiness.json')))
            if any(p.is_file() for p in (folder/mode/'generation').rglob('transport_attempt_started.json')):
                raise PermissionError('Request already consumed or uncertain')
            row=generate(directory,dict(**scope,mode=mode,attempt_id=self.journal.attempt),pending,cfg,
                         self.candidate_id(mode,n),payload)
            if row['status']=='request_failed':
                raise RuntimeError('Consumed request failed; no retry or replacement')
            finish=perf_counter()
            runtime.durable(directory/'generated.json',dict(**scope,mode=mode,files=tree(directory),
                            reconstruction_seconds=reconstruction[mode],prompt_seconds=after_prompt-prompt_start,
                            readiness_seconds=ready_seconds,
                            active_seconds=finish-begin,post_prompt_seconds=finish-after_prompt))
            rows.append(row)
        pool=folder/'pool.json'
        value=dict(**scope,candidates=rows)
        if pool.exists():
            if runtime.read(pool)!=value:
                raise PermissionError('Existing candidate pool differs')
        else:
            runtime.durable(pool,value)
        request=self.source_request(scope,pool,rows,reps)
        runtime.durable(folder/f'generation_timing.{self.journal.attempt}.json',
                        dict(**scope,host_wall_seconds=perf_counter()-start,offered_at=now(),
                             recovered_prefix=any(r is not None for r in prior.values()),
                             reconstruction_seconds=reconstruction))
        runtime.durable(folder/'source_request.json',request)
        return folder/'source_request.json'

    def source_request(self,scope,pool,rows,reps):
        """Build the unapproved container dispatch manifest for statically valid wave candidates."""
        if [r['mode'] for r in rows]!=wave(scope['pair'],scope['ordinal'])['order']:
            raise PermissionError('Wave candidate order differs')
        slots=[slot(self.settings,r,scope,'normal',pool) for r in rows
               if r['status']=='static_valid_pending_execution_approval']
        return dict(**scope,schema='main-wave-source-request-v1',approved=False,
                    pool_sha256=runtime.file_hash(pool),dispatch_slots=slots,approved_representatives=reps,
                    previous_closure_sha256=self.journal.previous_closure(scope['pair'],scope['ordinal'],CALLS_PER_RUN),
                    block_grant_sha256=runtime.file_hash(self.journal.pair(scope['pair'])/'generation_grant.json'))

    def normal_usage(self):
        """Aggregate generation, container, full, and fingerprint counts across pairs."""
        value=dict(generation=0,containers=0,full=0,fingerprint=0)
        for pair in range(len(self.plan['pairs'])):
            for key, count in usage(self.journal.pair(pair)).items():
                value[key]+=count
        return value

    def evaluate(self,pair,n,approval_path,expected):
        """Verify wave execution approval and evaluate all methods in rotated serial order."""
        folder=self.current(pair,n)
        scope=self.scope(pair,n)
        request_path=folder/'source_request.json'
        if runtime.file_hash(request_path)!=expected:
            raise PermissionError('Wave manifest hash differs')
        authorized=grant(approval_path,expected,'main_source_execution',self.binding,
                         attempt_id=self.journal.attempt,pair=pair,ordinal=n)
        start=perf_counter()
        entered_at=now()
        pool=folder/'pool.json'
        generated={mode:self.generated(folder,mode,scope) for mode in wave(pair,n)['order']}
        rows=[record[0] for record in generated.values()]
        if runtime.read_bound(pool,**scope)['candidates']!=rows:
            raise PermissionError('Wave candidate receipts differ')
        arms,reconstruction={},{}
        for mode in MODES:
            reconstruction_start=perf_counter()
            arms[mode]=self.reconstruct(pair,n,mode)
            reconstruction[mode]=perf_counter()-reconstruction_start
        request=self.source_request(scope,pool,rows,{m:a.replay.reps.wire() for m,a in arms.items()})
        if runtime.read(request_path)!=request:
            raise PermissionError('Wave task/image/representative seal differs')
        previous_generation=list(folder.glob('generation_timing.*.json'))
        if not previous_generation:
            raise PermissionError('Missing generation stage timing')
        offered=max(runtime.read(path)['offered_at'] for path in previous_generation)
        self.journal.stage(folder,'evaluate',pair=pair,ordinal=n)
        runtime.durable(folder/f'evaluation_reconstruction.{self.journal.attempt}.json',
                        dict(**scope,seconds_by_mode=reconstruction))
        approval_record=folder/f'execution_approval.{self.journal.attempt}.json'
        runtime.durable(approval_record,authorized)
        authority=MainAuthority(folder/'workers',request['dispatch_slots'],request['approved_representatives'],
                                self.root,self.normal_limit,approval_record)
        if authority.root.exists():
            actual={p.name for p in authority.root.iterdir()}
            if not actual <= {s['slot_id'] for s in authority.slots}:
                raise PermissionError('Unknown prior worker reservation')
            for slot_spec in authority.slots:
                authority.select(slot_spec['configuration'],slot_spec['source_id'])
                previous=authority.prior_result()
                if previous is not None:
                    checked_terminal(previous,previous['bound_task'],
                                     self.states if slot_spec['configuration']=='s2_n16' else [],self.groups)
        with runtime.evaluation_guard() as observer:
            run.verify_images(request)
            for mode,(row,req,gen) in generated.items():
                self.evaluate_mode(folder,scope,mode,row,req,gen,pool,arms[mode],authority,reconstruction[mode])
        auth_time=authorized['receipt']['recorded_at_utc']
        timings={m:runtime.read_bound(folder/m/'timing.json',**scope,mode=m) for m in MODES}
        active=sum(t['evaluation_active_seconds'] for t in timings.values())
        reconstructed_timing=(any(t['timing_incomplete'] for t in timings.values())
                              or any(len(list(folder.glob(f'{phase}.*.json')))>1 for phase in ('generate','evaluate')))
        close_path=folder/'closed.json'
        close_start=perf_counter()
        runtime.durable(close_path,dict(**scope,status='closed',attempt_id=self.journal.attempt,
                        timestamp=now(),previous_closure_sha256=request['previous_closure_sha256'],
                        files=tree(folder),observer=observer,timing=timings,
                        authorization_pause_seconds=elapsed(offered,auth_time),
                        post_authorization_wait_seconds=elapsed(auth_time,entered_at),
                        evaluation_host_wall_seconds=perf_counter()-start,
                        recovered_timing=reconstructed_timing,
                        method_evaluation_active_seconds=active,normal_usage=self.normal_usage()))
        runtime.durable(folder.parent/f'closure_timing_{n:02d}.json',
                        dict(**scope,closure_sha256=runtime.file_hash(close_path),
                             closure_write_seconds=perf_counter()-close_start,
                             evaluation_through_closure_seconds=perf_counter()-start))
        return close_path

    def evaluate_mode(self,folder,scope,mode,row,req,gen,pool,arm,authority,reconstruction_seconds):
        """Execute or finalize one method's candidate evaluation and seal its terminal receipt."""
        terminal_path=folder/mode/'terminal.json'
        timing_path=folder/mode/'timing.json'
        if terminal_path.exists():
            terminal=runtime.read_bound(terminal_path,**scope,mode=mode)
            self.recover_outcome(arm,folder,scope,mode,row,req,gen,pool,terminal)
            if not timing_path.exists():
                runtime.durable(timing_path,dict(**terminal['timing'],timing_incomplete=True))
            return
        begin=perf_counter()
        pending=self.pending(arm,req,scope['ordinal'])
        authority.select(mode,row['candidate_id'])
        saved=authority.prior_result()
        if saved is None and authority.active is not None:
            runner=Runner(run.image(self.settings,mode),authority,mode,self.groups,self.states if mode=='s2_n16' else [])
        else:
            runner=RecordedRunner(run.image(self.settings,mode),self.groups,row['source_sha256'],saved)
        candidate=runtime.load_candidate(pool,row)
        active_age=pending['database_after_prompt']['reset_age_seconds']+gen['post_prompt_seconds']
        recovered_worker_seconds=saved['total_seconds'] if saved is not None else 0.0
        terminal=arm.apply_measured(candidate,row['candidate_id'],runner,active_age+recovered_worker_seconds)
        outcome=terminal['outcome']
        worker=terminal['worker'] or {}
        result=worker.get('result',{})
        stages={m.get('stage'):m for m in worker.get('worker_messages',[]) if m.get('kind')=='task_stage'}
        fingerprint_stage=stages.get('fingerprint_finished',{})
        full_stage=stages.get('full_evaluation_finished',{})
        score=max(terminal['database']['best_scores'])
        island=terminal['database']['best_scores'].index(score)
        timing=dict(**scope,mode=mode,generation_active_seconds=gen['active_seconds'],
                    generation_reconstruction_seconds=gen['reconstruction_seconds'],
                    evaluation_reconstruction_seconds=reconstruction_seconds,
                    prompt_seconds=gen['prompt_seconds'],readiness_seconds=gen['readiness_seconds'],
                    generation_http_seconds=row.get('http_seconds'),response_parse_seconds=row.get('response_parse_seconds'),
                    generation_static_seconds=row.get('static_seconds'),evaluation_static_seconds=outcome['parse_seconds'],
                    exact_and_c1_filter_seconds=outcome['filter_seconds'],
                    registration_seconds=terminal['registration_seconds'],
                    fingerprint_phase_seconds=result.get('fingerprint_phase_seconds',fingerprint_stage.get('fingerprint_phase_seconds')),
                    fingerprint_compute_seconds=result.get('fingerprint_seconds'),
                    full_phase_seconds=result.get('full_phase_seconds',full_stage.get('full_phase_seconds')),
                    pure_evaluation_seconds=result.get('pure_evaluate_seconds'),
                    worker_lifecycle_seconds=worker.get('total_seconds'),worker_create_seconds=worker.get('create_seconds'),
                    worker_policy_seconds=worker.get('policy_inspection_seconds'),
                    worker_ready_seconds=worker.get('worker_ready_seconds'),
                    worker_cleanup_seconds=worker.get('cleanup_seconds'),timing_incomplete=saved is not None)
        evaluation_work_seconds=perf_counter()-begin+recovered_worker_seconds
        timing['evaluation_active_seconds']=evaluation_work_seconds+reconstruction_seconds
        terminal['database']['reset_age_seconds']=(
            terminal['seconds_since_reset'] if terminal['reset_triggered'] else
            active_age+evaluation_work_seconds)
        terminal.update(scope,mode=mode,timing=timing,metrics=dict(
            full_avoided=outcome['status'] in SKIPS,registered=outcome['registered'],
            full_started=worker.get('full_evaluation_started',False),fallback=result.get('fallback_used','fallback_started' in stages),
            fingerprint_invocations=result.get('fingerprint_invocations',fingerprint_stage.get('fingerprint_invocations',0)),
            incumbent_fitness=score,incumbent_island=island,
            incumbent_mean_bins={k:-v for k,v in terminal['database']['best_scores_per_test'][island].items()}))
        runtime.durable(terminal_path,terminal)
        final_eval=perf_counter()-begin+recovered_worker_seconds+reconstruction_seconds
        runtime.durable(timing_path,dict(timing,evaluation_active_seconds=final_eval,
                        terminal_receipt_write_seconds=final_eval-timing['evaluation_active_seconds']))


def run_cli():
    """CLI entry point supporting checkpoint sealing, wave generation, evaluation, and audit."""
    from .executable import verify_executable
    from .independent import prepare_audit, execute_audit
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=('verify','status','generate','evaluate','continue','prepare-audit','audit','report'))
    parser.add_argument('--expected-sha256',required=True)
    parser.add_argument('--attempt-id')
    parser.add_argument('--pair',type=int,choices=range(3))
    parser.add_argument('--ordinal',type=int,choices=range(1,CALLS_PER_RUN+1))
    parser.add_argument('--approval',type=Path)
    parser.add_argument('--scope-sha256')
    parser.add_argument('--phase',choices=('generate','evaluate'))
    args=parser.parse_args()
    plan,manifest=verify_executable(args.expected_sha256)
    if args.action=='verify':
        print('PASS: executable controller sealed; inactive request grants no authority')
        return
    binding=dict(main_manifest_sha256=args.expected_sha256,protocol_sha256=manifest['protocol_sha256'])
    root=Path(__file__).resolve().parent/'local_runs'/args.expected_sha256
    journal=Journal(root,binding,args.attempt_id)
    if args.action=='status':
        gap=journal.next_wave(3,CALLS_PER_RUN)
        print('Current state SHA-256',journal.snapshot(),'next wave',gap)
        if gap is not None:
            folder=journal.wave(*gap)
            for mode in MODES:
                path=folder/mode
                reservations=list(path.rglob('transport_attempt_started.json'))
                if (path/'terminal.json').is_file():
                    state='normal decision durable; wave open'
                elif not reservations:
                    state='generation not issued'
                elif len(reservations)==1 and (reservations[0].parent/'generated.json').is_file():
                    state='generation consumed; normal decision pending'
                elif len(reservations)==1 and (reservations[0].parent/'candidate.json').is_file():
                    state='generation consumed; terminal generation seal incomplete'
                else:
                    state='generation reservation uncertain'
                print(mode,state)
        return
    if args.action not in ('prepare-audit','report') and args.approval is None:
        raise PermissionError('Explicit phase-specific approval required')
    if args.action in ('generate','evaluate','continue') and (args.pair is None or args.ordinal is None):
        raise PermissionError('Explicit pair and ordinal required')
    with exclusive(root.parent/(args.expected_sha256+'.lock')):
        if args.action=='continue':
            folder=journal.wave(args.pair,args.ordinal)
            if (journal.next_wave(3,CALLS_PER_RUN)!=(args.pair,args.ordinal)
                    or not args.phase or not list(folder.glob(f'{args.phase}.*.json'))
                    or (args.phase=='generate' and (folder/'source_request.json').exists())):
                raise PermissionError('No matching interrupted phase')
            journal.continue_from(args.approval,args.scope_sha256,args.pair,args.ordinal,args.phase)
            return
        if not root.exists():
            if args.action!='generate' or (args.pair,args.ordinal)!=(0,1):
                raise PermissionError('No approved main attempt exists')
            initial=grant(args.approval,args.expected_sha256,'main_block_generation',binding,
                          attempt_id=args.attempt_id,pair=0,maximum_requests=180)
            journal.claim(initial)
        journal.active()
        campaign=Campaign(journal,plan)
        if args.action in ('generate','evaluate'):
            folder=journal.wave(args.pair,args.ordinal)
            claim=folder/f'{args.action}.{journal.attempt}.json'
            was_claimed=claim.exists()
            try:
                if args.action=='generate':
                    target=campaign.generation(args.pair,args.ordinal,args.approval)
                else:
                    target=campaign.evaluate(args.pair,args.ordinal,args.approval,args.scope_sha256)
            except BaseException as exc:
                if not was_claimed and claim.is_file() and not (folder/'closed.json').exists():
                    runtime.durable(folder/f'failure.{args.action}.{journal.attempt}.json',
                                    dict(**campaign.scope(args.pair,args.ordinal),phase=args.action,
                                         attempt_id=journal.attempt,timestamp=now(),error=str(exc)))
                raise
        elif args.action=='prepare-audit':
            target=prepare_audit(campaign)
        elif args.action=='report':
            from .metrics import report
            import json
            print(json.dumps(report(campaign),indent=2,allow_nan=False))
            return
        else:
            target=execute_audit(campaign,args.approval,args.scope_sha256)
        print(target,runtime.file_hash(target))


if __name__=='__main__':
    run_cli()

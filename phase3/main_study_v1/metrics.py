"""Receipt-only summaries. No candidate execution or inference."""
from collections import Counter, defaultdict
from hashlib import sha256

from phase3.live_pilot_v1 import runtime, run
from .journal import elapsed, usage
from .protocol import CALLS_PER_RUN


def population(database):
    """Count unique program bodies per island in a serialized database snapshot."""
    return {str(i):len({sha256(code.strip().encode()).hexdigest() for cluster in island['clusters']
                       for code in cluster['programs']}) for i,island in enumerate(database['islands'])}


def incumbent(database):
    """Extract best fitness, winning island ID, and per-family mean bins from a database."""
    best=max(database['best_scores'])
    island=database['best_scores'].index(best)
    return dict(fitness=best,island=island,mean_bins={k:-v for k,v in database['best_scores_per_test'][island].items()})


def report(campaign):
    """Aggregate closed-wave trajectories, resource counts, timing contrasts, and recoveries."""
    j=campaign.journal
    gap=j.next_wave(3,CALLS_PER_RUN)
    runs=[]
    shared=defaultdict(float)
    campaign_start=campaign_end=None
    for pair in range(3):
        for n in range(1,CALLS_PER_RUN+1):
            folder=j.wave(pair,n)
            closed=j.closed(folder)
            if closed is None:
                break
            gen=[runtime.read(path) for path in folder.glob('generation_timing.*.json')]
            gen_wall=sum(row['host_wall_seconds'] for row in gen)
            seal_timing=folder.parent/f'closure_timing_{n:02d}.json'
            evaluation_wall=closed['evaluation_host_wall_seconds']
            if seal_timing.is_file():
                sealed=runtime.read_bound(seal_timing,**campaign.scope(pair,n),closure_sha256=runtime.file_hash(folder/'closed.json'))
                evaluation_wall=sealed['evaluation_through_closure_seconds']
                shared['closure_write_seconds']+=sealed['closure_write_seconds']
            else:
                shared['waves_missing_closure_timing']+=1
            shared['recorded_generation_host_wall_seconds']+=gen_wall
            shared['recorded_evaluation_host_wall_seconds']+=evaluation_wall
            if seal_timing.is_file() and not closed['recovered_timing'] and len(gen)==1:
                owned=sum(t['generation_active_seconds']+t['evaluation_active_seconds'] for t in closed['timing'].values())
                host=gen_wall+evaluation_wall
                residual=host-owned
                if residual < -1e-9:
                    raise ValueError('Method-active time exceeds measured wave wall time')
                shared['complete_wave_method_active_seconds']+=owned
                shared['complete_wave_shared_overhead_seconds']+=max(0.0,residual)
                shared['complete_wave_host_seconds']+=host
                shared['waves_with_complete_overhead']+=1
            shared['human_authorization_pause_seconds']+=closed['authorization_pause_seconds']
            shared['post_authorization_wait_seconds']+=closed['post_authorization_wait_seconds']
    for pair in range(3):
        for mode in run.MODES:
            initial=j.pair(pair)/f'{mode}.initial.json'
            if not initial.is_file():
                continue
            database=runtime.read(initial)
            trajectory=[dict(ordinal=0,**incumbent(database))]
            statuses,registrations=Counter(),Counter()
            unique=defaultdict(set)
            time=defaultdict(float)
            timing_incomplete=False
            start=end=None
            full_started=fp=fallback=containers=0
            for n in range(1,CALLS_PER_RUN+1):
                folder=j.wave(pair,n)
                closed=j.closed(folder)
                if closed is None:
                    break
                terminal=runtime.read_bound(folder/mode/'terminal.json',**campaign.scope(pair,n),mode=mode)
                timing=closed['timing'][mode]
                outcome=terminal['outcome']
                database=terminal['database']
                trajectory.append(dict(ordinal=n,**incumbent(database)))
                statuses[outcome['status']]+=1
                if outcome['registered']:
                    island=str(outcome['island_id'])
                    registrations[island]+=1
                    unique[island].add(outcome['exact_source_key_sha256'])
                metrics=terminal['metrics']
                full_started+=int(metrics['full_started'])
                fp+=metrics['fingerprint_invocations']
                fallback+=int(metrics['fallback'])
                containers+=int(terminal['worker'] is not None)
                for name,value in timing.items():
                    if name.endswith('_seconds') and value is not None:
                        time[name]+=value
                timing_incomplete|=timing['timing_incomplete'] or closed['recovered_timing']
                time['human_authorization_pause_seconds']+=closed['authorization_pause_seconds']
                time['post_authorization_wait_seconds']+=closed['post_authorization_wait_seconds']
                _,request,_=campaign.generated(folder,mode,campaign.scope(pair,n))
                start=start or request['method_started_at']
                end=closed['timestamp']
                campaign_start=min(campaign_start,start) if campaign_start else start
                campaign_end=max(campaign_end,end) if campaign_end else end
            active=time['generation_active_seconds']+time['evaluation_active_seconds']
            runs.append(dict(pair=pair,mode=mode,closed_ordinals=len(trajectory)-1,trajectory=trajectory,
                             status_counts=dict(statuses),full_started=full_started,full_completed=statuses['evaluated'],
                             full_avoided=sum(statuses[k] for k in ('skipped_exact','skipped_behavioral','exact_repeat_of_behavioral_skip')),
                             containers=containers,fingerprints=fp,f1_fallbacks=fallback,f1_rate=fallback/fp if fp else None,
                             registrations_per_island=dict(registrations),unique_registrations_per_island={k:len(v) for k,v in unique.items()},
                             unique_registrations_in_run=len(set().union(*unique.values())),final_population_diversity=population(database),
                             active_search_seconds=None if timing_incomplete else active,
                             recorded_method_active_seconds=active,
                             calendar_seconds=elapsed(start,end) if start else None,
                             components=dict(time),timing_incomplete=timing_incomplete))
    contrasts={}
    for other in ('standard','exact'):
        rows=[]
        for pair in range(3):
            paired={r['mode']:r for r in runs if r['pair']==pair}
            if set(paired)!=set(run.MODES):
                continue
            s,b=paired['s2_n16'],paired[other]
            n=min(r['closed_ordinals'] for r in paired.values())
            row=dict(pair=pair,matched_prefix=n,fitness_delta={
                k:s['trajectory'][k]['fitness']-b['trajectory'][k]['fitness']
                for k in range(0,n+1,10)})
            if n==CALLS_PER_RUN and not (s['timing_incomplete'] or b['timing_incomplete']):
                row['active_seconds_delta']=s['active_search_seconds']-b['active_search_seconds']
            rows.append(row)
        values=[r['active_seconds_delta'] for r in rows if 'active_seconds_delta' in r]
        contrasts['s2_n16_minus_'+other]=dict(pairs=rows,mean_active_seconds_delta=sum(values)/len(values) if values else None,
                                             range_active_seconds_delta=[min(values),max(values)] if values else None)
    recovery=[]
    for path in j.lineage()[1:]:
        row=runtime.read(path)
        recovery.append(dict(attempt_id=row['attempt_id'],scope=row['recovery_scope'],
                             continuation_approved_at=row['timestamp'],
                             interrupted_state_sha256=row['interrupted_state_sha256'],
                             interruption_to_continuation_seconds=row['interruption_to_continuation_seconds'],
                             observed_service_downtime_seconds=row['observed_service_downtime_seconds']))
    return dict(normal_complete=gap is None,next_wave=gap,runs=runs,contrasts=contrasts,
                normal_usage=campaign.normal_usage(),independent_audit_usage=usage(campaign.audit_root),
                service_readiness_reservations=campaign.readiness_usage(),
                service_readiness_limits=campaign.readiness_limits,
                shared_normal_timing=dict(shared),
                normal_campaign_calendar_seconds=elapsed(campaign_start,campaign_end) if campaign_start else None,
                recovery=recovery,timing_note='Active seconds cover only closed ordinals with complete timing. '
                'Recorded partial timing is diagnostic. Approval waits are shared wave intervals.')

"""Compare Stage 3 search configurations on the fixed-role Stage 2 practice fixture."""

import argparse
from collections import Counter
import json
from pathlib import Path
from statistics import median, pvariance
from time import perf_counter

from benchmarks.alns import replay, score, summarize, verify_rollout
from benchmarks.traffic_diagnostics import diagnostics
from hexudon.native_bridge import request_native


FIXTURE = Path(__file__).with_name('fixtures') / 'stage2-practice.json'
TARGET_DAYS = [2, 5, 7, 8]
SIMPLE = {'enabled': True, 'alns': False, 'long_forecast': False}
PRESETS = {
    'A': {},
    'B': {},
    'C': {**SIMPLE, 'model': 'none', 'front': 2},
    'D': {**SIMPLE, 'model': 'none', 'front': 5},
    'E': {**SIMPLE, 'model': 'corridor', 'recovery': False},
    'F': {**SIMPLE, 'model': 'corridor', 'recovery': False, 'alns': True},
    'G': {**SIMPLE, 'model': 'corridor', 'recovery': False, 'long_forecast': True},
    'H': {**SIMPLE, 'model': 'none', 'reroute': False},
    'I': {'enabled': True},
    'guarded': {**SIMPLE, 'model': 'none', 'reroute': False, 'require_daily_gain': True},
    'prepare': {**SIMPLE, 'model': 'none', 'reroute': False, 'preposition': True},
    'prepare-traffic': {**SIMPLE, 'model': 'corridor', 'reroute': False, 'preposition': True},
    'tour': {**SIMPLE, 'model': 'none', 'reroute': False, 'rebuild': True},
    'tour-traffic': {**SIMPLE, 'model': 'corridor', 'reroute': False, 'rebuild': True},
    'handoff': {**SIMPLE, 'model': 'none', 'reroute': False, 'joint_rebuild': True},
    'handoff-traffic': {**SIMPLE, 'model': 'corridor', 'reroute': False, 'joint_rebuild': True},
    'strong': {**SIMPLE, 'model': 'none', 'reroute': False, 'preposition': True,
               'refine_successor': True},
    'strong-traffic': {**SIMPLE, 'model': 'corridor', 'reroute': False,
                       'preposition': True, 'refine_successor': True},
    'successor': {**SIMPLE, 'model': 'none', 'reroute': False, 'refine_successor': True},
    'focused': {**SIMPLE, 'model': 'none', 'reroute': False, 'focused_restarts': True},
    'focused-traffic': {**SIMPLE, 'model': 'corridor', 'reroute': False,
                        'focused_restarts': True},
    'linear': {**SIMPLE, 'model': 'linear'},
    'threshold': {**SIMPLE, 'model': 'threshold'},
    'corridor': {**SIMPLE, 'model': 'corridor'},
}


def run_rollout(base, initial, binary):
    result = request_native({**base, 'operation': 'rollout', 'game': initial}, binary=binary)
    return result['daily_reports']


def traffic_metrics(days):
    metrics = Counter()
    for day in days:
        if 'traffic_search' not in day:
            continue
        report = day['traffic_search']
        if report['forecast_selected'] < report['forecast_baseline']:
            raise ValueError('Traffic search regressed a completed forecast')
        for key, value in report.items():
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                metrics[key] += value
        metrics['changed_days'] += int(report['changed_plan'])
    return metrics


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fixture', type=Path, default=FIXTURE)
    parser.add_argument('--binary')
    parser.add_argument('--seconds', type=float, default=5)
    parser.add_argument('--trials', type=int, default=6)
    parser.add_argument('--iterations', type=int, default=400)
    parser.add_argument('--workers', type=int, default=4)
    parser.add_argument('--depth', type=int, default=2)
    parser.add_argument('--seeds', type=int, nargs='+', default=[42])
    parser.add_argument('--presets', choices=PRESETS, nargs='+', default=['A', 'I'])
    parser.add_argument('--traffic-overrides', type=json.loads, default={})
    parser.add_argument('--focus', action='store_true')
    parser.add_argument('--diagnostics', action='store_true')
    parser.add_argument('--require-baseline', action='store_true')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()

    fixture = json.loads(args.fixture.read_text(encoding='utf-8'))
    initial = fixture['game']
    states, verified = replay(initial, fixture['official_actions'], args.binary)
    if (score(verified) != fixture['score'] or
            [d['score']['day_types'] for d in verified] != fixture['daily_types'] or
            verified[-1]['end_agents'] != fixture['final_agents']):
        raise ValueError('Frozen Stage 2 baseline differs from the simulator')
    output = {}
    accounting_control = {}
    target_days = sorted({d['day'] for d in verified if len(d['day_types']) <
                          len({s['chain'] for s in initial['spots']})})
    for preset in args.presets:
        rows = []
        for seed in args.seeds:
            traffic = PRESETS[preset]
            if traffic:
                traffic = {**traffic, **args.traffic_overrides}
            base = {'seed': seed, 'seconds': args.seconds, 'trials': args.trials,
                    'lookahead': args.depth, 'terminal_heuristic': 'coverage',
                    'alns': {'iterations': args.iterations, 'workers': args.workers},
                    'traffic': traffic}
            start = perf_counter()
            if args.focus:
                if traffic:
                    days = []
                    for day in target_days:
                        refined = request_native({**base, 'operation': 'traffic_refine',
                                                  'seed_offset': day - 1, 'game': states[day - 1],
                                                  'official_actions': fixture['official_actions'][day - 1]},
                                                 binary=args.binary)
                        days.append({**refined['report'], 'official_actions': refined['official_actions']})
                else:
                    days = [verified[day - 1] for day in target_days]
                finish = perf_counter()
            else:
                if preset == 'B' and seed in accounting_control:
                    days, control_seconds = accounting_control[seed]
                    finish = start + control_seconds
                else:
                    days = run_rollout(base, initial, args.binary)
                    finish = perf_counter()
                    if preset == 'A':
                        accounting_control[seed] = (days, finish - start)
                verify_rollout(initial, days, args.binary)
            accounting_seconds = None
            if preset == 'B':
                # Accounting mode validates independently without affecting
                # search. Timed search remains comparable to Stage 2.
                accounting_start = perf_counter()
                matrices = (fixture['official_actions'] if args.focus else
                            [report['official_actions'] for report in days])
                replay_states, replay_reports = replay(initial, matrices, args.binary)
                for game, report in zip(replay_states, replay_reports):
                    extended = request_native({'operation': 'simulate_official', 'game': game,
                                               'official_actions': report['official_actions'],
                                               'traffic_details': True}, binary=args.binary)
                    occupied = Counter()
                    for route in extended['road_stay_by_agent'].values():
                        occupied.update(route)
                    if occupied != report['road_stay']:
                        raise ValueError('Per-agent road occupancy is inconsistent')
                diagnostics(replay_states, replay_reports)
                accounting_seconds = perf_counter() - accounting_start

            elapsed = finish - start
            summary = summarize(days, elapsed)
            summary['daily_runtime']['variance'] = pvariance(summary['seconds_per_day'])
            summary['traffic'] = traffic_metrics(days)
            summary['seed'] = seed
            summary['options'] = traffic
            summary['days'] = days
            if accounting_seconds is not None:
                summary['accounting_validation_seconds'] = accounting_seconds
            if args.focus:
                for day, report in zip(target_days, days):
                    valid = request_native({'operation': 'simulate_official', 'game': states[day - 1],
                                            'official_actions': report['official_actions']}, binary=args.binary)
                    for field in ('score', 'end_agents', 'road_stay'):
                        if report[field] != valid[field]:
                            raise ValueError(f'Fixed-state recovery differs on day {day} in {field}')
            else:
                summary['meets_baseline'] = summary['score'] >= fixture['score']
                if args.diagnostics:
                    simulated = [day['official_actions'] for day in days]
                    observed, rows_for_diagnostics = replay(initial, simulated, args.binary)
                    summary['diagnostics'] = diagnostics(observed, rows_for_diagnostics)
            print(preset, seed, summary['score'], summary['daily_types'],
                  f'{elapsed:.3f}s', dict(summary['traffic']), flush=True)
            rows.append(summary)
        ordered = sorted((row['score'] for row in rows))
        output[preset] = {'best': ordered[-1], 'median': ordered[len(ordered) // 2],
                          'worst': ordered[0], 'runs': rows}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({
        'checkpoint': fixture['checkpoint'], 'baseline': fixture['score'],
        'seconds_per_day': args.seconds, 'iterations': args.iterations,
        'workers': args.workers, 'lookahead': args.depth, 'trials': args.trials,
        'focus_days': target_days if args.focus else None, 'presets': output,
    }, indent=2) + '\n', encoding='utf-8')
    if args.require_baseline and not args.focus:
        if any(not run['meets_baseline'] for p in output.values() for run in p['runs']):
            parser.exit(1, 'A rollout fell below the frozen Stage 2 baseline.\n')


if __name__ == '__main__':
    main()

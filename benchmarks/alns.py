"""Benchmark joint ALNS against the frozen 32 / 299 / 330 practice replay."""

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
import json
from pathlib import Path
from statistics import median
from time import perf_counter

from hexudon.native_bridge import request_native, simulate_official

BASELINE = Path(__file__).with_name('fixtures') / 'stage1-practice.json'
FOCUS = (2, 7, 8)
PRESETS = {
    'core': {'operators': 'core'},
    'routing': {'operators': 'routing'},
    'without-local': {'operators': 'without_local'},
    'full': {},
    'low': {'iterations': 80},
    'high': {'iterations': 1200},
    'small': {'destruction': 12},
    'large': {'destruction': 40},
    'threshold': {'acceptance': 'threshold'},
    'improving': {'acceptance': 'improving'},
    'two': {'workers': 2},
    'four': {'workers': 4},
    'two-without-local': {'workers': 2, 'operators': 'without_local'},
    'four-without-local': {'workers': 4, 'operators': 'without_local'},
}


def score(days):
    return [len(days[-1]['match_types_after_day']),
            sum(day['score']['day_types'] for day in days),
            sum(day['score']['servings'] for day in days)]


def start_next_day(game, report):
    game['agents'] = report['end_agents']
    game['seen_global'] = report['match_types_after_day']
    game['collected_day_types'] = []
    game['day'] += 1
    game['steps'] = game['day_steps'][game['day'] - 1]
    latest = [report['road_stay'], *game.get('road_history', [])[:1]]
    game['road_history'] = latest
    limits = game['traffic_thresholds']
    conditions = {}
    for cell, terrain in enumerate(game['terrain']):
        if terrain != 'road':
            continue
        key = str(cell)
        volume = sum(day.get(key, 0) for day in latest)
        conditions[key] = ('jam' if volume >= limits['jam'] else
                           'congested' if volume >= limits['busy'] else 'smooth')
    game['road_conditions'] = conditions


def replay(initial, matrices, binary):
    if len(matrices) != len(initial['day_steps']):
        raise ValueError('The replay must include every scheduled day')
    game = deepcopy(initial)
    states, days = [], []
    for actions in matrices:
        states.append(deepcopy(game))
        report = simulate_official(game, actions, binary=binary)
        days.append(report)
        if game['day'] < game['days']:
            start_next_day(game, report)
    return states, days


def summarize(days, elapsed):
    runtimes = [day['optimizer_seconds'] for day in days]
    metrics = [day['alns'] for day in days if 'alns' in day]
    counts = Counter()
    operators = defaultdict(lambda: defaultdict(Counter))
    for stats in metrics:
        for k in ('iterations', 'accepted', 'rejected', 'infeasible', 'forecasts',
                  'forecast_rejected', 'simulator_rejected'):
            counts[k] += stats[k]
        for kind, rows in stats['operators'].items():
            for op, entry in rows.items():
                operators[kind][op].update(entry)
        if stats['selected_forecast'] < stats['baseline_forecast']:
            raise ValueError('ALNS regressed the validated forecast')
        if stats['simulator_rejected']:
            raise ValueError('ALNS incremental coverage disagrees with the simulator')
    alns_time = sum(alns['seconds'] for alns in metrics)
    return {
        'score': score(days),
        'daily_types': [day['score']['day_types'] for day in days],
        'daily_servings': [day['score']['servings'] for day in days],
        'wall_seconds': elapsed,
        'seconds_per_day': runtimes,
        'daily_runtime': {'min': min(runtimes), 'median': median(runtimes), 'max': max(runtimes)},
        'fuel_spent': sum(sum(day['fuel_spent'].values()) for day in days),
        'fuel_received': sum(sum(day['fuel_received'].values()) for day in days),
        'counts': counts,
        'refinement_seconds': alns_time,
        'iterations_per_second': counts['iterations'] / alns_time if alns_time else 0,
        'operators': operators,
    }


def verify_rollout(game, days, binary):
    states, checks = replay(game, [day['official_actions'] for day in days], binary)
    for state, expected, check in zip(states, days, checks):
        for key in ('score', 'end_agents', 'fuel_spent', 'fuel_received', 'road_stay'):
            if expected[key] != check[key]:
                raise ValueError(f"Day {state['day']} rollout differs in {key}")
        if expected['road_conditions'] != state['road_conditions']:
            raise ValueError(f"Day {state['day']} traffic history differs")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--binary')
    parser.add_argument('--seconds', type=float, default=5)
    parser.add_argument('--iterations', type=int, default=400)
    parser.add_argument('--seed', type=int, default=42)
    parser.add_argument('--trials', type=int, default=6)
    parser.add_argument('--mode', choices=['focus', 'rollout'], default='rollout')
    parser.add_argument('--presets', choices=['stage1', *PRESETS], nargs='+', default=['four'])
    parser.add_argument('--require-baseline', action='store_true',
                        help='fail the benchmark if any full rollout scores below 32 / 299 / 330')
    args = parser.parse_args()
    if args.require_baseline and args.mode != 'rollout':
        parser.error('--require-baseline requires a full rollout')

    fixture = json.loads(BASELINE.read_text(encoding='utf-8'))
    game = fixture['game']
    states, reference = replay(game, fixture['official_actions'], args.binary)
    observed = (score(reference), [day['score']['day_types'] for day in reference],
                [a['fuel'] for a in reference[-1]['end_agents'] if a['role'] == 'patrol'],
                Counter(states[-1]['road_conditions'].values()))
    expected = tuple(fixture[field] for field in ('score', 'daily_types', 'final_fuel',
                                                'final_road_conditions'))
    if observed != expected:
        raise ValueError(f'Frozen practice benchmark differs from the simulator: {observed}')
    if ([a['position'] for a in game['agents']] != [752, 156, 362, 543, 804] or
            [a['role'] for a in game['agents']] != ['patrol'] * 4 + ['refuel']):
        raise ValueError('Frozen practice benchmark changed roles or starting locations')

    runs = {}
    for preset in args.presets:
        alns = {} if preset == 'stage1' else {'iterations': args.iterations, **PRESETS[preset]}
        base = {'trials': args.trials, 'seed': args.seed, 'seconds': args.seconds,
                'lookahead': 2, 'terminal_heuristic': 'coverage', 'alns': alns}
        begin = perf_counter()
        if args.mode == 'rollout':
            result = request_native({**base, 'operation': 'rollout', 'game': game}, binary=args.binary)
            days = result['daily_reports']
        else:
            days = [request_native({**base, 'operation': 'refine',
                                    'seed_offset': day - 1, 'game': states[day - 1],
                                    'official_actions': reference[day - 1]['official_actions']},
                                   binary=args.binary)['report'] for day in FOCUS]
        elapsed = perf_counter() - begin
        summary = summarize(days, elapsed)
        if args.mode == 'rollout':
            verify_rollout(game, days, args.binary)
            summary['meets_baseline'] = summary['score'] >= fixture['score']
            summary['change_vs_baseline'] = [a - b for a, b in zip(summary['score'], fixture['score'])]
            summary['matches_baseline_actions'] = (
                [day['official_actions'] for day in days] == fixture['official_actions'])
        print(preset, summary['score'], summary['daily_types'], summary['counts'],
              f'{elapsed:.3f}s', f"{summary['iterations_per_second']:.1f} iterations/s", flush=True)
        runs[preset] = {**summary, 'options': alns, 'days': days}
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({
        'baseline': {key: fixture[key] for key in ('checkpoint', 'score', 'daily_types',
                                                    'final_fuel', 'final_road_conditions')},
        'mode': args.mode, 'seed': args.seed, 'trials': args.trials,
        'seconds_per_day': args.seconds,
        'days': list(FOCUS) if args.mode == 'focus' else list(range(1, game['days'] + 1)),
        'runs': runs,
    }, indent=2) + '\n', encoding='utf-8')
    if args.require_baseline:
        failed = [name for name, run in runs.items() if not run['meets_baseline']]
        if failed:
            parser.exit(1, f"Below the verified practice baseline: {', '.join(failed)}\n")


if __name__ == '__main__':
    main()

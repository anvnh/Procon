"""Verify and benchmark a captured single-team match with python -m benchmarks.lookahead."""

import argparse
import json
from pathlib import Path
from time import perf_counter

from hexudon.native_bridge import rollout, simulate_official
from hexudon.wire import normalize_official


def load(path):
    return json.loads(path.read_text(encoding='utf-8'))


def verify_capture(directory, binary):
    config = load(directory / 'config.json')
    if config.get('players') != 1:
        raise ValueError('The reference replay requires a single-team capture')
    seen = []
    end_agents = None
    recent_volume = []
    reference = []
    for index, steps in enumerate(config['daySteps']):
        name = f'day-{index:03}'
        observed = load(directory / f'{name}.input.json')
        submitted = load(directory / f'{name}.payload.json')
        saved = load(directory / f'{name}.report.json')
        game = normalize_official(config, observed, seen_global=seen, binary=binary)
        if end_agents is not None and end_agents != game['agents']:
            raise ValueError(f'Day {index + 1} agent transition differs')
        if index == 0:
            initial = game
        else:
            projected = {}
            for cell in game['road_conditions']:
                stay = sum(day.get(cell, 0) for day in recent_volume)
                projected[cell] = ('jam' if stay >= config['jammedThreshold'] else
                                   'congested' if stay >= config['busyThreshold'] else 'smooth')
            if projected != game['road_conditions']:
                raise ValueError(f'Day {index + 1} traffic differs')
        actual = simulate_official(game, submitted['actions'], binary=binary)
        # End agents are checked against the server's following-day input.
        # Some captures were produced by older local refueling simulations.
        for field in ('score', 'match_types_after_day'):
            if actual[field] != saved[field]:
                raise ValueError(f'Day {index + 1} {field} differs')
        end_agents = actual['end_agents']
        seen = actual['match_types_after_day']
        recent_volume = [actual['road_stay'], *recent_volume[:1]]
        reference.append({**actual, 'steps': steps,
                          'road_conditions': game['road_conditions'],
                          'optimizer_seconds': saved['optimizer_seconds']})
    return initial, reference


def totals(days):
    return {
        'global_types': len(days[-1]['match_types_after_day']),
        'daily_types': sum(day['score']['day_types'] for day in days),
        'servings': sum(day['score']['servings'] for day in days),
        'fuel_spent': sum(sum(day['fuel_spent'].values()) for day in days),
        'fuel_received': sum(sum(day['fuel_received'].values()) for day in days),
    }


def verify_sacrifices(days):
    for day in days:
        search = day.get('lookahead')
        if search and day['score']['day_types'] < search['immediate_reference_types']:
            if search['forecast_objective'] <= search['reference_objective']:
                raise ValueError(f"Day {day['day']} sacrifices types without a better forecast")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('capture', type=Path)
    parser.add_argument('--binary')
    parser.add_argument('--seconds', type=float, default=5)
    parser.add_argument('--trials', type=int, default=6)
    parser.add_argument('--seed', type=int, default=42)
    parser.add_argument('--depths', type=int, choices=range(1, 5), nargs='+', default=[1, 2, 3, 4])
    parser.add_argument('--heuristics', choices=['none', 'reserve', 'coverage'], nargs='+',
                        default=['none', 'reserve', 'coverage'])
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()

    game, reference = verify_capture(args.capture, args.binary)
    capture_totals = totals(reference)
    print('Verified capture', capture_totals, flush=True)
    runs = []
    for depth in args.depths:
        for heuristic in (['none'] if depth == 1 else args.heuristics):
            begin = perf_counter()
            projection = rollout(game, trials=args.trials, seed=args.seed, seconds=args.seconds,
                                 binary=args.binary, lookahead=depth, terminal_heuristic=heuristic)
            elapsed = perf_counter() - begin
            days = projection['daily_reports']
            verify_sacrifices(days)
            summary = {'depth': depth, 'heuristic': heuristic, **totals(days),
                       'wall_seconds': elapsed,
                       'daily_scores': [day['score']['day_types'] for day in days],
                       'completed_depths': [day.get('lookahead', {}).get('completed_depth', 1)
                                            for day in days],
                       'changed_days': [day['day'] for day, saved in zip(days, reference)
                                        if day['official_actions'] != saved['official_actions']]}
            print(summary, flush=True)
            runs.append({**summary, 'days': days})
    args.output.write_text(json.dumps({
        'settings': {'seed': args.seed, 'trials': args.trials, 'seconds_per_day': args.seconds},
        'capture': {**capture_totals, 'days': reference}, 'runs': runs,
    }, indent=2) + '\n', encoding='utf-8')


if __name__ == '__main__':
    main()

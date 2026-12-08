"""Replay the Stage 3.5 budget matrix and fixed-state policy comparisons."""

import argparse
from collections import Counter
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from time import perf_counter

from benchmarks.alns import replay, score, start_next_day, summarize
from benchmarks.traffic import FIXTURE
from benchmarks.traffic_diagnostics import diagnostics
from hexudon.native_bridge import binary_path, request_native, simulate_official


BUDGETS = {'A': (5, 400), 'B': (10, 400), 'C': (5, 800),
           'D': (10, 800), 'E': (20, 400), 'F': (20, 1600)}
STATE_FIELDS = ('day', 'steps', 'agents', 'seen_global', 'collected_day_types',
                'road_conditions', 'road_history')
EXACT_FIELDS = ('score', 'day_types', 'match_types_after_day', 'end_agents',
                'road_stay', 'refuels', 'fuel_spent', 'fuel_received')


def load(path):
    return json.loads(Path(path).read_text(encoding='utf-8'))


def save(path, data):
    with path.open('x', encoding='utf-8') as output:
        json.dump(data, output, separators=(',', ':'), allow_nan=False)
        output.write('\n')


def policy(label, *, profile='recovery', depth=2, cooling=0, workers=4, extra=None):
    seconds, iterations = BUDGETS[label]
    alns = {'iterations': iterations, 'workers': workers}
    if cooling:
        alns['cooling_iterations'] = cooling
    return {'seconds': seconds, 'seed': 42, 'trials': 6, 'lookahead': depth,
            'terminal_heuristic': 'coverage', 'alns': alns,
            'traffic': {'profile': profile, **(extra or {})}}


def state(game):
    return {field: game.get(field, []) for field in STATE_FIELDS}


def signature(data):
    canonical = json.dumps(data, sort_keys=True, separators=(',', ':'))
    return sha256(canonical.encode()).hexdigest()


def next_state(game, report):
    if game['day'] == game['days']:
        return None
    following = deepcopy(game)
    start_next_day(following, report)
    return following


def require_exact(game, report, checked):
    for field in EXACT_FIELDS:
        if report[field] != checked[field]:
            raise ValueError(f"Day {game['day']} differs in {field}")


def describe(game, report, checked):
    following = next_state(game, checked)
    require_exact(game, report, checked)
    return {**report, 'starting_state': state(game), 'actions': checked['actions'],
            'official_actions': checked['official_actions'],
            'exact_objective': [len(checked['match_types_after_day']),
                                checked['score']['day_types'], checked['score']['servings']],
            'missing_brands': sorted({s['chain'] for s in game['spots']} -
                                     set(checked['day_types'])),
            'route_signature': signature(checked['official_actions']),
            'terminal_signature': signature(state(following) if following else checked['end_agents']),
            'predicted_next_road_conditions': following['road_conditions'] if following else None,
            'candidate_valid': True}


def plan(game, options, binary):
    request = {**options, 'operation': 'plan', 'seed_offset': game['day'] - 1}
    begin = perf_counter()
    response = request_native({**request, 'game': game}, binary=binary)
    elapsed = perf_counter() - begin
    report, matrix = response['report'], response['official_actions']
    day = describe(game, report, simulate_official(game, matrix, binary=binary))
    return {**day, 'native_request': request, 'subprocess_wall_seconds': elapsed}


def inspect_plan(game, day, options, binary):
    return request_native({**options, 'operation': 'alns_probe', 'seconds': 10,
                           'seed_offset': game['day'] - 1, 'game': game,
                           'official_actions': day['official_actions'],
                           'checkpoints': []}, binary=binary)['warm']


def complete(initial, options, binary):
    request = {**options, 'operation': 'rollout'}
    begin = perf_counter()
    days = request_native({**request, 'game': initial}, binary=binary)['daily_reports']
    elapsed = perf_counter() - begin
    states, exact = replay(initial, [day['official_actions'] for day in days], binary)
    for game, day in zip(states, days):
        if day['road_conditions'] != game['road_conditions']:
            raise ValueError(f"Day {game['day']} differs in road conditions")
    records = [describe(game, report, checked) for game, report, checked in zip(states, days, exact)]
    return {'request': request, **summarize(days, elapsed), 'days': records,
            'official_cumulative_response_time': None}


def reference(initial, path, binary):
    run = load(path)
    matrices = [day['official_actions'] for day in run['days']]
    states, exact = replay(initial, matrices, binary)
    if score(exact) != run['score']:
        raise ValueError(f'{path} differs when replayed')
    for game, saved, checked in zip(states, run['days'], exact):
        require_exact(game, saved, checked)
    return run, states, exact


def reference_run(initial, args, label, binary=None):
    path = args.reference_dir / f'frozen-{label}-1.json'
    if not path.is_file():
        path = args.reference_dir / f'matrix-{label}-1.json'
    return reference(initial, path, binary or args.binary)


def matrix(initial, args):
    for repetition in range(1, args.repeats + 1):
        for label in args.cases:
            row = complete(initial, policy(label, depth=args.depth, cooling=args.cooling,
                                            profile=args.profile, workers=args.workers,
                                            extra=args.traffic), args.binary)
            save(args.output / f'matrix-{label}-{repetition}.json',
                 {'case': label, 'repetition': repetition, **row})
            print(label, repetition, row['score'], row['daily_types'],
                  f"{row['wall_seconds']:.3f}s", flush=True)


def counterfactual(initial, args):
    options = {label: policy(label, cooling=args.cooling) for label in ('B', 'D')}
    for inherited in ('A', 'D'):
        run, states, realized = reference_run(initial, args, inherited)
        rows = []
        for game, truth in zip(states, realized):
            day = game['day']
            entry = {'day': day, 'state_signature': signature(state(game)),
                     'realized_reference_matrix': truth['official_actions'], 'plans': {}}
            for label, config in options.items():
                trial = plan(game, config, args.binary)
                if args.probe_binary:
                    trial['independent_forecast'] = inspect_plan(game, trial, config,
                                                                 args.probe_binary)
                if args.continue_one_day and day < game['days']:
                    following = next_state(game, trial)
                    successor = plan(following, policy('A'), args.binary)
                    trial['common_A_continuation'] = successor
                    trial['realized_horizon_daily_types'] = [trial['score']['day_types'],
                                                             successor['score']['day_types']]
                entry['plans'][label] = trial
            rows.append(entry)
            print('fixed', inherited, day, [entry['plans'][p]['exact_objective'] for p in options],
                  flush=True)
        save(args.output / f'fixed-{inherited}.json',
             {'inherited_policy': inherited, 'reference_score': run['score'],
              'compared_policies': options, 'days': rows})


def cross_policy(initial, args):
    for prefix, successor in (('A', 'D'), ('D', 'A')):
        saved, states, exact = reference_run(initial, args, prefix)
        for prefix_days in (1, 6, 7):
            # Starting state is recreated by exact replay of every prefix action.
            game = states[prefix_days]
            reports = [describe(game, report, checked) for game, report, checked in
                       zip(states[:prefix_days], saved['days'][:prefix_days], exact[:prefix_days])]
            while game is not None:
                trial = plan(game, policy(successor), args.binary)
                reports.append(trial)
                game = next_state(game, trial)
            row = {'prefix_policy': prefix, 'prefix_days': prefix_days,
                   'continuation_policy': successor, 'continuation_request': policy(successor),
                   'score': score(reports), 'official_cumulative_response_time': None,
                   'daily_types': [r['score']['day_types'] for r in reports],
                   'daily_servings': [r['score']['servings'] for r in reports], 'days': reports}
            print('cross', prefix, successor, prefix_days, row['score'], row['daily_types'], flush=True)
            save(args.output / f'cross-{prefix}{prefix_days}-{successor}.json', row)


def traces(initial, args):
    for label in ('A', 'D'):
        run, states, exact = reference_run(initial, args, label)
        rows = diagnostics(states, exact)
        for game, source, checked, row in zip(states, run['days'], exact, rows):
            record = describe(game, source, checked)
            row['replay'] = record
            if args.probe_binary:
                row['independent_forecast'] = inspect_plan(game, record, policy(label), args.probe_binary)
            spots = {s['cell']: s['chain'] for s in game['spots']}
            for agent in row['agents']:
                if agent['role'] != 'patrol':
                    continue
                cell = agent['start_position']
                visits = ([{'cell': cell, 'brand': spots[cell]}] if cell in spots else [])
                for command in record['actions'][agent['id']]:
                    if command['type'] == 'move':
                        cell = command['to']
                        if cell in spots:
                            visits.append({'cell': cell, 'brand': spots[cell]})
                agent['ordered_spot_visits'] = visits
                agent['distinct_brands_visited'] = len({visit['brand'] for visit in visits})
            print('trace', label, row['day'], Counter(m['evidence'] for m in row['missing']), flush=True)
        save(args.output / f'trace-{label}.json', {'request': run['request'],
                                                   'score': run['score'], 'days': rows})


def checkpoints(initial, args):
    binary = args.probe_binary or args.binary
    for inherited in ('A', 'D'):
        _, states, _ = reference_run(initial, args, inherited, binary)
        for day in ((1, 2, 7, 8) if inherited == 'A' else (2, 7, 8)):
            game = states[day - 1]
            comparisons = {'400': (400, 0), '800': (800, 0), '1600': (1600, 0),
                           'nested-800': (800, 400), 'nested-1600': (1600, 400)}
            results = {}
            for label, (limit, cooling) in comparisons.items():
                results[label] = []
                for _ in range(args.repeats if day == 1 else 1):
                    config = policy('F', cooling=cooling, workers=args.workers)
                    config['alns']['iterations'] = limit
                    median = sorted(game['day_steps'])[len(game['day_steps']) // 2]
                    short = 4 * game['steps'] <= 3 * median
                    cap = limit + (limit // 2 if short else 0)
                    request = {**config, 'operation': 'alns_probe', 'seed_offset': day - 1,
                               'checkpoints': [i for i in (100, 200, 400, 600, 800, 1200, 1600)
                                               if i <= cap]}
                    result = request_native({**request, 'game': game}, binary=binary)
                    for worker in result['workers']:
                        keys = []
                        for point in worker['checkpoints']:
                            if not point['incremental_consistent']:
                                raise ValueError(f'Stale checkpoint on {inherited} day {day}')
                            terminal = next_state(game, point)
                            point['route_signature'] = signature(point['official_actions'])
                            point['terminal_signature'] = signature(state(terminal) if terminal
                                                                     else point['end_agents'])
                            keys.append((point['exact_objective'], point['worker_readiness']))
                        if sorted(keys) != keys:
                            raise ValueError(f'Worker incumbent regressed on {inherited} day {day}')
                    results[label].append({'request': request, **result})
            save(args.output / f'checkpoints-{inherited}{day}.json',
                 {'day': day, 'starting_state': state(game), 'experiments': results})
            print('checkpoints', inherited, day, flush=True)


def forecast_checks(initial, args):
    binary = args.probe_binary or args.binary
    for label in ('A', 'D'):
        _, states, checked = reference_run(initial, args, label, binary)
        actual = []
        for game, day in zip(states, checked):
            forecast = inspect_plan(game, day, policy(label), binary)
            actual.append(forecast)
        fixed = load(args.reference_dir / 'frozen-details' / f'fixed-{label}.json')
        for game, day in zip(states, fixed['days']):
            for plan_label, trial in day['plans'].items():
                trial['independent_forecast'] = inspect_plan(game, trial, policy(plan_label), binary)
        save(args.output / f'forecasts-{label}.json',
             {'realized_match_plans': actual, 'fixed_state_plans': fixed})
        print('forecasts', label, flush=True)


def state_components(initial, args):
    _, a_states, _ = reference_run(initial, args, 'A')
    _, d_states, _ = reference_run(initial, args, 'D')
    for day in (2, 8):
        a, d = a_states[day - 1], d_states[day - 1]
        options = policy('D')
        hypotheses = {}
        for label, source in (('D', d), ('A', a)):
            swapped = a if label == 'D' else d
            road_keys = ('road_conditions', 'road_history')
            hypotheses[label] = source
            hypotheses[label + '-other-roads'] = {**source, **{k: swapped[k] for k in road_keys}}
            hypotheses[label + '-other-patrol-fuel'] = {
                **source, 'agents': [{**agent, 'fuel': other['fuel']}
                                     for agent, other in zip(source['agents'], swapped['agents'])]}
            hypotheses[label + '-other-tanker-position'] = {
                **source, 'agents': [{**agent, 'position': other['position']}
                                     if agent['role'] == 'refuel' else agent
                                     for agent, other in zip(source['agents'], swapped['agents'])]}
        rows = {label: plan(game, options, args.binary) for label, game in hypotheses.items()}
        save(args.output / f'state-components-{day}.json',
             {'day': day, 'synthetic_state_diagnostics': True, 'plans': rows})
        print('state components', day, {label: row['exact_objective'] for label, row in rows.items()}, flush=True)


def horizon_controls(initial, args):
    for label in args.cases:
        deeper = complete(initial, policy(label, depth=3), args.binary)
        save(args.output / f'horizon-{label}-3.json', deeper)
        options = policy(label)
        game = deepcopy(initial)
        median = sorted(game['day_steps'])[len(game['day_steps']) // 2]
        days = []
        while game is not None:
            upcoming = game['day_steps'][game['day']:game['day'] + 2]
            extend = len(upcoming) == 2 and all(4 * steps <= 3 * median for steps in upcoming)
            day = plan(game, {**options, 'lookahead': 3 if extend else 2}, args.binary)
            days.append(day)
            game = next_state(game, day)
        selective = summarize(days, sum(day['subprocess_wall_seconds'] for day in days))
        save(args.output / f'horizon-{label}-selective.json',
             {**selective, 'official_cumulative_response_time': None, 'days': days})
        print('horizon', label, deeper['score'], selective['score'], flush=True)


def prefix_guard(initial, args):
    prefix = policy('B')
    extension = policy('D', cooling=400)
    candidates = {'prefix': plan(initial, prefix, args.binary),
                  'extended': plan(initial, extension, args.binary)}
    for candidate in candidates.values():
        candidate['independent_forecast'] = inspect_plan(initial, candidate, prefix, args.binary)
    # Compare both measured forecasts under identical evaluation semantics.
    def forecast_rank(candidate):
        forecast = candidate['independent_forecast']
        return forecast['forecast_objective'], forecast['forecast_readiness']

    preferred = max(candidates, key=lambda name: forecast_rank(candidates[name]))
    continuations = {}
    for name, first in candidates.items():
        rows = [first]
        game = next_state(initial, first)
        while game is not None:
            day = plan(game, extension, args.binary)
            rows.append(day)
            game = next_state(game, day)
        continuations[name] = {'score': score(rows), 'days': rows,
                               'official_cumulative_response_time': None}
    save(args.output / 'prefix-guard.json',
         {'preferred_by_forecast': preferred, 'continuation_request': extension,
          'continuations': continuations})
    print('prefix guard', preferred, {k: v['score'] for k, v in continuations.items()}, flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sections = {'matrix': matrix, 'fixed': counterfactual, 'cross': cross_policy,
                'trace': traces, 'checkpoints': checkpoints, 'forecasts': forecast_checks,
                'state-components': state_components, 'horizon': horizon_controls,
                'prefix-guard': prefix_guard}
    parser.add_argument('section', choices=sections)
    parser.add_argument('--fixture', type=Path, default=FIXTURE)
    parser.add_argument('--binary', type=Path)
    parser.add_argument('--probe-binary', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--reference-dir', type=Path, default=Path('runtime/replays/stage35'))
    parser.add_argument('--repeats', type=int, default=2)
    parser.add_argument('--cases', choices=BUDGETS, nargs='+', default=list(BUDGETS))
    parser.add_argument('--profile', default='recovery', choices=('stage2', 'recovery', 'traffic'))
    parser.add_argument('--depth', type=int, default=2, choices=(1, 2, 3, 4))
    parser.add_argument('--cooling', type=int, default=0)
    parser.add_argument('--workers', type=int, default=4)
    parser.add_argument('--traffic', type=json.loads)
    parser.add_argument('--continue-one-day', action='store_true')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    fixture = load(args.fixture)
    initial = fixture['game']
    if initial['traffic_thresholds']['teams'] != 1:
        raise ValueError('This benchmark requires a complete single-team traffic history')
    _, baseline = replay(initial, fixture['official_actions'], args.binary)
    if (score(baseline) != fixture['score'] or baseline[-1]['end_agents'] != fixture['final_agents']
            or [day['score']['day_types'] for day in baseline] != fixture['daily_types']):
        raise ValueError('Frozen reference differs from the simulator')
    native = binary_path(args.binary)
    save(args.output / f'{args.section}-inputs.json',
         {'fixture': str(args.fixture), 'initial_game': initial, 'reference_score': fixture['score'],
          'binary': str(native), 'binary_sha256': sha256(native.read_bytes()).hexdigest()})
    sections[args.section](initial, args)


if __name__ == '__main__':
    main()

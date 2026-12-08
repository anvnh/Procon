"""Generate and replay deterministic synthetic HEXUDON configurations offline."""

import argparse
from collections import Counter
from fractions import Fraction
from pathlib import Path
import platform
import random
from time import perf_counter

from benchmarks.stability import load, policy, require_exact, save, signature
from benchmarks.traffic_diagnostics import network, trace
from hexudon.api import ACTIVE_ACTIONS, PRACTICE_ACTIONS, ROLES, validate_post_body
from hexudon.native_bridge import binary_path, choose_official_roles, request_native
from hexudon.wire import normalize_official


FIXTURES = Path(__file__).with_name('fixtures') / 'stage36'
OPENAPI = Path(__file__).resolve().parents[1] / 'tests' / 'fixtures' / 'openapi.json'
TERRAINS = ('plain', 'road', 'mountain', 'pond')
STATUS = {'smooth': 0, 'congested': 1, 'jam': 2}
# First tuple: width, days, day seconds, spots, brands, stock, agents, role seconds.
# Second tuple: synthetic fuel, teams, busy threshold, jam threshold, terrain weights.
CASES = {
    'easy-v12': ((32, 6, 30, 32, 16, 4, 7, 30), (52, 4, 2, 5, (62, 15, 17, 6))),
    'medium-v12': ((20, 7, 45, 20, 20, 5, 4, 45), (33, 6, 1, 4, (72, 13, 10, 5))),
    'hard-v12': ((26, 8, 45, 26, 24, 5, 5, 45), (67, 8, 3, 6, (46, 35, 13, 6))),
    'very-hard-v12': ((32, 10, 45, 32, 32, 5, 5, 45), (112, 10, 2, 7, (49, 16, 27, 8))),
    'medium-v3': ((24, 7, 60, 24, 18, 5, 5, 90), (43, 1, 4, 9, (60, 11, 24, 5))),
    'hard-v3': ((32, 8, 60, 32, 26, 7, 7, 120), (193, 10, 5, 11, (48, 29, 17, 6))),
    'medium-v12-live-variant': ((20, 7, 45, 20, 16, 4, 4, 45), (33, 6, 1, 4, (72, 13, 10, 5))),
}


def connected(board):
    _, neighbors = network(board, smooth=True)
    cells = {i for i, terrain in enumerate(board['terrain']) if terrain != 'pond'}
    visited = {min(cells)}
    frontier = list(visited)
    while frontier:
        for cell in neighbors[frontier.pop()]:
            if cell is not None and cell not in visited:
                visited.add(cell)
                frontier.append(cell)
    return visited == cells


def make_fixture(name):
    settings, sample = CASES[name]
    size, days, seconds, spots, brands, stock, agents, selection = settings
    fuel, teams, busy, jam, weights = sample
    rng = random.Random(42)
    width = height = size
    corners = [0, width - 1, width * (height - 1), width * height - 1]
    locations = corners + rng.sample([i for i in range(width * height) if i not in corners],
                                     spots - len(corners))
    # Keep starts away from the far corners and leave a mountain ridge with gaps.
    starts = rng.sample([y * width + x for y in range(2, height - 2)
                         for x in range(2, width - 2) if y * width + x not in locations], agents)
    terrain = rng.choices(TERRAINS, weights=weights, k=width * height)
    for y in range(1, height - 1):
        if y % 7 not in (0, 1):
            terrain[y * width + width // 2] = 'mountain'
    for cell in locations + starts:
        terrain[cell] = 'plain'
    board = {'terrain': terrain, 'width': width, 'height': height, 'road_conditions': {}}
    if not connected(board):
        # A deterministic repair that preserves ponds away from narrow pockets.
        for cell, kind in enumerate(terrain):
            if kind == 'pond':
                terrain[cell] = 'mountain'
                if connected(board):
                    break
    step_factors = (1, 4, 1, 1.5, 3.5, 2, 1.25, 4, 2.75, 1)
    config = {
        'startsAt': 0, 'map': {'width': width, 'height': height, 'cells': [
            [TERRAINS.index(cell) for cell in terrain[offset:offset + width]]
            for offset in range(0, len(terrain), width)]},
        'spots': [{'brand': 201 + index % brands * 7, 'pos': cell, 'stocks': stock}
                  for index, cell in enumerate(locations)],
        'agents': starts, 'fuelLimits': fuel, 'players': teams,
        'busyThreshold': busy, 'jammedThreshold': jam,
        'daySteps': [int((width + height) * factor) for factor in step_factors[:days]],
        'daySeconds': [seconds] * days, 'agent_selection_time_limit': selection,
        'is_practice': teams == 1,
    }
    return {'source': 'synthetic', 'case': name, 'generator_seed': 42, 'config': config}


def road_conditions(roads, aggregate_history, config):
    conditions = {}
    for cell in roads:
        volume = Fraction(sum(day.get(cell, 0) for day in aggregate_history), config['players'])
        conditions[cell] = ('jam' if volume >= config['jammedThreshold'] else
                            'congested' if volume >= config['busyThreshold'] else 'smooth')
    return conditions


def opponent_stations(game):
    """Synthetic teams each move one patrol from a plain onto a road on day one."""
    _, neighbors = network(game, smooth=True)
    spots = {spot['cell'] for spot in game['spots']}
    stations = []
    for origin, kind in enumerate(game['terrain']):
        if kind != 'plain' or origin in spots:
            continue
        for target in neighbors[origin]:
            if target is not None and game['terrain'][target] == 'road':
                stations.append((origin, target))
                break
    return [stations[index * len(stations) // game['traffic_thresholds']['teams']]
            for index in range(1, game['traffic_thresholds']['teams'])]


def independent_check(game, matrix, checked):
    replay, _, _ = trace(game, matrix)
    occupancy = Counter()
    for row in replay['rows']:
        occupancy.update(row['road_move_steps'])
        occupancy.update(row['road_wait_steps'])
    if (dict(occupancy) != checked['road_stay'] or replay['types'] != checked['day_types']
        or replay['global_types'] != checked['match_types_after_day']
        or replay['servings'] != checked['score']['servings'] or replay['refuels'] != checked['refuels']):
        raise ValueError(f"Independent replay diverged on day {game['day']}")
    for row, agent in zip(replay['rows'], checked['end_agents'], strict=True):
        if (row['end_position'], row['end_fuel']) != (agent['position'], agent['fuel']):
            raise ValueError(f"Independent agent state diverged on day {game['day']}")


def terminate(report):
    traffic = report.get('traffic_search', {})
    return {
        'layout': report.get('layout_termination'),
        'lookahead_generation': report.get('lookahead', {}).get('generation_termination'),
        'lookahead': report.get('lookahead', {}).get('termination'),
        'alns': report.get('alns', {}).get('termination', report.get('alns_termination')),
        'workers': [worker['termination'] for worker in report.get('alns', {}).get('worker_search', [])],
        'recovery_generation': traffic.get('recovery_termination'),
        'recovery': traffic.get('termination', report.get('traffic_termination')),
    }


def search_counts(report):
    alns = report.get('alns', {})
    return {'alns_iteration_limit_per_worker': alns.get('iteration_limit_per_worker'),
            'alns_iterations_by_worker': alns.get('worker_iterations', []),
            'alns_simulator_rejections': alns.get('simulator_rejected', 0),
            'recovery_finalists_checked': report.get('traffic_search', {}).get('final_checks', 0)}


def run_case(fixture, binary):
    config = fixture['config']
    settings = policy('A')
    spec = load(OPENAPI)
    started = perf_counter()
    selected = choose_official_roles(config, **{k: settings[k] for k in ('seconds', 'seed', 'trials')},
                                     binary=binary, timeout=settings['seconds'] + 0.25)
    selection_seconds = perf_counter() - started
    validate_post_body(spec, ROLES, {'game_id': fixture['case'], 'types': selected['types']})
    agents = [{'kind': role, 'pos': position, 'fuel': config['fuelLimits']}
              for role, position in zip(selected['types'], config['agents'], strict=True)]
    road_cells = [str(i) for i, cell in enumerate(sum(config['map']['cells'], [])) if cell == 1]
    stations = opponent_stations(normalize_official(config, binary=binary))
    own_history, aggregate_history, known_types, days = [], [], [], []
    for index, steps in enumerate(config['daySteps']):
        roads = road_conditions(road_cells, aggregate_history, config) if index else dict.fromkeys(road_cells, 'smooth')
        day_data = {
            'day': index, 'endsAt': None, 'agents': agents,
            'others': [{'id': team, 'agents': [
                {'kind': 0, 'pos': (station if index else origin) if i == 0 else start}
                for i, start in enumerate(config['agents'])]}
                for team, (origin, station) in enumerate(stations, 1)],
            'traffics': [{'pos': int(cell), 'status': STATUS[condition]} for cell, condition in roads.items()],
        }
        game = normalize_official(config, day_data, seen_global=known_types, binary=binary)
        game['road_history'] = own_history
        if game['road_conditions'] != roads or game['steps'] != steps:
            raise ValueError('The current state must use the provided roads and steps')
        before = perf_counter()
        plan = request_native({**settings, 'operation': 'plan', 'game': game, 'seed_offset': index},
                              binary=binary, timeout=settings['seconds'] + 0.25)
        elapsed = perf_counter() - before
        matrix = plan['official_actions']
        endpoint = PRACTICE_ACTIONS if config['is_practice'] else ACTIVE_ACTIONS
        validate_post_body(spec, endpoint, {'game_id': fixture['case'], 'day': index, 'actions': matrix})
        checked = request_native({'operation': 'simulate_official', 'game': game, 'traffic_details': True,
                                  'official_actions': matrix}, binary=binary, timeout=5)
        require_exact(game, plan['report'], checked)
        independent_check(game, matrix, checked)
        own = checked['road_stay']
        opponent = Counter(str(station) for _, station in stations)
        opponent = {cell: count * (steps - (0 if index else 2)) for cell, count in opponent.items()}
        own_history = [own, *own_history[:1]]
        aggregate_history = [dict(Counter(own) + Counter(opponent)), *aggregate_history[:1]]
        following = road_conditions(road_cells, aggregate_history, config)
        forecast = checked.get('forecast_next_road_conditions')
        mismatches = None if forecast is None else sum(forecast[cell] != following[cell] for cell in road_cells)
        days.append({'day': index + 1, 'steps': steps, 'official_window_seconds': config['daySeconds'][index],
                     'effective_search_seconds': settings['seconds'], 'subprocess_wall_seconds': elapsed,
                     'native_seconds': plan['report']['optimizer_seconds'], 'valid': True,
                     'termination': terminate(plan['report']), 'search_counts': search_counts(plan['report']),
                     'score': checked['score'],
                     'actions_sha256': signature(matrix), 'actions': matrix, 'start': game, 'checked': checked,
                     'opponent_road_stay': opponent, 'next_road_mismatches': mismatches,
                     'next_road_counts': dict(Counter(following.values())) if forecast is not None else None,
                     'next_daily_types_forecast': (plan['report'].get('lookahead', {}).get('forecast_daily_types', [])
                                                   + [None, None])[1], 'report': plan['report']})
        agents = [{'kind': int(agent['role'] == 'refuel'), 'pos': agent['position'], 'fuel': agent['fuel']}
                  for agent in checked['end_agents']]
        known_types = checked['match_types_after_day']
    brands = len({spot['brand'] for spot in config['spots']})
    daily = sum(day['score']['day_types'] for day in days)
    patrols = selected['types'].count(0)
    ceiling = brands * len(days)
    return {
        'case': fixture['case'], 'source': fixture['source'], 'valid': True,
        'score': [len(known_types), daily, sum(day['score']['servings'] for day in days)],
        'ceilings': {'global_types': brands, 'daily_types': ceiling,
                     'servings': sum(min(spot['stocks'], patrols) for spot in config['spots']) * len(days)},
        'daily_type_coverage_percent': 100 * daily / ceiling,
        'max_daily_subprocess_seconds': max(day['subprocess_wall_seconds'] for day in days),
        'role_selection': {**selected, 'subprocess_wall_seconds': selection_seconds,
                           'effective_search_seconds': settings['seconds'],
                           'official_window_seconds': config['agent_selection_time_limit']},
        'settings': settings, 'config': config, 'opponent_stations': stations,
        'official_cumulative_response_time': None, 'days': days,
    }


def compact(match):
    row = {k: v for k, v in match.items() if k not in ('config', 'days', 'opponent_stations')}
    config = match['config']
    row['dimensions'] = [config['map']['width'], config['map']['height']]
    row['parameters'] = {k: config[k] for k in ('fuelLimits', 'players', 'busyThreshold', 'jammedThreshold')}
    row['spot_count'] = len(config['spots'])
    row['stock_values'] = sorted({spot['stocks'] for spot in config['spots']})
    row['days'] = [{k: v for k, v in day.items() if k not in ('actions', 'start', 'checked', 'report', 'opponent_road_stay')}
                   for day in match['days']]
    return row


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--generate-fixtures', action='store_true')
    parser.add_argument('--output', type=Path)
    parser.add_argument('--binary', type=Path)
    parser.add_argument('--cases', choices=CASES, nargs='+', default=list(CASES))
    args = parser.parse_args()
    if args.generate_fixtures:
        FIXTURES.mkdir(parents=True, exist_ok=True)
        for name in args.cases:
            save(FIXTURES / f'{name}.json', make_fixture(name))
        return
    if args.output is None:
        parser.error('--output is required for benchmark runs')
    args.output.mkdir(parents=True, exist_ok=True)
    binary = binary_path(args.binary)
    runs = []
    for name in args.cases:
        match = run_case(load(FIXTURES / f'{name}.json'), binary)
        save(args.output / f'{name}.json', match)
        runs.append(compact(match))
        print(name, match['score'], f"{match['daily_type_coverage_percent']:.2f}% daily coverage",
              f"{match['max_daily_subprocess_seconds']:.3f}s maximum daily runtime", flush=True)
    save(args.output / 'summary.json', {'schema_version': 1, 'platform': platform.platform(),
                                       'python': platform.python_version(), 'matches': runs})


if __name__ == '__main__':
    main()

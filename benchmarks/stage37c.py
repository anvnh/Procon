"""Audit the recorded Technical Check and evaluate plans on frozen daily observations."""

import argparse
from collections import Counter
import json
from pathlib import Path

from benchmarks.alns import score
from benchmarks.stability import EXACT_FIELDS, signature
from benchmarks.stage37c_capture import FIXTURE, write_json
from benchmarks.stage37c_metrics import CONDITIONS, daily_metrics, search_summary
from benchmarks.traffic_diagnostics import trace
from hexudon.api import APIContractError
from hexudon.native_bridge import simulate_official
from hexudon.wire import normalize_official


def frozen_observations(fixture, *, binary=None):
    config, days, server = fixture['config'], fixture['days'], fixture['server']
    wire_days = list(range(len(config['daySteps'])))
    participants = server['participants']
    if (fixture['schema_version'] != 1 or not wire_days
            or [row['observation']['day'] for row in days] != wire_days
            or [row['day'] for row in server['daily_results']] != wire_days
            or fixture['checkpoint'] != {'roles_sent': True, 'pending': None, 'submitted_days': wire_days,
                                          'unverified_road_days': []}
            or not fixture['roles']['acknowledged']
            or config['players'] != participants['state_teams'] or config['players'] != participants['ranked_teams']
            or config['players'] != participants['submitted_at_least_once'] + participants['never_submitted']):
        raise ValueError('Incomplete Stage 3.7C capture or inconsistent participant count')

    # The server's Day 1 count exhausts the board's brands, so no later result is needed for history.
    brands = sorted({str(spot['brand']) for spot in config['spots']})
    if server['daily_results'][0]['types'] != len(brands):
        raise ValueError('Day 1 did not establish all match-wide brands for later observations')
    games = []
    for index, record in enumerate(days):
        day = record['observation']
        rosters = day['opponent_rosters']
        if (len(rosters) != config['players'] - 1 or any(len(row) != len(config['agents']) for row in rosters)
                or [agent['kind'] for agent in day['agents']] != fixture['roles']['types']):
            raise ValueError(f'Day {index + 1} has an incomplete observation roster')
        others = [{'id': slot, 'agents': agents} for slot, agents in enumerate(rosters, 1)]
        day_data = {key: day[key] for key in ('day', 'agents', 'traffics')}
        game = normalize_official(config, {**day_data, 'others': others},
                                  seen_global=brands if index else [], binary=binary)
        roads = {str(cell) for cell, terrain in enumerate(game['terrain']) if terrain == 'road'}
        if roads != game['road_conditions'].keys():
            raise ValueError(f'Day {index + 1} is missing authoritative road conditions or lists non-roads')
        game['road_history'] = [days[past]['local_report']['road_stay'] if past < index - 1 or
                                days[past]['local_report']['end_agents'] == game['agents'] else None
                                for past in range(index - 1, max(-1, index - 3), -1)]
        games.append(game)
    return games


def differences(actual, expected, evidence, day=None):
    return [{'day': day, 'evidence': evidence, 'field': key, 'actual': actual.get(key), 'expected': value}
            for key, value in expected.items() if actual.get(key) != value]


def replay_day(game, matrix, *, binary=None):
    if (not isinstance(matrix, list) or len(matrix) != len(game['agents'])
            or any(not isinstance(row, list) or any(type(action) is not int for action in row) for row in matrix)):
        raise ValueError(f"Day {game['day']} requires a matrix of official integer action rows")
    native = simulate_official(game, matrix, binary=binary)
    observed, timelines, fuel = trace(game, matrix)
    occupancy = Counter()
    for row in observed['rows']:
        occupancy.update(row['road_move_steps'])
        occupancy.update(row['road_wait_steps'])
    independent = {
        'score': {'new_match_types': len(set(observed['global_types']) - set(game['seen_global'])),
                  'day_types': len(observed['types']), 'servings': observed['servings']},
        'day_types': observed['types'], 'match_types_after_day': observed['global_types'],
        'road_stay': dict(occupancy), 'refuels': observed['refuels'],
        'end_agents': [{'id': row['id'], 'role': row['role'], 'position': row['end_position'],
                        'fuel': row['end_fuel']} for row in observed['rows']],
        **{key: {row['id']: row[key] for row in observed['rows'] if row['role'] == 'patrol'}
           for key in ('fuel_spent', 'fuel_received')},
    }
    return native, independent, daily_metrics(game, observed, timelines, fuel)


def audit_road_evidence(game, previous_occupancy):
    """Compare the team's verified contribution to the server's category bounds."""
    limits = game['traffic_thresholds']
    busy, jam = (limits[key] * limits['teams'] for key in ('busy', 'jam'))
    bounds = {'smooth': (0, busy - 1), 'congested': (busy, jam - 1), 'jam': (jam, None)}
    minimum_other_steps = 0
    needs_others = 0
    discrepancies = []
    cells = game['road_conditions']
    recent = previous_occupancy[-2:]
    if not recent:
        discrepancies = differences(cells, dict.fromkeys(cells, 'smooth'), 'server_opening_roads', game['day'])
    else:
        for cell, condition in cells.items():
            own_steps = sum(day.get(cell, 0) for day in recent)
            lower, upper = bounds[condition]
            needs_others += own_steps < lower
            minimum_other_steps += max(0, lower - own_steps)
            if upper is not None and own_steps > upper:
                discrepancies.append({'day': game['day'], 'evidence': 'server_road_category_bound',
                                      'field': cell, 'actual': own_steps, 'expected': {'maximum_own_steps': upper,
                                                                                      'condition': condition}})
    return {'road_cells_checked': len(cells), 'prior_days_in_window': len(recent),
            'roads_requiring_opponent_occupancy': needs_others,
            'minimum_opponent_steps_in_window': minimum_other_steps}, discrepancies


def final_agents(server_state):
    return [{'id': row['agent_id'], 'role': row['type'], 'position': row['cell'],
             'fuel': -1 if row['fuel'] is None else row['fuel']} for row in server_state['agents']]


def match_totals(days):
    metrics = [day['metrics'] for day in days]
    gaps_by_stock = Counter()
    gap_at_visited_spots = 0
    for day in metrics:
        for spot in day['spots']:
            gap = spot['uncollected_within_ceiling']
            if gap:
                gaps_by_stock[str(spot['starting_stock'])] += gap
                if spot['distinct_patrol_visits']:
                    gap_at_visited_spots += gap
    return {
        **{key: sum(day[key] for day in metrics)
           for key in ('serving_ceiling', 'uncollected_servings_within_ceiling', 'starting_stock',
                       'remaining_stock', 'refueling_events')},
        'uncollected_at_visited_spots': gap_at_visited_spots,
        'uncollected_by_starting_stock': dict(gaps_by_stock),
        'unused_solver_budget_seconds': round(sum(day['search']['unused_solver_budget_seconds'] for day in days), 6),
    }


def audit_replay(fixture, games, *, binary=None):
    server, config = fixture['server'], fixture['config']
    records = fixture['days']
    finish = server['final_state']
    days, previous_occupancy, discrepancies = [], [], []
    results = []
    start = games[0]
    discrepancies.extend(differences({'positions': [a['position'] for a in start['agents']],
                                      'fuel': [a['fuel'] for a in start['agents']]},
                                     {'positions': config['agents'],
                                      'fuel': [config['fuelLimits'] if kind == 0 else -1
                                               for kind in fixture['roles']['types']]}, 'server_config', 1))
    for index, (game, record) in enumerate(zip(games, records, strict=True)):
        number = game['day']
        matrix = record['official_actions']
        native, independent, metrics = replay_day(game, matrix, binary=binary)
        results.append(native)
        discrepancies.extend(differences(native, independent, 'independent_python', number))
        discrepancies.extend(differences(native, record['local_report'], 'archived_local_report', number))
        discrepancies.extend(differences(native, {'official_actions': matrix}, 'submitted_action_round_trip', number))
        discrepancies.extend(differences(record, {'acknowledged': True}, 'server_action_acknowledgement', number))
        discrepancies.extend(differences(native['score'], {'day_types': server['daily_results'][index]['types']},
                                         'server_daily_brand_count', number))
        following = games[index + 1] if index + 1 < len(games) else None
        terminal_source = 'server_next_day_input' if following is not None else 'server_finished_state'
        terminal = following['agents'] if following is not None else final_agents(finish)
        discrepancies.extend(differences(native, {'end_agents': terminal}, terminal_source, number))
        server_refill = {agent['id']: end['fuel'] - agent['fuel'] + native['fuel_spent'][agent['id']]
                         for agent, end in zip(game['agents'], terminal, strict=True) if agent['role'] == 'patrol'}
        discrepancies.extend(differences(native, {'fuel_received': server_refill}, 'server_fuel_balance', number))
        road_check, road_discrepancies = audit_road_evidence(game, previous_occupancy)
        discrepancies.extend(road_discrepancies)
        previous_occupancy.append(native['road_stay'])
        days.append({'day': number, 'wire_day': index, 'steps': game['steps'],
                     'observation_sha256': signature(game), 'submitted_actions_sha256': signature(matrix),
                     'replay': {key: native[key] for key in EXACT_FIELDS},
                     'server_terminal_evidence': terminal_source, 'server_road_evidence': road_check,
                     'metrics': metrics, 'search': search_summary(record['search'], config['daySeconds'][index])})

    last_game = games[-1]
    replayed_score = score(results)
    recorded_score = [server['result'][key] for key in ('distinct_types', 'cumulative_daily_types', 'total_servings')]
    discrepancies.extend(differences({'score': replayed_score}, {'score': recorded_score}, 'server_result'))
    discrepancies.extend(differences(
        {'stock': {str(spot['cell']): spot['remaining_stock'] for spot in days[-1]['metrics']['spots']},
         'distinct_types': sorted(int(brand) for brand in results[-1]['match_types_after_day']),
         'total_servings': replayed_score[2], 'day': len(games),
         'road_condition': {cell: CONDITIONS.index(status) for cell, status in last_game['road_conditions'].items()}},
        {key: finish[key] for key in ('stock', 'distinct_types', 'total_servings', 'day', 'road_condition')},
        'server_finished_state', last_game['day']))
    return {
        'schema_version': 1, 'evaluation': 'recorded_action_replay', 'source': fixture['source'],
        'participant_counts': {'configured_players': config['players'], **server['participants']},
        'traffic_thresholds': last_game['traffic_thresholds'],
        'score_order': ['match_wide_brands', 'cumulative_daily_brands', 'servings'],
        'recorded_result': server['result'], 'replayed_score': replayed_score,
        'role_selection': fixture['roles'], 'days': days, 'discrepancies': discrepancies, 'totals': match_totals(days),
    }


def evaluate_fixed_state(games, baseline, candidates, *, binary=None):
    if not isinstance(candidates, dict) or not isinstance(candidates.get('days'), list) or not candidates['days']:
        raise ValueError('Candidate JSON requires a nonempty days array')
    seen = set()
    comparisons, discrepancies = [], []
    for candidate in candidates['days']:
        if not isinstance(candidate, dict):
            raise ValueError('Each candidate row must be an object')
        day = candidate.get('day')
        if type(day) is not int or not 1 <= day <= len(games) or day in seen:
            raise ValueError('Candidate days must be unique, one-based recorded days')
        seen.add(day)
        game, archived = games[day - 1], baseline['days'][day - 1]
        observation_sha256 = signature(game)
        if (observation_sha256 != archived['observation_sha256']
                or candidate.get('observation_sha256') != observation_sha256):
            raise ValueError(f'Day {day} candidate does not identify its frozen observation')
        native, independent, metrics = replay_day(game, candidate.get('official_actions'), binary=binary)
        discrepancies.extend(differences(native, independent, 'independent_python_candidate', day))
        recorded = archived['replay']
        comparisons.append({
            'day': day, 'observation_sha256': archived['observation_sha256'],
            'candidate_actions_sha256': signature(candidate['official_actions']),
            'replay': {key: native[key] for key in EXACT_FIELDS}, 'metrics': metrics,
            'delta_from_recorded': {key: value - recorded['score'][key] for key, value in native['score'].items()},
            'missing_recorded_daily_brands': sorted(set(recorded['day_types']) - set(native['day_types'])),
        })
    return {'evaluation': 'fixed_state_daily_only', 'days': sorted(comparisons, key=lambda row: row['day']),
            'discrepancies': discrepancies}


def load(path):
    return json.loads(path.read_text(encoding='utf-8'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--fixture', type=Path, default=FIXTURE)
    parser.add_argument('--binary', type=Path, help='Use an existing native solver executable')
    parser.add_argument('--candidate', type=Path, help='Evaluate one or more official matrices on frozen days')
    parser.add_argument('--export-observations', type=Path, help='Write normalized inputs for external planners')
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    try:
        fixture = load(args.fixture)
        games = frozen_observations(fixture, binary=args.binary)
        result = audit_replay(fixture, games, binary=args.binary)
        if args.candidate and not result['discrepancies']:
            result['candidate_evaluation'] = evaluate_fixed_state(games, result, load(args.candidate), binary=args.binary)
        write_json(args.output, result)
        if args.export_observations:
            write_json(args.export_observations, {'evaluation': 'fixed_state_daily_only', 'days': [
                {'day': row['day'], 'observation_sha256': row['observation_sha256'], 'game': game}
                for row, game in zip(result['days'], games, strict=True)]})
    except (ValueError, APIContractError) as error:
        parser.error(str(error))
    discrepancies = result['discrepancies'] + result.get('candidate_evaluation', {}).get('discrepancies', [])
    print(f"Replayed {' / '.join(map(str, result['replayed_score']))} across {len(games)} fixed observations. "
          f"Recorded place {result['recorded_result']['rank']} of {fixture['config']['players']}. "
          f'{len(discrepancies)} discrepancies.')
    if discrepancies:
        raise SystemExit(1)


if __name__ == '__main__':
    main()

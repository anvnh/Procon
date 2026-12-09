"""Project the private Technical Check archive into the Stage 3.7C fixture."""

import argparse
from collections import Counter
from hashlib import sha256
from io import BytesIO
import json
from math import isfinite
from pathlib import Path, PurePosixPath
from zipfile import ZipFile


FIXTURE = Path(__file__).resolve().parent / 'fixtures' / 'stage37c' / 'technical-check.json'
SOURCE = 'procon-env17-runtime.zip'
SCORE_FIELDS = ('new_match_types', 'day_types', 'servings')
ROLES = ('patrol', 'refuel')
ROLE_TIMING = ('state_preparation_seconds', 'solver_wall_seconds', 'solver_budget_seconds',
               'deadline_margin_seconds', 'pre_submission_check_seconds',
               'submission_round_trip_seconds', 'total_to_acknowledgement_seconds')
DAY_TIMING = (*ROLE_TIMING, 'state_retrieval_seconds', 'validation_and_serialization_seconds',
              'remaining_before_planning_seconds', 'overhead_after_solver_seconds',
              'remaining_before_post_seconds')


def number(value):
    if type(value) not in (int, float) or not isfinite(value):
        raise ValueError('Expected a finite numeric field in the runtime archive')
    return value


def integer(value):
    if type(value) is not int:
        raise ValueError('Expected an integer field in the runtime archive')
    return value


def numeric_fields(row, fields, convert=number):
    return {key: convert(row[key]) for key in fields}


def enum(value, allowed):
    if value not in allowed:
        raise ValueError('Unexpected enumerated field in the runtime archive')
    return value


def config_fields(config):
    board = config['map']
    return {
        **numeric_fields(config, ('players', 'fuelLimits', 'busyThreshold', 'jammedThreshold'), integer),
        'daySteps': [integer(step) for step in config['daySteps']],
        'daySeconds': [number(seconds) for seconds in config['daySeconds']],
        'agents': [integer(cell) for cell in config['agents']],
        'map': {**numeric_fields(board, ('width', 'height'), integer),
                'cells': [[integer(cell) for cell in row] for row in board['cells']]},
        'spots': [numeric_fields(spot, ('pos', 'brand', 'stocks'), integer) for spot in config['spots']],
    }


def observation_fields(day, opponent_ids):
    by_id = {integer(row['id']): row['agents'] for row in day['others']}
    if len(by_id) != len(day['others']) or by_id.keys() != set(opponent_ids):
        raise ValueError('The observed opponents do not match the archived roster')
    return {
        'day': integer(day['day']),
        'agents': [numeric_fields(row, ('kind', 'pos', 'fuel'), integer) for row in day['agents']],
        'traffics': [numeric_fields(row, ('pos', 'status'), integer) for row in day['traffics']],
        # The index replaces the source identity. Sorting by source ID preserves native iteration order.
        'opponent_rosters': [[numeric_fields(row, ('kind', 'pos'), integer) for row in by_id[team]]
                             for team in opponent_ids],
    }


def search_fields(report):
    alns = report['alns']
    search = {
        **numeric_fields(report, ('candidate_layouts_checked', 'optimizer_seconds')),
        'traffic_termination': enum(report['traffic_termination'], ('full_coverage',)),
        'layout_termination': enum(report.get('layout_termination'), (None, 'layout_limits')),
        'timing': numeric_fields(report['timing'], DAY_TIMING),
        'alns': {
            **numeric_fields(alns, ('iteration_limit_per_worker', 'iterations', 'cooling_iterations',
                                    'forecasts', 'validated_candidates', 'validation_attempts',
                                    'simulator_rejected', 'forecast_rejected', 'forecast_depth',
                                    'score_pool_size', 'terminal_pool_size', 'worker_incumbent_updates',
                                    'forecast_incumbent_updates'), integer),
            **numeric_fields(alns, ('seconds', 'worker_search_seconds', 'forecast_and_validation_seconds',
                                    'validation_seconds')),
            **{key: [integer(value) for value in alns[key]]
               for key in ('initial_score', 'objective', 'baseline_forecast', 'selected_forecast',
                           'worker_iterations')},
            'termination': enum(alns['termination'], ('forecast_limit', 'deadline',
                                                     'no_completed_baseline_forecast',
                                                     'candidate_pool_exhausted')),
            'worker_search': [
                {**numeric_fields(row, ('worker', 'iterations', 'seconds', 'incumbent_updates')),
                 'termination': enum(row['termination'], ('iteration_limit', 'deadline'))}
                for row in alns['worker_search']
            ],
        },
    }
    if 'lookahead' in report:
        lookahead = report['lookahead']
        search['lookahead'] = {
            **numeric_fields(lookahead, ('requested_depth', 'completed_depth', 'generated_candidates',
                                         'current_candidates', 'forecast_layouts_checked'), integer),
            'generation_termination': enum(lookahead['generation_termination'], ('deadline', 'layout_limits')),
            'termination': enum(lookahead['termination'], ('deadline', 'horizon_completed')),
        }
    return search


def report_fields(report, agent_count):
    slots = tuple(str(index) for index in range(agent_count))
    if tuple(row['id'] for row in report['end_agents']) != slots:
        raise ValueError('Local report agents must be ordered by their own roster slots')
    patrol_slots = [row['id'] for row in report['end_agents'] if row['role'] == 'patrol']
    return {
        'score': numeric_fields(report['score'], SCORE_FIELDS, integer),
        'day_types': [str(int(brand)) for brand in report['day_types']],
        'match_types_after_day': [str(int(brand)) for brand in report['match_types_after_day']],
        'end_agents': [{'id': slot, 'role': enum(row['role'], ROLES),
                        **numeric_fields(row, ('position', 'fuel'), integer)}
                       for slot, row in zip(slots, report['end_agents'], strict=True)],
        'fuel_spent': numeric_fields(report['fuel_spent'], patrol_slots, integer),
        'fuel_received': numeric_fields(report['fuel_received'], patrol_slots, integer),
        'refuels': [[integer(step), enum(patrol, slots), enum(tanker, slots), integer(cell)]
                    for step, patrol, tanker, cell in report['refuels']],
        'road_stay': {str(int(cell)): integer(stay) for cell, stay in report['road_stay'].items()},
    }


def server_fields(state, result, own_id, config):
    ranking, details = result['ranking'], result['detail']
    teams = state['teams']
    if (len(ranking) != config['players'] or set(ranking) != details.keys()
            or details.keys() != teams.keys() or len(ranking) != len(details)):
        raise ValueError('Configuration, finished state and standings disagree on the roster')
    own = teams[own_id]
    own_result = details[own_id]
    days = len(config['daySteps'])
    if (own['types_selected'] is not True or own['missed_selection'] is not False
            or own_result['missed_selection'] is not False or own['days_submitted'] != days
            or own_result['days_submitted'] != days or state['status'] != 'finished' or state['day'] != days):
        raise ValueError('The runtime does not cover a finished match with every own submission')
    by_slot = {int(agent['agent_id']): agent for agent in own['agents']}
    if (len(by_slot) != len(own['agents']) or by_slot.keys() != set(range(len(config['agents'])))):
        raise ValueError('The finished state has a different own roster')
    submission_counts = Counter(integer(row['days_submitted']) for row in details.values())
    if submission_counts != Counter(integer(row['days_submitted']) for row in teams.values()):
        raise ValueError('Finished state and standings disagree on submission counts')
    return {
        'participants': {'state_teams': len(teams), 'ranked_teams': len(ranking),
                         'submitted_at_least_once': len(teams) - submission_counts[0],
                         'never_submitted': submission_counts[0], 'submitted_every_day': submission_counts[days]},
        'result': {'rank': ranking.index(own_id) + 1,
                   **numeric_fields(own_result, ('distinct_types', 'cumulative_daily_types', 'total_servings',
                                                 'cumulative_response_time', 'days_submitted'))},
        'final_state': {
            'status': 'finished', 'day': days,
            'agents': [{'agent_id': str(slot), 'type': enum(row['type'], ROLES), 'cell': integer(row['cell']),
                        'fuel': None if row['fuel'] is None else integer(row['fuel'])}
                       for slot, row in sorted(by_slot.items())],
            'stock': {str(int(cell)): integer(stock) for cell, stock in own['stock'].items()},
            'distinct_types': [integer(brand) for brand in own['distinct_types']],
            'total_servings': integer(own['total_servings']),
            'road_condition': {str(int(cell)): integer(status) for cell, status in state['road_condition'].items()},
        },
    }


def sanitize(archive):
    raw = Path(archive).read_bytes()
    with ZipFile(BytesIO(raw)) as source:
        files = [member for member in source.infolist() if not member.is_dir()]
        names = [PurePosixPath(member.filename).name for member in files]
        if len(names) != len(set(names)):
            raise ValueError('Duplicate artifact basenames in the runtime archive')
        artifacts = {name: json.loads(source.read(member)) for name, member in zip(names, files, strict=True)}

    config = config_fields(artifacts['config.json'])
    days = list(range(len(config['daySteps'])))
    expected = {'config.json', 'checkpoint.json', 'state.json', 'result.json', 'daily-results.json',
                'roles.payload.json', 'roles.response.json', 'roles.timing.json'}
    expected.update(f'day-{day:03d}.{suffix}.json' for day in days
                    for suffix in ('input', 'payload', 'response', 'report'))
    if not days or artifacts.keys() != expected:
        raise ValueError('The runtime archive does not match the inspected artifact inventory')

    roles, role_response = artifacts['roles.payload.json'], artifacts['roles.response.json']
    own_id = role_response['team_id']
    server = server_fields(artifacts['state.json'], artifacts['result.json'], own_id, config)
    opponent_ids = sorted(int(team) for team in artifacts['state.json']['teams'] if team != own_id)
    checkpoint = artifacts['checkpoint.json']
    if (role_response['ok'] is not True or checkpoint['roles_sent'] is not True
            or checkpoint['submitted_days'] != days or checkpoint['pending'] is not None
            or checkpoint['unverified_road_days'] or checkpoint['startsAt'] != artifacts['config.json']['startsAt']):
        raise ValueError('Role acknowledgement or checkpoint is incomplete')
    submitted_roles = [enum(integer(kind), (0, 1)) for kind in roles['types']]
    record = []
    for day in days:
        stem = f'day-{day:03d}.'
        observation = observation_fields(artifacts[stem + 'input.json'], opponent_ids)
        payload, ack, report = (artifacts[stem + part + '.json'] for part in ('payload', 'response', 'report'))
        if ([observation['day'], payload['day'], ack['day'], report['day']] != [day, day, day, day + 1]
                or payload['game_id'] != roles['game_id'] or ack['ok'] is not True
                or report['valid_locally'] is not True or report['validated_by'] != 'cpp' or report.get('fallback')
                or [agent['kind'] for agent in observation['agents']] != submitted_roles):
            raise ValueError(f'Wire day {day} has inconsistent runtime evidence')
        record.append({'observation': observation, 'acknowledged': True,
                       'official_actions': [[integer(action) for action in row] for row in payload['actions']],
                       'local_report': report_fields(report, len(config['agents'])), 'search': search_fields(report)})

    server['daily_results'] = [numeric_fields(row, ('day', 'types'), integer)
                               for row in artifacts['daily-results.json']]
    if [row['day'] for row in server['daily_results']] != days:
        raise ValueError('Server replay summary does not cover every wire day')
    return {
        'schema_version': 1,
        'source': {'file': SOURCE, 'sha256': sha256(raw).hexdigest(), 'artifact_basenames': sorted(names)},
        'config': config,
        'roles': {'types': submitted_roles, 'acknowledged': True,
                  'timing': numeric_fields(artifacts['roles.timing.json'], ROLE_TIMING)},
        'checkpoint': {'submitted_days': days, 'roles_sent': True, 'unverified_road_days': [], 'pending': None},
        'server': server,
        'days': record,
    }


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, sort_keys=True, allow_nan=False) + '\n', encoding='utf-8')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('archive', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    write_json(args.output, sanitize(args.archive))


if __name__ == '__main__':
    main()

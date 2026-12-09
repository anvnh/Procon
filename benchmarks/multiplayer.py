"""Run isolated, simultaneous HEXUDON matches offline with the native arena."""

import argparse
from collections import Counter
from dataclasses import dataclass
from hashlib import sha256
from io import BytesIO
import json
import math
import os
from pathlib import Path
import platform
import random
import select
import shutil
import subprocess
import tarfile
import tempfile
from time import perf_counter

from benchmarks.multiplayer_metrics import (
    CONDITIONS, audit_day, competition_statistics, forecast_totals, planner_forecast,
    runtime_summary, score_tuple, summarize_forecasts,
)
from benchmarks.stage36 import FIXTURES, OPENAPI, connected, search_counts, terminate
from benchmarks.stability import load, policy, require_exact, signature
from hexudon.api import ACTIVE_ACTIONS, PRACTICE_ACTIONS, ROLES, APIContractError, validate_post_body
from hexudon.native_bridge import ROOT, binary_path, choose_official_roles, request_native
from hexudon.wire import normalize_official


ARENA_BINARY = ROOT / 'build' / 'hexudon_arena'
STAGE2 = '6f78977b5e5259316ca935b15fd2406e8a4ddfbd'
STAGE36 = '1042a821e5f26d46d2390dddf650b7a186b3ebf2'
FIXTURE_ROOT = ROOT / 'benchmarks' / 'fixtures'
PRACTICE = FIXTURE_ROOT / 'stage2-practice.json'
ARCHIVE = FIXTURE_ROOT / 'stage37b' / 'stage36-practice-actions.json'
STRESS = FIXTURE_ROOT / 'stage37b' / 'road-corridors.json'
MASTER_SEED = 42


@dataclass(frozen=True)
class Match:
    name: str
    fixture: Path
    policies: tuple
    groups: tuple = ()
    starts: str | list = 'fixture'
    roles: str | list = 'fixed'
    visibility: str = 'own'
    reverse_invocation: bool = False
    prediction_history: bool = False


@dataclass(frozen=True)
class Policy:
    identity: str
    binary: Path
    request: dict
    checkpoint: str | None = None


RECOVERY = 'recovery'
GREEDY = 'greedy'
MIXED = (RECOVERY, 'stage2', GREEDY, 'traffic', 'lookahead', GREEDY)
SWAPPED = (MIXED[1], MIXED[0], *MIXED[2:])
STRESS_STARTS = [[3, 29, 25, 27], [0, 8, 16, 24], [7, 15, 23, 31], [51, 58, 43, 35]]


def representative_matches():
    def synthetic(name, fixture, policies, groups=('D',), **options):
        return Match(name, FIXTURES / f'{fixture}.json', policies, groups, **options)

    return [
        Match('practice', PRACTICE, (RECOVERY,), ('A',)),
        *(Match(f'corridor-self-play-{n}', STRESS, (GREEDY,) * n, ('B', 'E')) for n in (4, 6, 8, 10)),
        synthetic('easy-recovery-self-play', 'easy-v12', (RECOVERY,) * 4, ('B', 'D')),
        synthetic('medium-mixed', 'medium-v12', MIXED, ('C', 'D'), starts='spread'),
        synthetic('medium-mixed-swap', 'medium-v12', SWAPPED, ('C',), starts='spread', reverse_invocation=True),
        synthetic('hard-v12', 'hard-v12', (RECOVERY,) + (GREEDY,) * 7),
        synthetic('very-hard-v12', 'very-hard-v12', (RECOVERY,) + (GREEDY,) * 9),
        synthetic('medium-v3-auto-visible', 'medium-v3', (RECOVERY,) + (GREEDY,) * 3,
                  ('D', 'automatic-roles'), roles='auto-visible'),
        synthetic('hard-v3', 'hard-v3', (RECOVERY,) + (GREEDY,) * 9),
        synthetic('medium-live-variant-auto-hidden', 'medium-v12-live-variant', (RECOVERY,) + (GREEDY,) * 5,
                  ('D', 'automatic-roles'), roles='auto-hidden'),
        Match('corridor-mixed', STRESS, (RECOVERY, GREEDY, GREEDY, 'lookahead'), ('E',),
              starts=STRESS_STARTS, visibility='positions'),
    ]


def make_stress_fixture():
    layout = ('01103010', '11113111', '03311130', '11111111',
              '03311130', '11113111', '01103010', '01000010')
    cells = [[int(cell) for cell in row] for row in layout]
    locations = [0, 3, 5, 7, 16, 23, 32, 39, 48, 51, 53, 55, 56, 58, 60, 63]
    config = {'startsAt': 0, 'map': {'width': 8, 'height': 8, 'cells': cells},
              'spots': [{'pos': cell, 'brand': index % 12, 'stocks': 2} for index, cell in enumerate(locations)],
              'agents': STRESS_STARTS[0], 'fuelLimits': 7, 'players': 4,
              'busyThreshold': 1, 'jammedThreshold': 4, 'daySteps': [8, 12, 10, 8, 16],
              'daySeconds': [30] * 5, 'agent_selection_time_limit': 30, 'is_practice': False}
    return {'case': 'road-corridors', 'source': 'synthetic hand-authored traffic stress', 'config': config}


def archive_reference():
    archive = load(ARCHIVE)
    checkpoint = load(ROOT / 'benchmarks' / 'stage36-results.json')['practice']['after']
    if (archive['score'] != checkpoint['score'] or archive['source_commit'] != STAGE36 or
        [signature(matrix) for matrix in archive['official_actions']] !=
            [day['actions_sha256'] for day in checkpoint['days']]):
        raise ValueError('The fixture differs from the published Stage 3.6 practice record')
    return archive


def file_name(path):
    absolute = path.resolve()
    return str(absolute.relative_to(ROOT) if absolute.is_relative_to(ROOT) else absolute)


def file_identity(path):
    return {'path': file_name(path), 'sha256': sha256(path.read_bytes()).hexdigest()}


def build_arena():
    subprocess.run(['sh', 'cpp/build.sh', '--arena', '--if-needed'], cwd=ROOT, check=True)
    return binary_path(ARENA_BINARY)


def build_stage2(output):
    archive = subprocess.check_output(['git', 'archive', STAGE2, 'cpp'], cwd=ROOT)
    with tempfile.TemporaryDirectory(prefix='hexudon-stage2-') as source:
        with tarfile.open(fileobj=BytesIO(archive)) as files:
            files.extractall(source, filter='data')
        subprocess.run(['sh', 'cpp/build.sh'], cwd=source, check=True)
        binary = output / 'stage2' / 'hexudon_solver'
        binary.parent.mkdir()
        shutil.copy2(Path(source) / 'build' / 'hexudon_solver', binary)
        return binary.resolve()


def policies_for(solver, arena, archived=None):
    stage2 = policy('A', profile='stage2')
    if archived:
        # The archived binary predates named traffic profiles.
        stage2.pop('traffic')
    lookahead = policy('A', profile='stage2', workers=1)
    lookahead['alns']['iterations'] = 0
    return {
        RECOVERY: Policy('Stage 3.6 Recovery configuration', solver, {'operation': 'plan', **policy('A')}),
        'stage2': Policy('Stage 2 ALNS checkpoint build' if archived else 'Stage 2 current-build profile emulation',
                         archived or solver, {'operation': 'plan', **stage2}, STAGE2 if archived else None),
        GREEDY: Policy('Greedy brand routing with stationary refuel cars', arena,
                       {'operation': 'greedy', 'seed': MASTER_SEED, 'trials': 6, 'seconds': 5}),
        'traffic': Policy('Stage 3.6 traffic profile', solver, {'operation': 'plan', **policy('A', profile='traffic')}),
        'lookahead': Policy('Stage 3.6 lookahead with ALNS disabled', solver, {'operation': 'plan', **lookahead}),
    }


def starting_assignments(game, count, mode):
    base = [agent['position'] for agent in game['agents']]
    if mode == 'fixture':
        return [base[:] for _ in range(count)], 'copied from the fixture for every team'
    if mode == 'spread':
        rng = random.Random(MASTER_SEED)
        plain = [cell for cell, terrain in enumerate(game['terrain']) if terrain == 'plain']
        return [base, *(rng.sample(plain, len(base)) for _ in range(count - 1))], 'fixture seat 1; seed-42 synthetic plain-cell starts'
    if not isinstance(mode, list) or len(mode) != count:
        raise ValueError('Provide one starting assignment per team, or use fixture or spread starts')
    return mode, 'synthetic positions supplied in the match specification'


class ArenaProcess:
    """Evaluator-only JSON-line session. Solver processes use request_native separately."""

    def __init__(self, binary):
        self.binary = binary

    def __enter__(self):
        self.process = subprocess.Popen([str(self.binary)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=subprocess.PIPE, text=True, encoding='utf-8')
        return self

    def __exit__(self, *_):
        try:
            self.process.stdin.close()
        except BrokenPipeError:
            pass
        try:
            self.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.process.kill()
            self.process.wait()
        self.process.stdout.close()
        self.process.stderr.close()

    def send(self, request):
        process = self.process
        try:
            process.stdin.write(json.dumps(request, allow_nan=False) + '\n')
            process.stdin.flush()
            if not select.select([process.stdout], [], [], 60)[0]:
                raise APIContractError('Native arena did not finish its evaluator request within 60 seconds')
            line = process.stdout.readline()
        except BrokenPipeError:
            line = ''
        if not line:
            process.wait(timeout=2)
            raise APIContractError(process.stderr.read(1000).strip() or 'Native arena stopped before replying')
        return json.loads(line)


def selected_seat(case, index, positions, game, config, solver, specification):
    mode = case.roles
    started = perf_counter()
    selection_seconds = None
    if mode in ('auto-hidden', 'auto-visible'):
        if config is None:
            raise ValueError('Automatic selection requires an official-format fixture config')
        role_input = ({'board_withheld': True, 'agents': [None] * len(positions)} if mode == 'auto-hidden'
                      else {**config, 'agents': positions})
        settings = policy('A')
        selection_seconds = settings['seconds']
        selection = choose_official_roles(role_input, seconds=selection_seconds, seed=MASTER_SEED,
                                          trials=settings['trials'], binary=solver, timeout=selection_seconds + 0.25)
    elif mode == 'fixed' or isinstance(mode, list):
        if isinstance(mode, list):
            types = mode
        elif config is None:
            types = [int(agent['role'] == 'refuel') for agent in game['agents']]
        else:
            types = [0] * (len(positions) - 1) + [1]
        selection = {'types': types, 'reason': 'fixed role vector'}
    else:
        raise ValueError(f'Unsupported role selection mode {mode!r}')
    elapsed = perf_counter() - started if selection_seconds is not None else None
    validate_post_body(specification, ROLES, {'game_id': case.name, 'types': selection['types']})
    return {'id': index, 'roles': selection['types'], 'positions': positions}, {
        **selection, 'mode': 'fixed' if isinstance(mode, list) else mode, 'subprocess_wall_seconds': elapsed,
        'effective_search_seconds': selection_seconds, 'offline_reference_window_seconds':
        config.get('agent_selection_time_limit') if config is not None else None}


def prepare_match(case, solver, specification):
    fixture = load(case.fixture)
    count = len(case.policies)
    config = None
    if 'config' in fixture:
        config = {**fixture['config'], 'players': count, 'is_practice': count == 1}
        game = normalize_official(config, binary=solver)
        windows = config['daySeconds']
        if len(windows) != game['days'] or any(type(value) is not int or value <= 0 for value in windows):
            raise ValueError('The official-format fixture must supply a positive response window for every day')
    else:
        game = {**fixture['game'], 'traffic_thresholds': {**fixture['game']['traffic_thresholds'], 'teams': count}}
        windows = [None] * game['days']
    positions, origin = starting_assignments(game, count, case.starts)
    seats, selections = [], {}
    for index, starts in enumerate(positions, 1):
        seat, roles = selected_seat(case, index, starts, game, config, solver, specification)
        seats.append(seat)
        selections[index] = roles
    return fixture, game, windows, seats, origin, selections


def invoke(game, planner, specification, endpoint, name, window=None, timeout_limit=None):
    settings = planner.request
    timeout = min(settings['seconds'] + 0.25, window or math.inf, timeout_limit or math.inf)
    started = perf_counter()
    report, failure = {}, None
    try:
        plan = request_native({**settings, 'game': game, 'seed_offset': game['day'] - 1},
                              binary=planner.binary, timeout=timeout)
    except APIContractError as error:
        elapsed = perf_counter() - started
        status = 'timeout' if isinstance(error.__cause__, subprocess.TimeoutExpired) else 'solver_error'
        submission, failure = {'status': status}, str(error)
    else:
        elapsed = perf_counter() - started
        raw_report = plan.get('report')
        if isinstance(raw_report, dict):
            report = raw_report
        matrix = plan.get('official_actions')
        if window is not None and elapsed > window:
            submission, failure = {'status': 'missed_deadline'}, 'Exceeded the offline reference window'
        elif matrix is None:
            submission, failure = {'status': 'missing_plan'}, 'Solver returned no action matrix'
        else:
            submission = {'status': 'submitted', 'official_actions': matrix}
            try:
                json.dumps(matrix, allow_nan=False)
            except ValueError as error:
                submission, failure = {'status': 'invalid_action'}, str(error)
            else:
                try:
                    validate_post_body(specification, endpoint, {'game_id': name, 'day': game['day'] - 1, 'actions': matrix})
                except APIContractError as error:
                    submission['status'], failure = 'invalid_action', str(error)

    telemetry_error = None
    try:
        termination, counts = terminate(report), search_counts(report)
        if (not isinstance(counts['alns_iterations_by_worker'], list) or
            any(type(value) is not int for value in counts['alns_iterations_by_worker'])):
            raise ValueError('Invalid ALNS worker iteration counts')
    except (AttributeError, KeyError, TypeError, ValueError) as error:
        termination, counts = terminate({}), search_counts({})
        telemetry_error = f'Invalid planner telemetry: {error}'
    prediction = report.get('traffic_prediction')
    if 'benchmark_forecast' in settings or isinstance(prediction, dict):
        submission['forecast_policy'] = 'reported'
        if submission['status'] == 'submitted' and isinstance(prediction, dict):
            submission['forecast'] = {**prediction, 'actions_sha256': signature(submission['official_actions'])}
    elif submission['status'] == 'submitted':
        submission['forecast_policy'] = 'archived_baseline_compatible'
    timing = {'process_status': submission['status'], 'failure': failure, 'subprocess_wall_seconds': elapsed,
              'effective_search_seconds': settings['seconds'], 'offline_reference_window_seconds': window,
              'subprocess_timeout_seconds': timeout, 'effective_seed': settings['seed'] + game['day'] - 1,
              'native_seconds': report.get('optimizer_seconds'), 'termination': termination,
              'search_counts': counts, 'telemetry_error': telemetry_error}
    if report.get('robust_search') is not None:
        timing['robust_search'] = report['robust_search']
    if 'solver_policy' in settings:
        decision = report.get('solver_policy', {})
        if submission['status'] == 'submitted' and decision.get('requested') != settings['solver_policy']:
            timing['telemetry_error'] = 'Native planner did not confirm the requested policy'
        timing['solver_policy'] = decision
        for key in ('hybrid_search', 'adaptive_search', 'lookahead', 'fallback'):
            if key in report:
                timing[key] = report[key]
    return submission, report, timing


def observations_with_history(state, previous):
    """Append only yesterday's local observations, before any current submissions."""
    current = {row['team_id']: row['game'] for row in state['observations']}
    result = {}
    for team, game in current.items():
        past = previous.get(team)
        enriched = dict(game)
        if past and past['day'] == game['day'] - 1:
            enriched['road_observation_history'] = {'day': past['day'], 'conditions': past['road_conditions']}
            if 'others' in past:
                enriched['opponent_history'] = {'day': past['day'], 'others': past['others']}
        result[team] = enriched
    return current, result


def collect_plans(state, order, planners, specification, endpoint, name, window, timeout_limit):
    games = {row['team_id']: row['game'] for row in state['observations']}
    submissions, reports, timings = {}, {}, {}
    for team in order:
        game = games[team]
        experiment = planners[team].request.get('benchmark_forecast')
        if experiment and experiment['predictor'] != 'P':
            game = {key: value for key, value in game.items() if key not in ('others', 'opponent_history')}
        submitted, reports[team], timings[team] = invoke(
            game, planners[team], specification, endpoint, name, window, timeout_limit)
        submissions[str(team)] = submitted
    return submissions, reports, timings


def team_day(row, planner, timing):
    checked = row.pop('checked')
    row.update({key: value for key, value in checked.items()
                if key not in ('optimizer_seconds', 'candidate_layouts_checked', 'solver')})
    row['planning'] = timing
    row['planner_report_error'] = timing['telemetry_error']
    row['planner_successor_forecast'] = None
    row['actions_sha256'] = signature(row['official_actions'])
    if row['status'] == 'accepted':
        try:
            require_exact(checked, planner, checked)
            row['planner_successor_forecast'] = planner_forecast(planner, checked)
        except (KeyError, TypeError, ValueError, IndexError) as error:
            row['planner_report_error'] = f'Planner report failed exact audit: {error}'
    return row


def coverage_part(numerator, denominator):
    return 100 * numerator / denominator if denominator else None


def append_standing_metrics(standings, days, seats, names, role_selections, spots):
    brands = len({spot['chain'] for spot in spots})
    for entry in standings:
        team = entry['team_id']
        seat = seats[team - 1]
        rows = [day['teams'][team - 1] for day in days]
        statuses = Counter(row['status'] for row in rows)
        replayed = [len(rows[-1]['match_types_after_day']), sum(row['score']['day_types'] for row in rows),
                    sum(row['score']['servings'] for row in rows)]
        if list(map(int, entry['score'])) != replayed:
            raise ValueError(f'Final standings disagree with the verified days for team {team}')
        patrols = seat['roles'].count(0)
        daily_ceiling = brands * len(days)
        serving_ceiling_per_day = sum(min(spot['stock'], patrols) for spot in spots)
        serving_ceiling = serving_ceiling_per_day * len(days)
        for row in rows:
            row['daily_type_coverage_percent'] = coverage_part(row['score']['day_types'], brands)
            row['serving_ceiling_utilization_percent'] = coverage_part(row['score']['servings'], serving_ceiling_per_day)
        entry.update({'policy': names[team - 1], 'start_positions': seat['positions'],
                      'role_selection': role_selections[team],
                      'ceilings': {'global_types': brands, 'daily_types': daily_ceiling, 'servings': serving_ceiling},
                      'daily_type_coverage_percent': coverage_part(entry['score'][1], daily_ceiling),
                      'serving_ceiling_utilization_percent': coverage_part(entry['score'][2], serving_ceiling),
                      'invalid_submission_count': statuses['invalid_action'],
                      'missed_deadline_count': statuses['missed_deadline'] + statuses['timeout'],
                      'fallback_count': len(rows) - statuses['accepted'], 'statuses': dict(statuses),
                      'valid': all(row['status'] == 'accepted' and not row['planner_report_error'] for row in rows),
                      'runtime': runtime_summary(rows)})


def run_match(case, planners, solver, arena, specification, timeout_limit=None, probe_successors=True):
    started = perf_counter()
    fixture, game, windows, seats, origins, roles = prepare_match(case, solver, specification)
    count = len(seats)
    endpoint = PRACTICE_ACTIONS if count == 1 else ACTIVE_ACTIONS
    order = [seat['id'] for seat in (reversed(seats) if case.reverse_invocation else seats)]
    team_policies = {team: planners[case.policies[team - 1]] for team in order}
    cells = [cell for cell, terrain in enumerate(game['terrain']) if terrain == 'road']
    days, traffic_days, aggregate_history = [], [], []
    previous_observations = {}
    with ArenaProcess(arena) as evaluator:
        state = evaluator.send({'operation': 'start', 'game': game, 'teams': seats, 'visibility': case.visibility,
                                'probe_successors': probe_successors})
        while state is not None:
            day = state['day']
            planning = state
            if case.prediction_history:
                previous_observations, games = observations_with_history(state, previous_observations)
                planning = {**state, 'observations': [{'team_id': team, 'game': game} for team, game in games.items()]}
            submissions, reports, timings = collect_plans(planning, order, team_policies, specification,
                                                          endpoint, case.name, windows[day - 1], timeout_limit)
            resolved = evaluator.send({'operation': 'resolve', 'day': day, 'submissions': submissions})
            aggregate_history = audit_day(state, resolved, cells, aggregate_history,
                                          {'players': count, 'busyThreshold': game['traffic_thresholds']['busy'],
                                           'jammedThreshold': game['traffic_thresholds']['jam']})
            rows = [team_day(row, reports[row['team_id']], timings[row['team_id']]) for row in resolved['teams']]
            forecasts = {row['team_id']: row for row in resolved['traffic']['teams']}
            for row in rows:
                traffic_row = forecasts[row['team_id']]
                forecast = traffic_row.get('planner_forecast')
                row['traffic_prediction_source'] = traffic_row.get('forecast_source', 'archived_baseline_compatible')
                if forecast is not None:
                    if forecast['actions_sha256'] != row['actions_sha256']:
                        raise ValueError(f"The forecast does not identify the accepted day {day} action matrix")
                    row['traffic_prediction'] = {
                        key: value for key, value in forecast.items() if key not in (
                            'roads', 'carry', 'fresh', 'own_current', 'carry_bounds', 'fresh_bounds', 'scenarios')}
                if case.prediction_history:
                    row['terminal_resources'] = {
                        'patrol_fuel': [agent['fuel'] for agent in row['end_agents'] if agent['role'] == 'patrol'],
                        'refuel_cars_displaced': sum(
                            before['position'] != after['position']
                            for before, after in zip(row['start_agents'], row['end_agents'], strict=True)
                            if after['role'] == 'refuel'),
                    }
            if days:
                for previous, current in zip(days[-1]['teams'], rows, strict=True):
                    previous['realized_successor_score'] = score_tuple(current)
            for row in rows:
                row['realized_successor_score'] = None
            days.append({'day': day, 'steps': resolved['steps'], 'teams': rows})
            traffic_days.append({'day': day, **resolved['traffic']})
            state, standings = resolved['next'], resolved['rankings']
    append_standing_metrics(standings, days, seats, case.policies, roles, game['spots'])
    traffic = {'match': case.name, 'teams': count, 'road_cells': cells, 'days': traffic_days}
    traffic['summary'] = summarize_forecasts(traffic, days)
    result = {'match': case.name, 'groups': case.groups, 'case': fixture.get('case', 'original-practice'),
              'fixture': file_identity(case.fixture), 'source': fixture.get('source', 'archived practice board'),
              'teams': count, 'fixture_participating_teams': fixture.get('config', {}).get('players', 1),
              'starting_assignments': origins, 'invocation_order': order, 'visibility': case.visibility,
              'agent_count': len(game['agents']), 'dimensions': [game['width'], game['height']],
              'day_steps': game['day_steps'], 'fuel_capacity': game['fuel_capacity'],
              'traffic_thresholds': game['traffic_thresholds'], 'stock_values': sorted({s['stock'] for s in game['spots']}),
              'rankings': standings, 'days': days, 'valid': all(entry['valid'] for entry in standings),
              'independently_replayed_team_days': len(days) * count,
              'runtime': {**runtime_summary([row for day in days for row in day['teams']]),
                          'arena_wall_seconds': perf_counter() - started}}
    if 'A' in case.groups:
        archive = archive_reference()
        actual = [day['teams'][0]['official_actions'] for day in days]
        matches = [a == b for a, b in zip(actual, archive['official_actions'], strict=True)]
        result['practice_baseline'] = {'expected_score': archive['score'], 'score_matches': standings[0]['score'] == archive['score'],
                                       'identical_archived_action_days': sum(matches), 'action_matches_by_day': matches}
        result['valid'] &= result['practice_baseline']['score_matches'] and all(matches)
    return result, traffic


def write_result(path, payload):
    temporary = path.with_suffix('.json.tmp')
    temporary.write_text(json.dumps(payload, separators=(',', ':'), allow_nan=False) + '\n', encoding='utf-8')
    temporary.replace(path)


def host_details():
    cpuinfo = Path('/proc/cpuinfo')
    model = platform.processor()
    if cpuinfo.is_file():
        model = next((line.split(':', 1)[1].strip() for line in cpuinfo.read_text().splitlines()
                      if line.startswith('model name')), model)
    return {'cpu': model, 'logical_cpus': os.cpu_count(),
            'allowed_logical_cpus': len(os.sched_getaffinity(0)) if hasattr(os, 'sched_getaffinity') else None,
            'platform': platform.platform(), 'python': platform.python_version(),
            'simultaneous_solver_processes': 1, 'cpu_contention_mode': 'sequential solver subprocesses'}


def traffic_by_team_count(matches):
    counts = {}
    for match in matches:
        matrix = counts.setdefault(str(match['teams']), [[0] * 3 for _ in range(3)])
        current = match['summary']['overall']['confusion_actual_rows_predicted_columns']
        for i in range(3):
            for j in range(3):
                matrix[i][j] += current[i][j]
    overall = [[sum(matrix[i][j] for matrix in counts.values()) for j in range(3)] for i in range(3)]
    return {'overall': forecast_totals(overall), 'by_team_count': {n: forecast_totals(m) for n, m in counts.items()}}


def select_matches(args, parser):
    if args.spec:
        try:
            cases = [Match(**{**row, 'fixture': args.spec.parent / row['fixture']}) for row in load(args.spec)]
        except (OSError, ValueError, TypeError, KeyError) as error:
            parser.error(f'Cannot read match specifications: {error}')
    else:
        cases = representative_matches()
        if args.matches:
            cases = [case for case in cases if case.name in args.matches]
    if not cases or len({case.name for case in cases}) != len(cases):
        parser.error('Specify at least one match and give each match a unique name')
    for case in cases:
        if not case.policies or any(name not in (RECOVERY, 'stage2', GREEDY, 'traffic', 'lookahead') for name in case.policies):
            parser.error(f'{case.name} has an empty or unsupported policy lineup')
    return cases


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument('--matches', nargs='+', choices=[case.name for case in representative_matches()])
    selection.add_argument('--spec', type=Path, help='JSON match specifications with paths relative to the spec file')
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--binary', type=Path, help='Solver executable override')
    parser.add_argument('--arena-binary', type=Path, help='Arena executable override')
    parser.add_argument('--stage2-emulation', action='store_true', help='Use the explicitly labeled current-build Stage 2 profile')
    parser.add_argument('--timeout-limit', type=float, help='Optional shorter subprocess watchdog in seconds for failure probes')
    args = parser.parse_args()
    if args.timeout_limit is not None and (not math.isfinite(args.timeout_limit) or args.timeout_limit <= 0):
        parser.error('--timeout-limit must be a positive finite duration')
    cases = select_matches(args, parser)
    args.output.mkdir(parents=True, exist_ok=True)
    result_path = args.output / 'multiplayer-results.json'
    traffic_path = args.output / 'multiplayer-traffic-diagnostics.json'
    if result_path.exists() or traffic_path.exists():
        parser.error('Use an output directory without existing multiplayer results')
    if not args.binary:
        subprocess.run(['sh', 'cpp/build.sh', '--if-needed'], cwd=ROOT, check=True)
    solver = binary_path(args.binary)
    arena = binary_path(args.arena_binary) if args.arena_binary else build_arena()
    archived, emulation_reason = None, None
    if any('stage2' in case.policies for case in cases):
        if args.stage2_emulation:
            emulation_reason = 'requested via --stage2-emulation'
        else:
            try:
                archived = build_stage2(args.output)
            except (OSError, subprocess.CalledProcessError, tarfile.TarError) as error:
                emulation_reason = f'Could not build the archived Stage 2 checkpoint: {error}'
                print(emulation_reason, flush=True)
    planners = policies_for(solver, arena, archived)
    specification = load(OPENAPI)
    revision = subprocess.run(['git', 'rev-parse', 'HEAD'], cwd=ROOT, text=True, capture_output=True, check=False)
    result = {'schema_version': 1, 'implementation_commit': revision.stdout.strip() or None, 'master_seed': MASTER_SEED,
              'host': host_details(), 'arena_executable': file_identity(arena), 'role_selector_executable': file_identity(solver),
              'stage2_emulation_reason': emulation_reason,
              'policies': {name: {'identity': p.identity, 'executable': file_identity(p.binary),
                                  'checkpoint': p.checkpoint, 'request': p.request}
                           for name, p in planners.items() if any(name in case.policies for case in cases)},
              'scheduled_matches': [case.name for case in cases], 'matches': [], 'benchmark_errors': [], 'complete': False}
    traffic = {'schema_version': 1, 'condition_codes': CONDITIONS, 'matches': []}
    started = perf_counter()
    for case in cases:
        try:
            match, diagnostics = run_match(case, planners, solver, arena, specification, args.timeout_limit)
        except (ValueError, KeyError, TypeError, OSError, APIContractError, subprocess.SubprocessError) as error:
            result['benchmark_errors'].append({'match': case.name, 'scheduled_policies': case.policies, 'error': str(error)})
            print(f'{case.name} benchmark error: {error}', flush=True)
        else:
            result['matches'].append(match)
            traffic['matches'].append(diagnostics)
            winners = [(entry['team_id'], entry['policy'], entry['score']) for entry in match['rankings'] if entry['rank'] == 1]
            print(f"{case.name} {case.groups} {winners} valid={match['valid']} "
                  f"{match['runtime']['arena_wall_seconds']:.3f}s", flush=True)
        result['competition_statistics'] = competition_statistics(result['matches'])
        result['arena_total_wall_seconds'] = perf_counter() - started
        traffic['forecast_summary'] = traffic_by_team_count(traffic['matches'])
        write_result(result_path, result)
        write_result(traffic_path, traffic)
    result['complete'] = True
    write_result(result_path, result)
    return int(bool(result['benchmark_errors']) or not all(match['valid'] for match in result['matches']))


if __name__ == '__main__':
    raise SystemExit(main())

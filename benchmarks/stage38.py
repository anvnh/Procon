"""Replay frozen observations and compare Stage 3.8 traffic policies offline."""

import argparse
from collections import Counter, defaultdict
from copy import deepcopy
from dataclasses import replace
from io import BytesIO
from pathlib import Path
import re
import resource
from statistics import mean
import subprocess
import tarfile
import tempfile
from time import perf_counter

from benchmarks.multiplayer import (
    ArenaProcess, FIXTURES, MASTER_SEED, Match, OPENAPI, PRACTICE, STRESS, STRESS_STARTS,
    build_arena, build_stage2, file_identity, host_details, invoke, observations_with_history, policies_for,
    run_match, write_result,
)
from benchmarks.multiplayer_metrics import CONDITIONS, ForecastMetrics, audit_day, competition_statistics
from benchmarks.stage36 import independent_check, road_conditions, search_counts, terminate
from benchmarks.stability import load, policy, signature
from hexudon.api import ACTIVE_ACTIONS, validate_post_body
from hexudon.native_bridge import ROOT, binary_path, request_native
from hexudon.wire import normalize_official


STAGE37B = '25518d353fb1a41aa64839fc71c5f57bab5235c4'
FROZEN_HASH = '997803846282bcc1854c80b8bb00deeaf313ee21e7a665fbd8f3c21207cdfec4'
ARCHIVED_MATCHES = ROOT / 'benchmarks' / 'multiplayer-results.json'
ARCHIVED_ROADS = ROOT / 'benchmarks' / 'multiplayer-traffic-diagnostics.json'
SETTINGS = policy('A')
MODELS = ('H0', 'H1', 'H2', 'H3', 'P')
ABLATION = {'H': ('H2', False), 'P': ('P', False), 'R': ('H2', True), 'PR': ('P', True)}
HOLDOUT = ROOT / 'benchmarks' / 'fixtures' / 'stage38'
HIGHLIGHTS = {
    ('corridor-self-play-4', 1, 1, 27), ('corridor-self-play-10', 1, 1, 27),
    ('corridor-self-play-10', 2, 1, 27), ('corridor-self-play-10', 4, 1, 27),
    ('easy-recovery-self-play', 1, 1, 64), ('easy-recovery-self-play', 2, 1, 59),
    ('hard-v3', 3, 1, 219), ('corridor-mixed', 1, 1, 31),
}
POOL_STATES = {
    'corridor-self-play-10': {1, 2},
    'corridor-mixed': {1, 3},
    'easy-recovery-self-play': {2},
    'medium-mixed': {4, 6},
    'medium-mixed-swap': {4},
    'very-hard-v12': {4},
    'hard-v3': {3},
}


def setup_frozen(evaluator, match, binary, visibility='positions'):
    fixture = load(ROOT / match['fixture']['path'])
    count = match['teams']
    if 'config' in fixture:
        config = {**fixture['config'], 'players': count}
        game = normalize_official(config, binary=binary)
    else:
        game = deepcopy(fixture['game'])
        game['traffic_thresholds']['teams'] = count
    seats = [{'id': row['team_id'], 'roles': row['role_selection']['types'], 'positions': row['start_positions']}
             for row in sorted(match['rankings'], key=lambda row: row['team_id'])]
    return evaluator.send({'operation': 'start', 'game': game, 'teams': seats, 'visibility': visibility,
                           'probe_successors': False})


def frozen_submissions(day):
    return {str(row['team_id']): {'status': 'submitted', 'official_actions': row['official_actions']}
            for row in day['teams']}


def oracle_config(game):
    traffic = game['traffic_thresholds']
    return {'players': traffic['teams'], 'busyThreshold': traffic['busy'], 'jammedThreshold': traffic['jam']}


def check_archive(resolved, recorded):
    fields = ('actual_condition', 'actual_next_condition', 'previous_day_occupancy',
              'preceding_two_day_occupancy', 'resolved_occupancy')
    for field in fields:
        if resolved['traffic'][field] != recorded[field]:
            raise ValueError(f"Archived transition differs on day {resolved['day']} in {field}")


def route_relevance(following):
    departures = Counter()
    relevance = {}
    for row in following['teams']:
        own = row['motion']['road_departures']
        departures.update(own)
        openings = {str(cell) for path in row['opening_bounds'].values()
                    for cell in path['shortest_opening_road_cells']}
        relevance[row['team_id']] = own, openings
    return departures, relevance


def greedy_successor(game, roads, arena):
    score = request_native({**SETTINGS, 'operation': 'greedy',
                            'game': {**game, 'road_conditions': roads}},
                           binary=arena, timeout=5.25)['report']
    return [len(score['match_types_after_day']), score['score']['day_types'], score['score']['servings']]


def fresh_symmetry(game, forecast, current):
    """An explicit off-policy control with candidate-dependent symmetry."""
    config = oracle_config(game)
    teams = config['players']
    roads, fresh = {}, {}
    for cell, carry in forecast['carry'].items():
        own = current.get(cell, 0)
        fresh[cell] = own * (teams - 1)
        volume = own + carry + fresh[cell]
        roads[cell] = ('jam' if volume >= config['jammedThreshold'] * teams else
                       'congested' if volume >= config['busyThreshold'] * teams else 'smooth')
    return {**forecast, 'predictor': 'symmetry-control', 'roads': roads, 'fresh': fresh}


def fixed_forecasts(binary, arena, models, successor_controls=True):
    archived = load(ARCHIVED_MATCHES)
    traffic_archive = load(ARCHIVED_ROADS)
    truth = {match['match']: match for match in traffic_archive['matches']}
    metrics = defaultdict(ForecastMetrics)
    timings = defaultdict(list)
    comparisons = defaultdict(Counter)
    highlights = []
    resolved_team_days = 0
    started = perf_counter()
    for match in archived['matches']:
        name, teams = match['match'], match['teams']
        recorded = truth[name]
        cells = [str(cell) for cell in recorded['road_cells']]
        previous, aggregate = {}, []
        with ArenaProcess(arena) as evaluator:
            state = setup_frozen(evaluator, match, binary)
            for index, day in enumerate(match['days']):
                previous, games = observations_with_history(state, previous)
                matrices = frozen_submissions(day)
                forecasts = {}
                if index + 1 < len(match['days']):
                    for team, game in games.items():
                        matrix = matrices[str(team)]['official_actions']
                        forecasts[team] = request_native({
                            **SETTINGS, 'operation': 'traffic_forecast_probe', 'game': game,
                            'official_actions': matrix, 'predictors': models,
                        }, binary=binary, timeout=5.25)
                        if set(forecasts[team]) != set(models):
                            raise ValueError(f"Missing fixed-state forecast in {name}, day {day['day']}, team {team}")
                        if 'H2' in forecasts[team]:
                            history = forecasts[team]['H2']
                            forecasts[team]['symmetry-control'] = fresh_symmetry(game, history, history['own_current'])

                # Predictions above see only the frozen observation and their
                # own submitted matrix. Hidden matrices enter the evaluator here.
                resolved = evaluator.send({'operation': 'resolve', 'day': day['day'], 'submissions': matrices})
                aggregate = audit_day(state, resolved, recorded['road_cells'], aggregate, oracle_config(games[1]))
                state = resolved['next']
                original_day = recorded['days'][index]
                check_archive(resolved, original_day)
                resolved_team_days += teams
                if not forecasts:
                    continue

                actual = original_day['actual_next_condition']
                actual_roads = {cell: CONDITIONS[code] for cell, code in zip(cells, actual, strict=True)}
                departures, relevance = route_relevance(match['days'][index + 1])
                local_successors = {row['team_id']: row['game'] for row in state['observations']}
                for team, predictions in forecasts.items():
                    volume = original_day['teams'][team - 1]
                    current_truth = list(map(int, volume['opponent_occupancy']))
                    carry_truth = list(map(int, original_day['previous_day_occupancy']))
                    own, opening = relevance[team]
                    h0 = predictions.get('H0')
                    if h0 and [CONDITIONS.index(h0['roads'][cell]) for cell in cells] != volume['predicted_next_condition']:
                        raise ValueError(f"H0 differs from archived road forecasts in {name}, day {day['day']}, team {team}")
                    successor_scores = {}
                    if successor_controls:
                        archived_probe = day['teams'][team - 1]['successor_road_control']
                        if archived_probe and h0:
                            successor_scores[tuple(actual)] = archived_probe['actual_roads_score']
                            successor_scores[tuple(CONDITIONS.index(h0['roads'][cell]) for cell in cells)] = (
                                archived_probe['predicted_roads_score'])
                        elif tuple(actual) not in successor_scores:
                            successor_scores[tuple(actual)] = greedy_successor(local_successors[team], actual_roads, arena)
                    for model, forecast in predictions.items():
                        guesses = [CONDITIONS.index(forecast['roads'][cell]) for cell in cells]
                        scopes = ('overall', 'multiplayer' if teams > 1 else 'single_team', f'teams_{teams}')
                        for cell, actual_code, guess, carry, fresh in zip(
                                cells, actual, guesses, carry_truth, current_truth, strict=True):
                            for scope in scopes:
                                metrics[model, scope].record(actual_code, guess, own.get(cell, 0),
                                    departures[cell] >= 2, cell in opening, {
                                        'aggregate_carry': (carry, forecast['carry'][cell]),
                                        'fresh_opponent': (fresh, forecast['fresh'][cell]),
                                    })
                            if (name, day['day'], team, int(cell)) in HIGHLIGHTS:
                                highlights.append({
                                    'match': name, 'day': day['day'], 'team': team, 'road': int(cell), 'model': model,
                                    'bound_action_sha256': signature(matrices[str(team)]['official_actions']),
                                    'prediction': CONDITIONS[guess], 'actual': CONDITIONS[actual_code],
                                    'carry': [forecast['carry'][cell], carry], 'fresh': [forecast['fresh'][cell], fresh],
                                    'own_departures': own.get(cell, 0), 'opening_route': cell in opening,
                                })
                        if model != 'symmetry-control':
                            timings[model].append({key: forecast[key] for key in (
                                'initialization_seconds', 'opponent_seconds', 'telemetry_seconds')})
                        if successor_controls:
                            key = tuple(guesses)
                            if key not in successor_scores:
                                successor_scores[key] = greedy_successor(local_successors[team], forecast['roads'], arena)
                            predicted, observed = successor_scores[key], successor_scores[tuple(actual)]
                            result = comparisons[model]
                            result['matches'] += int(predicted == observed)
                            result['predicted_better'] += int(predicted > observed)
                            result['predicted_worse'] += int(predicted < observed)
                            result['absolute_daily_brand_error'] += abs(predicted[1] - observed[1])
        print(f'Fixed forecasts replayed {name} with {teams} teams', flush=True)
    return {
        'archive': {'matches': file_identity(ARCHIVED_MATCHES), 'traffic': file_identity(ARCHIVED_ROADS),
                    'validated_team_days': resolved_team_days},
        'solver': file_identity(binary), 'arena': file_identity(arena), 'host': host_details(),
        'scope': 'frozen actions and observations; evaluator truth enters after forecasting',
        'variants': {model: {scope: value.report() for (kind, scope), value in metrics.items() if kind == model}
                     for model in (*models, 'symmetry-control') if (model, 'overall') in metrics},
        'predictor_timings': {model: {
            'samples': len(rows),
            **{field: {'mean': mean(row[field] for row in rows), 'max': max(row[field] for row in rows)}
               for field in rows[0]},
        } for model, rows in timings.items()},
        'same_terminal_greedy_successor': dict(comparisons),
        'selected_roads': highlights, 'elapsed_seconds': perf_counter() - started,
    }


def frozen_solver(output, override=None):
    if override:
        solver = binary_path(override)
        if file_identity(solver)['sha256'] != FROZEN_HASH:
            raise ValueError('Frozen Recovery override differs from the published executable hash')
        return solver
    source = output / 'frozen-37b'
    source.mkdir()
    archive = subprocess.check_output(['git', 'archive', STAGE37B, 'cpp'], cwd=ROOT)
    with tarfile.open(fileobj=BytesIO(archive)) as files:
        files.extractall(source, filter='data')
    subprocess.run(['sh', 'cpp/build.sh'], cwd=source, check=True)
    return binary_path(source.resolve() / 'build' / 'hexudon_solver')


def strong_policies(binary, frozen, arena, stage2):
    if binary.samefile(frozen) or file_identity(binary)['sha256'] == file_identity(frozen)['sha256']:
        raise ValueError('Experimental and frozen Recovery executables must be distinct')
    policies = policies_for(frozen, arena, stage2)
    policies['B0'] = replace(policies.pop('recovery'), identity='Frozen Stage 3.7B Recovery', checkpoint=STAGE37B)
    for label, (model, robust) in ABLATION.items():
        policies[label] = replace(policies['B0'], identity=f'Stage 3.8 {label}', binary=binary, checkpoint=None,
                                  request={**policies['B0'].request,
                                           'benchmark_forecast': {'predictor': model, 'robust': robust}})
    return policies


def medium_pair(variant):
    fixture = FIXTURES / 'medium-v12.json'
    policies = variant, 'B0', 'stage2', 'traffic', 'lookahead', 'greedy'
    return [
        Match(f'medium-{variant}-first', fixture, policies, ('medium-pair',), starts='spread',
              visibility='positions', prediction_history=True),
        Match(f'medium-{variant}-swap', fixture, (policies[1], policies[0], *policies[2:]),
              ('medium-pair',), starts='spread', visibility='positions',
              reverse_invocation=True, prediction_history=True),
    ]


def competitive_schedule(phase, qualifier):
    def corridor(variant, teams, visibility):
        rivals = ('B0', 'traffic', 'lookahead') if teams == 4 else (
            'B0', 'traffic', 'stage2', 'lookahead', *('greedy',) * 5)
        starts = (STRESS_STARTS * 3)[:teams]
        return Match(f'corridor-{teams}-{visibility}-{variant}', STRESS, (variant, *rivals), ('corridor',),
                     starts=starts, visibility=visibility, prediction_history=True)

    if phase == 'focus':
        return [
            *(corridor(variant, 4, 'positions') for variant in ABLATION),
            corridor('H', 4, 'own'), corridor('P', 4, 'own'),
            corridor('P', 10, 'positions'), corridor('H', 10, 'own'),
            *(case for variant in ABLATION for case in medium_pair(variant)),
        ]

    def organizer(name, teams, other_policies, visibility='positions'):
        rivals = ('B0', *other_policies)
        return Match(f'{name}-{qualifier}', FIXTURES / f'{name}.json',
                     (qualifier, *rivals, *('greedy',) * (teams - 1 - len(rivals))),
                     ('qualification',), visibility=visibility, prediction_history=True)

    def held_out(name, reverse=False):
        path = HOLDOUT / f'{name}.json'
        starts = load(path)['starting_assignments']
        heads = ('B0', qualifier) if reverse else (qualifier, 'B0')
        tail = ('traffic', 'lookahead', 'stage2', 'greedy')[:len(starts) - 2]
        return Match(f'{name}-{qualifier}'+ ('-swap' if reverse else ''), path, (*heads, *tail),
                     ('held-out',), starts=starts, visibility='positions',
                     reverse_invocation=reverse, prediction_history=True)

    return [
        Match('practice-stage38', PRACTICE, (qualifier,), ('A',), prediction_history=True),
        organizer('very-hard-v12', 10, ('traffic',)),
        organizer('hard-v3', 10, ('stage2',)),
        organizer('easy-v12', 4, ('stage2', 'traffic')), *medium_pair(qualifier),
        organizer('hard-v12', 8, ('stage2',)), organizer('medium-v3', 4, ('lookahead',), 'own'),
        organizer('medium-v12-live-variant', 6, ('traffic', 'lookahead')),
        *(held_out(name, reverse) for name in ('forked-bridges', 'staggered-ridge') for reverse in (False, True)),
    ]


def competitive_forecast_summary(traffic, match):
    estimates = defaultdict(ForecastMetrics)
    availability = defaultdict(Counter)
    policies = {row['team_id']: row['policy'] for row in match['rankings']}
    cells = list(map(str, traffic['road_cells']))
    for index, day in enumerate(traffic['days'][:-1]):
        departures, relevance = route_relevance(match['days'][index + 1])
        for row in day['teams']:
            team = row['team_id']
            label = policies[team]
            availability[label][row['forecast_source']] += 1
            forecast = row['planner_forecast']
            own, opening = relevance[team]
            plans = [(f'{label}.baseline_same_actions', row['baseline_next_condition'], None)]
            if row['predicted_next_condition'] is not None:
                plans.append((label, row['predicted_next_condition'], forecast))
            if forecast:
                for name, scenario in forecast.get('scenarios', {}).items():
                    adjusted = {str(r['cell']): r for r in scenario['adjustments']}
                    plans.append((f'{label}.{name}', [CONDITIONS.index(scenario['roads'][cell]) for cell in cells],
                                  {key: {cell: adjusted.get(cell, {}).get(key, forecast[key][cell]) for cell in cells}
                                   for key in ('carry', 'fresh')}))
            for key, guess, telemetry in plans:
                for i, cell in enumerate(cells):
                    volume = None if telemetry is None else {
                        'aggregate_carry': (int(day['previous_day_occupancy'][i]), telemetry['carry'][cell]),
                        'fresh_opponent': (int(row['opponent_occupancy'][i]), telemetry['fresh'][cell]),
                    }
                    estimates[key].record(day['actual_next_condition'][i], guess[i], own.get(cell, 0),
                                          departures[cell] >= 2, cell in opening, volume)
    return {'forecasts': {key: value.report() for key, value in estimates.items()},
            'availability_by_policy_and_source': availability}


def comparison_summary(matches):
    direct, groups = defaultdict(Counter), defaultdict(lambda: defaultdict(Counter))
    paired = []
    for match in matches:
        rows = {row['policy']: row for row in match['rankings'] if row['policy'] != 'greedy'}
        baseline = rows.get('B0')
        for label in ABLATION.keys() & rows.keys():
            candidate = rows[label]
            for opponent in match['rankings']:
                if opponent['team_id'] == candidate['team_id']:
                    continue
                outcome = ('wins' if candidate['rank'] < opponent['rank'] else
                           'losses' if candidate['rank'] > opponent['rank'] else 'ties')
                groups[label]['weak' if opponent['policy'] == 'greedy' else 'strong'][outcome] += 1
                if opponent['policy'] == 'B0':
                    direct[label][outcome] += 1
            if baseline is not None:
                paired.append({'match': match['match'], 'teams': match['teams'], 'candidate': label,
                               'candidate_seat': candidate['team_id'], 'baseline_seat': baseline['team_id'],
                               'candidate_rank': candidate['rank'], 'baseline_rank': baseline['rank'],
                               'candidate_score': candidate['score'], 'baseline_score': baseline['score'],
                               'candidate_daily_coverage_percent': candidate['daily_type_coverage_percent'],
                               'baseline_daily_coverage_percent': baseline['daily_type_coverage_percent']})
    return {'direct_vs_frozen_recovery': direct, 'by_opponent_group': groups, 'matched_seats': paired}


def compact_match(match):
    return {**match, 'days': [
        {**day, 'teams': [
            {key: value for key, value in row.items() if key not in (
                'submitted_actions', 'official_actions', 'opening_bounds', 'fuel_received', 'fuel_spent',
                'refuels', 'road_stay', 'start_agents', 'day_types', 'match_types_after_day')}
            for row in day['teams']]}
        for day in match['days']]}


def competitive(phase, output, binary, frozen, arena, stage2, qualifier, only=None):
    policies = strong_policies(binary, frozen, arena, stage2)
    spec = load(OPENAPI)
    cases = competitive_schedule(phase, qualifier)
    if only:
        cases = [case for case in cases if case.name in only]
        if len(cases) != len(set(only)):
            raise ValueError('Unknown match selection')
    payload = {
        'schema_version': 1, 'phase': phase, 'complete': False, 'master_seed': MASTER_SEED,
        'host': host_details(), 'arena': file_identity(arena), 'qualifier': qualifier if phase == 'qualify' else None,
        'policies': {name: {'identity': item.identity, 'binary': file_identity(item.binary),
                            'checkpoint': item.checkpoint, 'request': item.request}
                     for name, item in policies.items() if any(name in case.policies for case in cases)},
        'scheduled_matches': [case.name for case in cases], 'matches': [], 'benchmark_errors': [],
    }
    raw = output / 'replays'
    raw.mkdir()
    payload['peak_child_rss_before_matches_kib'] = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    started = perf_counter()
    for case in cases:
        try:
            match, traffic = run_match(case, policies, frozen, arena, spec)
        except (ValueError, KeyError, OSError, RuntimeError) as error:
            payload['benchmark_errors'].append({'match': case.name, 'error': str(error)})
            print(f'{case.name} benchmark error {error}', flush=True)
        else:
            write_result(raw / f'{case.name}.json', {'match': match, 'traffic': traffic})
            payload['matches'].append({**compact_match(match),
                                       'reported_forecasts': competitive_forecast_summary(traffic, match)})
            print(case.name, [(row['policy'], row['score'], row['rank'])
                              for row in match['rankings'] if row['policy'] != 'greedy'],
                  f"valid={match['valid']} {match['runtime']['arena_wall_seconds']:.3f}s", flush=True)
        payload['elapsed_seconds'] = perf_counter() - started
        write_result(output / f'stage38-{phase}.json', payload)
    payload['complete'] = True
    payload['competition_statistics'] = competition_statistics(payload['matches'])
    payload['comparison'] = comparison_summary(payload['matches'])
    payload['peak_child_rss_kib'] = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss
    write_result(output / f'stage38-{phase}.json', payload)
    return int(bool(payload['benchmark_errors']) or not all(match['valid'] for match in payload['matches']))


def build_pool(game, archived_matrix, policies, spec, name):
    pool = [archived_matrix]
    sources = ['archived_matrix']
    for source in ('traffic', 'stage2', 'lookahead', 'greedy'):
        submission, _, _ = invoke(game, policies[source], spec, ACTIVE_ACTIONS, name)
        if submission['status'] != 'submitted':
            raise ValueError(f'Could not generate shared finalist from {source}')
        matrix = submission['official_actions']
        if matrix not in pool:
            pool.append(matrix)
            sources.append(source)
    return pool, sources


def rank_frozen_pool(game, pool, policies, binary, inject=False):
    responses = {}
    for variant in ('B0', *ABLATION):
        model, robust = ABLATION.get(variant, ('H0', False))
        visible = game if model == 'P' else {key: value for key, value in game.items()
                                              if key not in ('others', 'opponent_history')}
        request = {
            **policies[variant].request, 'operation': 'traffic_finalist_probe', 'game': visible,
            'candidate_pool': pool, 'seed_offset': game['day'] - 1,
            'benchmark_forecast': {'predictor': model, 'robust': robust},
        }
        begun = perf_counter()
        response = request_native(request, binary=binary, timeout=5.25)
        response['wall_seconds'] = perf_counter() - begun
        response['selected_index'] = pool.index(response['official_actions'])
        responses[variant] = response
        if inject and robust and response['robust_search']['considered'] >= 2:
            interrupted = request_native({**request, 'interrupt_scenarios_after': 1},
                                         binary=binary, timeout=5.25)
            fault = interrupted['robust_search']
            if (fault['termination'] != 'injected_interruption' or fault['interrupted'] != 1 or
                interrupted['official_actions'] != pool[interrupted['point_index']]):
                raise ValueError('Interrupted robust evaluation displaced its incumbent')
            response['fault_control'] = {**fault, 'actions_sha256': signature(interrupted['official_actions'])}
    return responses


def actual_pool_scores(game, pool, truth_day, team, binary, arena):
    rows = []
    opponents = truth_day['teams'][team - 1]['opponent_occupancy']
    cells = sorted(game['road_conditions'], key=int)
    carry = dict(zip(cells, map(int, truth_day['previous_day_occupancy']), strict=True))
    other = dict(zip(cells, map(int, opponents), strict=True))
    for matrix in pool:
        checked = request_native({'operation': 'simulate_official', 'game': game, 'official_actions': matrix},
                                 binary=binary, timeout=5.25)
        independent_check(game, matrix, checked)
        roads = road_conditions(cells, [carry, other, checked['road_stay']], oracle_config(game))
        board = {key: value for key, value in game.items()
                 if key not in ('others', 'opponent_history', 'road_observation_history')}
        successor = {**board, 'day': game['day'] + 1, 'steps': game['day_steps'][game['day']],
                     'agents': checked['end_agents'], 'seen_global': checked['match_types_after_day'],
                     'road_conditions': roads, 'road_history': [checked['road_stay'], *game['road_history'][:1]]}
        actual = greedy_successor(successor, roads, arena)
        rows.append({'exact_road_conditions': roads,
                     'achieved_two_day_score_under_actual_roads': [
                         actual[0], actual[1] + checked['score']['day_types'], actual[2] + checked['score']['servings']],
                     'actual_successor_score': actual})
    return rows


def paired(binary, frozen, arena, archived):
    trials = []
    archived_matches = load(ARCHIVED_MATCHES)
    road_archive = {match['match']: match for match in load(ARCHIVED_ROADS)['matches']}
    policies = strong_policies(binary, frozen, arena, archived)
    spec = load(OPENAPI)
    counts = defaultdict(Counter)
    fault_recorded = False
    started = perf_counter()
    for match in archived_matches['matches']:
        name = match['match']
        states = POOL_STATES.get(name)
        if not states:
            continue
        previous = {}
        recorded = road_archive[name]
        with ArenaProcess(arena) as evaluator:
            state = setup_frozen(evaluator, match, frozen)
            for day in match['days'][:max(states)]:
                number = day['day']
                previous, games = observations_with_history(state, previous)
                matrices = frozen_submissions(day)
                if number in states:
                    team = 2 if name == 'medium-mixed-swap' else 1
                    local = games[team]
                    pool, sources = build_pool(local, matrices[str(team)]['official_actions'], policies, spec, name)
                    ranked = rank_frozen_pool(local, pool, policies, binary, inject=not fault_recorded)
                    fault_recorded |= any('fault_control' in row for row in ranked.values())
                resolved = evaluator.send({'operation': 'resolve', 'day': number, 'submissions': matrices})
                archived_truth = recorded['days'][number - 1]
                check_archive(resolved, archived_truth)
                state = resolved['next']
                if number not in states:
                    continue

                actual = actual_pool_scores(local, pool, archived_truth, team, binary, arena)
                objective = 'achieved_two_day_score_under_actual_roads'
                reference = actual[ranked['B0']['selected_index']][objective]
                for name_variant, row in ranked.items():
                    index = row['selected_index']
                    observed = actual[index][objective]
                    row['actual_two_day_score'] = observed
                    counts[name_variant]['different_choice'] += int(index != ranked['B0']['selected_index'])
                    outcome = 'wins' if observed > reference else 'losses' if observed < reference else 'ties'
                    counts[name_variant][outcome] += 1
                trials.append({'match': name, 'day': number, 'team': team,
                               'observation_sha256': signature(local), 'pool_sha256': signature(pool),
                               'same_budget': SETTINGS, 'pool_sources': sources,
                               'pool': pool, 'picks': ranked, 'actual_counterfactuals': actual})
                print(f'Fixed candidate pool {name} day {number} size {len(pool)}', flush=True)
    if not fault_recorded:
        raise ValueError('The benchmark did not interrupt a robust scenario evaluation')
    return {'states': trials, 'relative_to_B0': counts, 'elapsed_seconds': perf_counter() - started,
            'solver': file_identity(binary), 'frozen': file_identity(frozen), 'stage2': file_identity(archived),
            'actual_successor_policy': 'Greedy replan on exact next roads with frozen opponent actions'}


def deadline_probes(binary, arena):
    archived = load(ARCHIVED_MATCHES)
    match = next(item for item in archived['matches'] if item['match'] == 'very-hard-v12')
    with ArenaProcess(arena) as evaluator:
        game = setup_frozen(evaluator, match, binary)['observations'][0]['game']
    probes = []
    spec = load(OPENAPI)
    for reference in load(ROOT / 'benchmarks' / 'stage36-results.json')['short_deadline_probes']:
        seconds = reference['effective_search_seconds']
        started = perf_counter()
        plan = request_native({**SETTINGS, 'operation': 'plan', 'game': game, 'seconds': seconds,
                               'benchmark_forecast': {'predictor': 'P', 'robust': True}},
                              binary=binary, timeout=seconds + 0.25)
        elapsed = perf_counter() - started
        matrix = plan['official_actions']
        validate_post_body(spec, ACTIVE_ACTIONS, {'game_id': 'deadline-probe', 'day': 0, 'actions': matrix})
        independent_check(game, matrix, plan['report'])
        report = plan['report']
        probes.append({'seconds': seconds, 'valid': True, 'wall_seconds': elapsed,
                       'score': report['score'], 'termination': terminate(report),
                       'native_seconds': report['optimizer_seconds'], 'search_counts': search_counts(report),
                       'robust_search': report.get('robust_search'),
                       'forecast_reported': 'traffic_prediction' in report, 'actions_sha256': signature(matrix)})
    return probes


def publish_phase(phase):
    """Keep ranking and daily decision metrics; the phase command writes full replays."""
    compact = {key: value for key, value in phase.items() if key != 'matches'}
    compact['matches'] = []
    for match in phase['matches']:
        row = {key: value for key, value in match.items() if key not in ('days', 'reported_forecasts')}
        row['reported_forecasts'] = match['reported_forecasts']['availability_by_policy_and_source']
        row['days'] = []
        seats = {record['team_id']: record['policy'] for record in match['rankings']}
        for day in match['days']:
            teams = []
            for record in day['teams']:
                if seats[record['team_id']] == 'greedy':
                    continue
                compact_team = {key: record[key] for key in (
                    'team_id', 'status', 'fallback', 'actions_sha256', 'score', 'missing_brands',
                    'daily_type_coverage_percent', 'planner_successor_forecast', 'realized_successor_score',
                    'terminal_resources', 'actual_next_early_refueling', 'planning') if key in record}
                compact_team['route_exposure'] = {key: record['motion'][key] for key in (
                    'road_stay_by_condition', 'additional_movement_steps_vs_smooth',
                    'additional_movement_steps_vs_forecast_on_same_path')}
                if 'traffic_prediction' in record:
                    compact_team['traffic_prediction'] = record['traffic_prediction']
                teams.append(compact_team)
            row['days'].append({'day': day['day'], 'steps': day['steps'], 'teams': teams})
        compact['matches'].append(row)
    return compact


def validation_summary(baseline, qualification, scripted, test_log):
    tests = re.search(r'Ran (\d+) tests?', test_log)
    if not tests or not re.search(r'^OK\s*$', test_log, flags=re.MULTILINE):
        raise ValueError('Validation requires a passing unittest discovery log')
    practice = {entry['match']: entry['practice_baseline']
                for entry in [*baseline['matches'], *qualification['matches']] if 'practice_baseline' in entry}
    cases = [{key: match[key] for key in ('case', 'valid', 'score', 'max_daily_subprocess_seconds', 'days')}
             for match in scripted['matches']]
    for case in cases:
        case['validated_days'] = len(case.pop('days'))
    return {
        'tests_passed': int(tests[1]),
        'scripted_cases': cases,
        'scripted_validated_days': sum(case['validated_days'] for case in cases),
        'practice': practice,
        'qualification': {
            'valid': qualification['complete'] and not qualification['benchmark_errors']
                     and all(match['valid'] for match in qualification['matches']),
            'teams_days': sum(match['independently_replayed_team_days'] for match in qualification['matches']),
            'invalid_submissions': sum(row['invalid_submission_count'] for match in qualification['matches']
                                       for row in match['rankings']),
            'missed_deadlines': sum(row['missed_deadline_count'] for match in qualification['matches']
                                    for row in match['rankings']),
            'fallbacks': sum(row['fallback_count'] for match in qualification['matches']
                             for row in match['rankings']),
        },
    }


def create_summaries(evidence, output, implementation_commit, baseline_path=None):
    baseline_dir = baseline_path or evidence / 'baseline'
    baseline = load(baseline_dir / 'multiplayer-results.json')
    baseline_traffic = load(baseline_dir / 'multiplayer-traffic-diagnostics.json')
    fixed = load(evidence / 'fixed' / 'stage38-fixed.json')
    paired_results = load(evidence / 'paired' / 'stage38-paired.json')
    phases = {phase: load(evidence / phase / f'stage38-{phase}.json') for phase in ('focus', 'qualify')}
    scripted = load(evidence / 'scripted' / 'summary.json')
    probes = load(evidence / 'deadlines' / 'stage38-deadlines.json')['deadline_probes']
    validation = validation_summary(baseline, phases['qualify'], scripted, (evidence / 'tests.log').read_text())
    write_result(output / 'stage38-forecast-diagnostics.json', {
        'schema_version': 1, 'implementation_commit': implementation_commit,
        'published_and_regenerated_baseline': {'archive': load(ARCHIVED_ROADS)['forecast_summary'],
                                               'fresh_runs': baseline_traffic['forecast_summary']},
        'fixed_observations': fixed,
        'competitive_predictions': {
            phase: {match['match']: match['reported_forecasts'] for match in result['matches']}
            for phase, result in phases.items()},
    })
    states = [
        {**{key: row[key] for key in ('match', 'day', 'team', 'observation_sha256', 'pool_sha256', 'pool_sources')},
         'pool_action_hashes': [signature(matrix) for matrix in row['pool']],
         'picks': {label: {key: pick[key] for key in (
             'point_index', 'selected_index', 'wall_seconds', 'actual_two_day_score', 'point_scores',
             'robust_search', 'fault_control') if key in pick} for label, pick in row['picks'].items()},
         'counterfactual_scores': [r['achieved_two_day_score_under_actual_roads'] for r in row['actual_counterfactuals']]}
        for row in paired_results['states']
    ]
    write_result(output / 'stage38-results.json', {
        'schema_version': 1, 'implementation_commit': implementation_commit,
        'frozen_stage37b': baseline['policies']['recovery']['executable'],
        'frozen_reproduction': {'arena_wall_seconds': baseline['arena_total_wall_seconds'],
                                'matches': len(baseline['matches']),
                                'team_days': sum(row['independently_replayed_team_days'] for row in baseline['matches']),
                                'valid': baseline['complete'] and all(row['valid'] for row in baseline['matches'])},
        'validation': validation, 'deadline_probes': probes,
        'fixed_pools': {**paired_results, 'states': states},
        'phases': {phase: publish_phase(result) for phase, result in phases.items()},
    })


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('fixed', 'paired', 'focus', 'qualify', 'deadlines', 'summaries'))
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--binary', type=Path)
    parser.add_argument('--arena-binary', type=Path)
    parser.add_argument('--predictors', nargs='+', choices=MODELS, default=MODELS)
    parser.add_argument('--no-successor-controls', action='store_true')
    parser.add_argument('--frozen', type=Path, help='Published Recovery executable override')
    parser.add_argument('--stage2-binary', type=Path)
    parser.add_argument('--qualifier', choices=ABLATION, default='P')
    parser.add_argument('--matches', nargs='+')
    parser.add_argument('--evidence', type=Path)
    parser.add_argument('--baseline-evidence', type=Path)
    parser.add_argument('--implementation-commit')
    args = parser.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    if args.phase == 'summaries':
        if not args.evidence or not args.implementation_commit:
            parser.error('summaries requires --evidence and --implementation-commit')
        create_summaries(args.evidence, args.output, args.implementation_commit, args.baseline_evidence)
        return 0
    binary = binary_path(args.binary)
    arena = binary_path(args.arena_binary) if args.arena_binary else build_arena()
    if args.phase == 'fixed':
        payload = fixed_forecasts(binary, arena, args.predictors, not args.no_successor_controls)
        write_result(args.output / 'stage38-fixed.json', payload)
        return 0
    if args.phase == 'deadlines':
        write_result(args.output / 'stage38-deadlines.json', {'deadline_probes': deadline_probes(binary, arena)})
        return 0
    frozen = frozen_solver(args.output, args.frozen)
    archived = binary_path(args.stage2_binary) if args.stage2_binary else build_stage2(args.output)
    if args.stage2_binary and file_identity(archived)['sha256'] != (
            load(ARCHIVED_MATCHES)['policies']['stage2']['executable']['sha256']):
        raise ValueError('Stage 2 override differs from the published archived executable hash')
    if args.phase == 'paired':
        write_result(args.output / 'stage38-paired.json', paired(binary, frozen, arena, archived))
        return 0
    return competitive(args.phase, args.output, binary, frozen, arena, archived, args.qualifier, args.matches)


if __name__ == '__main__':
    raise SystemExit(main())

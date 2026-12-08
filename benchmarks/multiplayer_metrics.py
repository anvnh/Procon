"""Independent arena replay checks and competitive benchmark summaries."""

from collections import Counter, defaultdict
from itertools import combinations
from statistics import mean

from benchmarks.stage36 import road_conditions
from benchmarks.traffic_diagnostics import trace


CONDITIONS = ('smooth', 'congested', 'jam')
DURATION = (1, 2, 4)


def audit_day(state, resolved, road_cells, history, config):
    """Verify every team's replay and the shared transition with the Fraction oracle."""
    cells = [str(cell) for cell in road_cells]
    current = (road_conditions(cells, history, config) if history else
               dict.fromkeys(cells, 'smooth'))
    observations = {row['team_id']: row['game'] for row in state['observations']}
    traffic = resolved['traffic']
    aggregate = Counter()
    own = {}

    def check(actual, expected, field):
        if actual != expected:
            raise ValueError(f"Arena audit diverged on day {state['day']} in {field}")

    for row in resolved['teams']:
        team = row['team_id']
        game = observations[team]
        checked = row['checked']
        check(game['road_conditions'], current, f'current roads for team {team}')
        replay, _, _ = trace(game, row['official_actions'])
        occupancy = Counter()
        for agent in replay['rows']:
            occupancy.update(agent['road_move_steps'])
            occupancy.update(agent['road_wait_steps'])
        check(dict(occupancy), checked['road_stay'], f'occupancy for team {team}')
        check(replay['types'], checked['day_types'], f'daily brands for team {team}')
        check(replay['global_types'], checked['match_types_after_day'], f'global brands for team {team}')
        check(len(set(replay['global_types']) - set(game['seen_global'])), checked['score']['new_match_types'],
              f'new global brands for team {team}')
        check(replay['servings'], checked['score']['servings'], f'servings for team {team}')
        check(replay['refuels'], checked['refuels'], f'refuels for team {team}')
        check([(a['end_position'], a['end_fuel']) for a in replay['rows']],
              [(a['position'], a['fuel']) for a in checked['end_agents']], f'terminal state for team {team}')
        for native, independent in (('fuel_spent', 'fuel_spent'), ('fuel_received', 'fuel_received')):
            check(checked[native], {a['id']: a[independent] for a in replay['rows'] if a['role'] == 'patrol'},
                  f'{native} for team {team}')
        for metric in ('movement_steps', 'waiting_steps'):
            check(row['motion'][metric], sum(a[metric] for a in replay['rows']), f'{metric} for team {team}')
        own[team] = occupancy
        aggregate.update(occupancy)

    def counts(counter):
        return [counter.get(cell, 0) for cell in cells]

    def codes(conditions):
        return [CONDITIONS.index(conditions[cell]) for cell in cells]

    check(traffic['actual_condition'], codes(current), 'observed traffic codes')
    check(list(map(int, traffic['previous_day_occupancy'])), counts(history[0] if history else {}),
          'previous-day aggregate occupancy')
    check(list(map(int, traffic['preceding_two_day_occupancy'])), counts(sum(history, Counter())),
          'preceding two-day aggregate occupancy')
    check(list(map(int, traffic['resolved_occupancy'])), counts(aggregate), 'resolved aggregate occupancy')
    for team_row in traffic['teams']:
        volume = own[team_row['team_id']]
        check(list(map(int, team_row['own_occupancy'])), counts(volume), 'own occupancy column')
        check(list(map(int, team_row['opponent_occupancy'])), counts(aggregate - volume), 'opponent occupancy column')
        forecast = team_row.get('planner_forecast')
        if forecast is not None:
            check(forecast['own_current'], dict(zip(cells, counts(volume), strict=True)), 'forecast own occupancy')
            expected = road_conditions(cells, [forecast['carry'], forecast['fresh'], volume], config)
            check(forecast['roads'], expected, 'prediction columns')
            check(team_row['predicted_next_condition'], codes(expected), 'reported traffic codes')
    following = [aggregate, *history[:1]]
    next_state = resolved['next']
    check(traffic['actual_next_condition'], codes(road_conditions(cells, following, config)) if next_state else None,
          'exact next road conditions')
    if next_state:
        for row in next_state['observations']:
            team = row['team_id']
            start = observations[team]
            check(row['game']['road_history'], [dict(own[team]), *start['road_history'][:1]],
                  f'own history for team {team}')
    return following


def score_tuple(row):
    return [len(row['match_types_after_day']), row['score']['day_types'], row['score']['servings']]


def planner_forecast(report, checked):
    """Translate a completed two-day forecast for the submitted action matrix."""
    if not report:
        return None
    robust = report.get('robust_search', {})
    if robust.get('changed_plan') and robust.get('selected_expected', {}).get('completed_depth') == 2:
        forecast = robust['selected_expected']
        objective = forecast['forecast_objective']
        return {'source': 'robust_expected', 'score': [objective[0], forecast['forecast_daily_types'][1],
                                                       objective[2] - checked['score']['servings']]}
    for source in ('traffic_search', 'lookahead'):
        forecast = report.get(source, {})
        if forecast.get('completed_depth') == 2:
            objective = forecast['forecast_objective']
            return {'source': source, 'score': [objective[0], forecast['forecast_daily_types'][1],
                                               objective[2] - checked['score']['servings']]}
    return None


def add_rate(counter, correct, weight=1):
    counter['samples'] += weight
    counter['correct'] += int(correct) * weight


def finish_rate(counter):
    n = counter['samples']
    return {'samples': n, 'correct': counter['correct'], 'accuracy': counter['correct'] / n if n else None}


def summarize_forecasts(traffic, days):
    cells = traffic['road_cells']
    confusion = [[0] * 3 for _ in range(3)]
    frequent, departure_weighted, missing_routes, important = Counter(), Counter(), Counter(), []
    exposure, controls, native, greedy_comparison, sources = (Counter() for _ in range(5))
    for index, (road_day, day) in enumerate(zip(traffic['days'], days, strict=True)):
        for team in day['teams']:
            exposure.update(dict(zip(CONDITIONS, team['motion']['road_stay_by_condition'], strict=True)))
            for field in ('additional_movement_steps_vs_smooth', 'additional_fuel_vs_smooth_on_same_path',
                          'additional_movement_steps_vs_forecast_on_same_path',
                          'additional_fuel_vs_forecast_on_same_path'):
                exposure[field] += team['motion'][field] or 0
        actual = road_day['actual_next_condition']
        if actual is None:
            continue
        following = {team['team_id']: team for team in days[index + 1]['teams']}
        resolved = {team['team_id']: team for team in day['teams']}
        departures = Counter()
        for row in following.values():
            departures.update(row['motion']['road_departures'])
        for row in road_day['teams']:
            team = row['team_id']
            next_row = following[team]
            own_departures = next_row['motion']['road_departures']
            relevant = {cell for path in next_row['opening_bounds'].values()
                        for cell in path['shortest_opening_road_cells']}
            prediction = row['predicted_next_condition']
            sources[row.get('forecast_source', 'archived_baseline_compatible')] += 1
            samples = () if prediction is None else zip(
                cells, actual, prediction, road_day['resolved_occupancy'], strict=True)
            for cell, true, guess, volume in samples:
                confusion[true][guess] += 1
                d = own_departures.get(str(cell), 0)
                if departures[str(cell)] >= 2:
                    add_rate(frequent, true == guess)
                if d:
                    add_rate(departure_weighted, true == guess, d)
                if cell in relevant:
                    add_rate(missing_routes, true == guess)
                if guess == 0 and true > 0 and (d or cell in relevant):
                    important.append({'team_id': team, 'forecast_from_day': day['day'], 'road_cell': cell,
                                      'actual_next_condition': CONDITIONS[true], 'resolved_occupancy': int(volume),
                                      'own_next_departures': d, 'on_missing_brand_opening_route': cell in relevant})
            probe = resolved[team]['successor_road_control']
            if probe is not None:
                predicted, observed = probe['predicted_roads_score'], probe['actual_roads_score']
                controls['actual_roads_better' if observed > predicted else
                         'actual_roads_worse' if observed < predicted else 'equal'] += 1
                controls['actual_minus_predicted_daily_brands'] += observed[1] - predicted[1]
                controls['actual_minus_predicted_servings'] += observed[2] - predicted[2]
                controls['actual_minus_predicted_fuel_spent'] += (
                    probe['actual_roads_fuel_spent'] - probe['predicted_roads_fuel_spent'])
                submitted_score = score_tuple(next_row)
                greedy_comparison['submitted_better' if submitted_score > observed else
                                  'submitted_worse' if submitted_score < observed else 'equal'] += 1
            forecast = resolved[team]['planner_successor_forecast']
            if forecast is not None:
                planned_score = forecast['score']
                actual_score = resolved[team]['realized_successor_score']
                native['samples'] += 1
                native['exact_score_matches'] += int(planned_score == actual_score)
                native['absolute_daily_brand_error'] += abs(planned_score[1] - actual_score[1])

    important.sort(key=lambda error: (-error['own_next_departures'],
                                      error['actual_next_condition'] != 'jam',
                                      -error['resolved_occupancy']))
    return {'overall': forecast_totals(confusion), 'frequently_traversed_roads': finish_rate(frequent),
            'own_departure_weighted': finish_rate(departure_weighted), 'missing_brand_opening_routes': finish_rate(missing_routes),
            'important_false_smooth': important[:12], 'realized_exposure': dict(exposure),
            'forecast_sources_by_team_day': dict(sources),
            'controlled_successor_comparison': dict(controls), 'planner_successor_comparison': dict(native),
            'realized_successor_vs_same_state_greedy': dict(greedy_comparison)}


def forecast_totals(confusion):
    samples = sum(map(sum, confusion))
    correct = sum(confusion[i][i] for i in range(3))
    class_metrics = {}
    for index, name in enumerate(CONDITIONS[1:], 1):
        support = sum(confusion[index])
        predicted = sum(row[index] for row in confusion)
        true_positive = confusion[index][index]
        class_metrics.update({
            f'{name}_support': support, f'{name}_predicted': predicted,
            f'{name}_recall': true_positive / support if support else None,
            f'{name}_precision': true_positive / predicted if predicted else None,
            f'{name}_f1': 2 * true_positive / (support + predicted) if support + predicted else None,
        })
    return {**finish_rate(Counter(samples=samples, correct=correct)),
            'confusion_actual_rows_predicted_columns': confusion,
            'smooth_to_congested': confusion[1][0], 'smooth_to_jammed': confusion[2][0],
            'congested_to_jammed': confusion[2][1], 'false_jam_predictions': confusion[0][2] + confusion[1][2],
            **class_metrics}


class ForecastMetrics:
    """Score forecasts after resolution. All category matrices use actual rows."""

    def __init__(self):
        self.confusion = [[0] * 3 for _ in CONDITIONS]
        self.frequent, self.departure, self.opening = Counter(), Counter(), Counter()
        self.duration, self.volume = Counter(), defaultdict(Counter)

    def record(self, actual, predicted, departures, frequent, opening, volumes=None):
        self.confusion[actual][predicted] += 1
        if frequent:
            add_rate(self.frequent, actual == predicted)
        if opening:
            add_rate(self.opening, actual == predicted)
        if departures:
            add_rate(self.departure, actual == predicted, departures)
            predicted_time = DURATION[predicted] * departures
            actual_time = DURATION[actual] * departures
            self.duration.update({'predicted_steps': predicted_time, 'actual_steps': actual_time,
                                  'underestimated_steps': max(0, actual_time - predicted_time),
                                  'overestimated_steps': max(0, predicted_time - actual_time)})
        for label, (truth, estimate) in (volumes or {}).items():
            error = estimate - truth
            counter = self.volume[label]
            counter['samples'] += 1
            counter['signed_error'] += error
            counter['absolute_error'] += abs(error)
            if truth:
                counter['nonzero_truth_samples'] += 1
                counter['nonzero_truth_absolute_error'] += abs(error)

    def report(self):
        result = forecast_totals(self.confusion)
        result.update({
            'frequently_traversed_roads': finish_rate(self.frequent),
            'own_departure_weighted': finish_rate(self.departure),
            'missing_brand_opening_routes': finish_rate(self.opening),
            'own_departure_duration': {
                **dict.fromkeys(('predicted_steps', 'actual_steps', 'underestimated_steps', 'overestimated_steps'), 0),
                **self.duration, 'departures': self.departure['samples'],
            },
            'occupancy_error': {
                label: {**counter, 'mean_absolute_error': counter['absolute_error'] / counter['samples'],
                        'nonzero_truth_mean_absolute_error': (
                            counter['nonzero_truth_absolute_error'] / counter['nonzero_truth_samples']
                            if counter['nonzero_truth_samples'] else None)}
                for label, counter in self.volume.items()
            },
        })
        return result


def runtime_summary(rows):
    seconds = [row['planning']['subprocess_wall_seconds'] for row in rows]
    reasons = defaultdict(Counter)
    for row in rows:
        for phase, value in row['planning']['termination'].items():
            if isinstance(value, list):
                reasons[phase].update(value)
            elif value:
                reasons[phase][value] += 1
    return {'plan_attempts': len(seconds), 'maximum_plan_seconds': max(seconds),
            'average_plan_seconds': mean(seconds), 'sum_plan_seconds': sum(seconds),
            'actual_alns_iterations': sum(sum(row['planning']['search_counts']['alns_iterations_by_worker'])
                                          for row in rows),
            'termination_counts': {phase: dict(counts) for phase, counts in reasons.items()}}


def competition_statistics(matches):
    policies = defaultdict(lambda: {'ranks': Counter(), 'head_to_head': defaultdict(Counter), 'top': Counter(),
                                    'eligible_top': Counter(), 'eligible_entries': Counter()})
    for match in matches:
        standings = match['rankings']
        if len(standings) < 2:
            continue
        for entry in standings:
            rank = entry['rank']
            policy = policies[entry['policy']]
            policy['ranks'][rank] += 1
            policy['top'].update(k for k in (1, 3, 5) if rank <= k)
            policy['eligible_entries'].update(k for k in (1, 3, 5) if len(standings) > k)
            policy['eligible_top'].update(k for k in (1, 3, 5) if len(standings) > k and rank <= k)
        for a, b in combinations(standings, 2):
            left = 'wins' if a['rank'] < b['rank'] else 'losses' if a['rank'] > b['rank'] else 'ties'
            right = {'wins': 'losses', 'losses': 'wins', 'ties': 'ties'}[left]
            policies[a['policy']]['head_to_head'][b['policy']][left] += 1
            policies[b['policy']]['head_to_head'][a['policy']][right] += 1
    return {name: {'team_entries': sum(stats['ranks'].values()), 'rank_distribution': stats['ranks'],
                   'first_place_frequency': stats['top'][1] / sum(stats['ranks'].values()),
                   'top_k_frequency': {k: stats['top'][k] / sum(stats['ranks'].values()) for k in (1, 3, 5)},
                   'top_k_frequency_when_meaningful': {
                       k: stats['eligible_top'][k] / stats['eligible_entries'][k] if stats['eligible_entries'][k] else None
                       for k in (1, 3, 5)},
                   'pairwise': {opponent: {outcome: counts[outcome] for outcome in ('wins', 'losses', 'ties')}
                                for opponent, counts in stats['head_to_head'].items()}}
            for name, stats in policies.items()}

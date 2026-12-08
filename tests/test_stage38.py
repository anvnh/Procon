"""Stage 3.8 observation, forecast, scenario and telemetry regressions."""

from copy import deepcopy
import unittest

from benchmarks.multiplayer import ArenaProcess, Policy, build_arena, invoke, observations_with_history
from benchmarks.multiplayer_metrics import CONDITIONS, audit_day
from benchmarks.stage36 import OPENAPI, independent_check, road_conditions
from benchmarks.stage38 import SETTINGS, oracle_config
from benchmarks.stability import load, signature
from hexudon.api import ACTIVE_ACTIONS
from hexudon.native_bridge import binary_path, request_native
from hexudon.wire import normalize_official
from test_multiplayer import seats_for, start, submit, tiny_game, wait
from test_rules import spot


def opponent(team, *agents):
    return {'id': team, 'agents': [{'pos': cell, 'kind': kind} for cell, kind in agents]}


def on_day(game, day, roads, history):
    return {**game, 'day': day, 'steps': game['day_steps'][day - 1],
            'road_conditions': roads, 'road_history': history}


def stationary(count):
    return [opponent(i, (56, 0), (63, 0), (1, 1)) for i in range(1, count + 1)]


def comparable(forecast):
    ignored = {'initialization_seconds', 'opponent_seconds', 'telemetry_seconds',
               'projection_seconds', 'projections'}
    return {key: value for key, value in forecast.items() if key not in ignored}


class ForecastTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.binary = binary_path()
        cls.arena = build_arena()
        cls.spec = load(OPENAPI)

    def forecast(self, game, models=('H0', 'H1', 'H2', 'H3', 'P'), actions=None, scenarios=False):
        return request_native({**SETTINGS, 'operation': 'traffic_forecast_probe', 'game': game,
                               'predictors': models, 'official_actions': wait(game) if actions is None else actions,
                               'scenario_snapshots': scenarios}, binary=self.binary, timeout=5.25)

    def test_single_team_exact_with_fresh_and_carry(self):
        game = tiny_game(1, steps=(6, 6, 6), busy=2, jam=4)
        game = on_day(game, 2, {'1': 'congested'}, [{'1': 3}])
        actions = [[2, 2, -2], [-6], [-6]]
        forecasts = self.forecast(game, actions=actions)
        for forecast in forecasts.values():
            self.assertEqual(forecast['carry'], {'1': 3})
            self.assertEqual(forecast['fresh'], {'1': 0})
            self.assertEqual(forecast['roads'], {'1': 'jam'})
            self.assertEqual(forecast['predictor'], 'H0')

    def test_day_two_integer_category_interval_boundaries(self):
        game = tiny_game(4, steps=(5, 9, 7, 6), busy=2, jam=4)
        for status, expected in {'smooth': [3, 7], 'congested': [8, 15], 'jam': [16, 48]}.items():
            with self.subTest(status=status):
                state = on_day(game, 2, {'1': status}, [{'1': 3}])
                forecast = self.forecast(state, ('H1', 'H2'))
                self.assertEqual(forecast['H2']['carry_bounds'], {'1': expected})
                self.assertEqual(forecast['H1']['carry'], forecast['H2']['carry'])

    def test_day_two_carry_uses_no_fictitious_day_zero(self):
        game = on_day(tiny_game(4, busy=2, jam=4), 2, {'1': 'congested'}, [{'1': 2}])
        result = self.forecast(game)
        self.assertEqual(result['H0']['carry']['1'], 8)
        self.assertEqual(result['H1']['carry']['1'], 11)
        self.assertEqual(result['H2']['carry']['1'], 11)
        self.assertEqual(result['H2']['fresh']['1'], 0)

    def test_previous_observed_smoothness_limits_expiring_occupancy(self):
        base = tiny_game(4, steps=(6, 12, 8, 9, 6, 8), busy=2, jam=4)
        game = on_day(base, 3, {'1': 'congested'}, [{'1': 1}, {'1': 1}])
        game['road_observation_history'] = {'day': 2, 'conditions': {'1': 'smooth'}}
        observed = self.forecast(game)
        self.assertEqual(observed['H0']['carry']['1'], 4)
        self.assertGreater(observed['H2']['carry']['1'], observed['H1']['carry']['1'])
        expired = on_day(base, 5, {'1': 'smooth'}, [{}, {}])
        self.assertEqual(self.forecast(expired, ('H2',))['H2']['carry']['1'], 0)

    def test_zero_and_equal_thresholds(self):
        for busy, jam, condition in ((0, 0, 'jam'), (0, 1, 'congested'), (3, 3, 'smooth')):
            game = tiny_game(4, busy=busy, jam=jam)
            for row in self.forecast(game).values():
                self.assertEqual(row['roads'], {'1': condition})

    def test_incompatible_category_and_history_fail_soft(self):
        game = on_day(tiny_game(2, steps=(2, 5, 6), busy=10, jam=10), 2, {'1': 'jam'}, [None])
        forecast = self.forecast(game, ('H2',))['H2']
        self.assertEqual(forecast['carry_bounds'], {'1': [0, 0]})
        self.assertEqual(forecast['carry'], {'1': 0})
        self.assertFalse(forecast['own_previous_occupancy_known'])

    def test_daily_opponent_carry_budget_excludes_unused_own_steps(self):
        cells = (1, 2, 3, 4)
        base = tiny_game(4, steps=(3, 8, 8), busy=1, jam=5, road_cells=cells)
        game = on_day(base, 2, {str(cell): 'jam' for cell in cells}, [{'1': 2}])
        forecast = self.forecast(game, ('H2',))['H2']
        self.assertLessEqual(sum(forecast['carry'].values()) - 2, 3 * 3 * 3)
        for cell in map(str, cells):
            known = game['road_history'][0].get(cell, 0)
            self.assertLessEqual(forecast['carry_bounds'][cell][1] - known, 3 * 3 * 3)

    def test_day_one_uses_stationary_tanker_demand_with_ten_teams(self):
        game = {**tiny_game(10, steps=(8, 12, 8), busy=1, jam=4), 'others': stationary(9)}
        result = self.forecast(game)
        self.assertEqual(result['H0']['roads'], {'1': 'smooth'})
        self.assertEqual(result['P']['roads'], {'1': 'jam'})
        self.assertEqual(result['P']['carry'], {'1': 0})
        self.assertGreaterEqual(result['P']['fresh']['1'], 40)
        self.assertLessEqual(result['P']['fresh']['1'], 9 * 8)
        self.assertEqual(result['P']['modeled_opponent_agents'], 27)

    def test_missing_empty_and_oversized_observations_fall_back_to_h2(self):
        base = tiny_game(4)
        cases = [(base, 'missing'), ({**base, 'others': []}, 'empty'),
                 ({**base, 'others': stationary(4)}, 'invalid_roster'),
                 ({**base, 'others': {'invalid': 1}}, 'invalid_roster')]
        for game, reason in cases:
            forecasts = self.forecast(game, ('P', 'H2'))
            self.assertEqual(forecasts['P']['opponent_observation'], reason)
            self.assertEqual(forecasts['P']['predictor'], 'H2')
            self.assertEqual(forecasts['P']['roads'], forecasts['H2']['roads'])
            self.assertEqual(forecasts['P']['fallback_reason'], 'no_usable_opponent_positions')

    def test_valid_partial_roster_does_not_change_authoritative_team_count(self):
        game = {**tiny_game(10, steps=(8, 12, 8), busy=1, jam=4), 'others': stationary(1)}
        forecast = self.forecast(game, ('P',))['P']
        self.assertEqual(forecast['opponent_observation'], 'partial')
        self.assertEqual(forecast['modeled_opponent_agents'], 3)
        self.assertGreater(forecast['fresh']['1'], 0)
        self.assertEqual(forecast['roads'], {'1': 'smooth'})

    def test_malformed_positions_roles_and_duplicates_leave_valid_entries(self):
        game = tiny_game(4)
        game['terrain'][30] = 'pond'
        game['others'] = [opponent(1, (-1, 0), (1, 1), (30, 0)),
                          opponent(1, (1, 1), (58, 2)), opponent(2, (64, 0), (62, 5))]
        forecast = self.forecast(game, ('P',))['P']
        self.assertEqual(forecast['opponent_observation'], 'invalid_entries')
        self.assertEqual(forecast['modeled_opponent_agents'], 1)
        self.assertGreater(forecast['fresh']['1'], 0)

    def test_normalizer_allowlists_positions_and_roles_even_without_fuel(self):
        from benchmarks.multiplayer import make_stress_fixture
        config = make_stress_fixture()['config']
        current = {'day': 0, 'agents': [{'pos': pos, 'kind': 1} for pos in config['agents']],
                   'others': [{'id': 21, 'agents': [{'pos': 1, 'kind': 0, 'unknown': 'extra'},
                                                   {'pos': 27, 'kind': 1, 'fuel': {'unused': 9}}]}]}
        game = normalize_official(config, current, binary=self.binary)
        self.assertEqual(game['others'], [opponent(21, (1, 0), (27, 1))])
        forecast = self.forecast(game, ('P',))['P']
        self.assertEqual(forecast['opponent_observation'], 'partial')
        self.assertEqual(forecast['modeled_opponent_agents'], 2)

    def test_patrol_departure_duration_counts_as_stay(self):
        game = {**tiny_game(2, steps=(8, 9), road_cells=(1, 2),
                            spots=[spot(3, 'A', 1)]), 'others': [opponent(1, (1, 0))]}
        result = self.forecast(game, ('P',))['P']
        self.assertGreater(result['fresh']['1'], 0)
        self.assertLess(sum(result['fresh'].values()), 8)
        self.assertEqual(result['fresh']['2'], 1)

    def test_displaced_tanker_has_lower_stay_point_and_keeps_upper_support(self):
        base = tiny_game(2, steps=(8, 12, 8), busy=1, jam=4)
        game = {**on_day(base, 2, {'1': 'smooth'}, [{}]), 'others': stationary(1)}
        same = self.forecast({**game, 'opponent_history': {'day': 1, 'others': stationary(1)}}, ('P',))['P']
        moved = self.forecast({**game, 'opponent_history': {
            'day': 1, 'others': [opponent(1, (56, 0), (63, 0), (2, 1))]}}, ('P',))['P']
        self.assertGreater(same['fresh']['1'], moved['fresh']['1'])
        self.assertGreater(moved['fresh_bounds']['1'][1], moved['fresh']['1'])

    def test_candidate_changes_only_own_fresh_volume(self):
        game = {**tiny_game(10, steps=(8, 12, 8), busy=1, jam=4), 'others': stationary(9)}
        a = self.forecast(game, ('P',))['P']
        b = self.forecast(game, ('P',), [[2, -6], [-8], [-8]])['P']
        for key in ('carry', 'fresh', 'carry_bounds', 'fresh_bounds'):
            self.assertEqual(a[key], b[key])
        self.assertNotEqual(a['own_current'], b['own_current'])
        self.assertNotEqual(a['action_fingerprint'], b['action_fingerprint'])

    def test_components_rebuild_category_and_do_not_double_count(self):
        game = {**on_day(tiny_game(4, road_cells=(1, 2)), 2,
                         {'1': 'congested', '2': 'smooth'}, [{'1': 3}]), 'others': stationary(3)}
        result = self.forecast(game, ('P',), [[2, 2, -2], [-6], [-6]])['P']
        expected = road_conditions(result['roads'], [result['carry'], result['fresh'], result['own_current']],
                                   oracle_config(game))
        self.assertEqual(result['roads'], expected)
        self.assertEqual(result['own_current'], {'1': 2, '2': 2})
        self.assertLessEqual(sum(result['fresh'].values()), 3 * 3 * game['steps'])

    def test_hidden_fields_and_future_snapshots_do_not_change_prediction(self):
        game = {**on_day(tiny_game(4), 3, {'1': 'congested'}, [{}]), 'others': stationary(3)}
        baseline = self.forecast(game, ('P',))['P']
        modified = deepcopy(game)
        modified.update(opponent_history={'day': 4, 'others': stationary(3)},
                        road_observation_history={'day': 4, 'conditions': {'1': 'jam'}},
                        exact_history=[999], opponent_actions={'1': [[2]]}, future_roads={'1': 'jam'})
        for team in modified['others']:
            for agent in team['agents']:
                agent['fuel'] = 10000
        future = self.forecast(modified, ('P',))['P']
        self.assertEqual(future['previous_opponent_observation'], 'invalid_history_day')
        self.assertEqual(future['previous_road_observation_count'], 0)
        for key in ('roads', 'carry', 'fresh'):
            self.assertEqual(future[key], baseline[key])

    def test_multi_day_projection_does_not_reuse_actual_opponent_positions(self):
        game = {**tiny_game(4, steps=(8, 8, 8), busy=1, jam=4), 'others': stationary(3)}
        result = request_native({**SETTINGS, 'operation': 'rollout', 'game': game,
                                 'benchmark_forecast': {'predictor': 'P', 'robust': False}},
                                binary=self.binary, timeout=16)
        first, second, _ = [row['traffic_prediction'] for row in result['daily_reports']]
        self.assertEqual(first['opponent_observation'], 'full')
        self.assertEqual(second['opponent_observation'], 'missing')
        self.assertEqual(second['fresh']['1'], first['fresh']['1'] // 2)
        self.assertEqual(second['carry']['1'], first['fresh']['1'] + first['own_current']['1'])

    def test_determinism_with_incomplete_confirmed_history_on_restart(self):
        game = on_day(tiny_game(6), 4, {'1': 'congested'}, [None, {'1': 3}])
        first = self.forecast(game)
        self.assertEqual({key: comparable(value) for key, value in first.items()},
                         {key: comparable(value) for key, value in self.forecast(game).items()})
        self.assertEqual(first['P']['predictor'], 'H2')
        self.assertFalse(first['P']['own_previous_occupancy_known'])

    def test_scenarios_are_ordered_budgeted_and_keep_current_roads_authoritative(self):
        base = tiny_game(4, steps=(8, 8, 8), busy=1, jam=4, road_cells=(1, 2, 3, 4, 5, 6, 7))
        game = {**base, 'others': stationary(3)}
        forecast = self.forecast(game, ('P',), scenarios=True)['P']
        comparisons = forecast['scenarios']
        self.assertGreater(sum(len(value['adjustments']) for value in comparisons.values()), 0)
        for name, branch in comparisons.items():
            fresh = dict(forecast['fresh'])
            carry = dict(forecast['carry'])
            self.assertLessEqual(len(branch['adjustments']), 6)
            for update in branch['adjustments']:
                cell = str(update['cell'])
                fresh[cell], carry[cell] = update['fresh'], update['carry']
            self.assertEqual(branch['roads'], road_conditions(
                fresh, [fresh, carry, forecast['own_current']], oracle_config(game)))
            self.assertLessEqual(sum(fresh.values()), 3 * 3 * base['steps'])
            for cell, code in branch['roads'].items():
                actual, point = CONDITIONS.index(code), CONDITIONS.index(forecast['roads'][cell])
                self.assertTrue(actual <= point if name == 'optimistic' else actual >= point)
        matrix = [[2, 2, -5], [-8], [-8]]
        for modified in (base, game):
            checked = request_native({'operation': 'simulate_official', 'game': modified, 'official_actions': matrix},
                                     binary=self.binary)
            self.assertEqual(checked['fuel_spent']['p'], 3)
            independent_check(modified, matrix, checked)

    def finalist_pool(self, interrupt=None):
        game = {**tiny_game(4, steps=(8, 10), busy=1, jam=4, spots=[spot(0, 'A', 1), spot(3, 'B', 1)]),
                'others': stationary(3)}
        pool = [[[2, 2, 2, -3], [-8], [-8]], [[2, 2, 2, 2, -1], [-8], [-8]],
                [[2, 2, 2, 5, -1], [-8], [-8]]]
        request = {**SETTINGS, 'operation': 'traffic_finalist_probe', 'game': game, 'candidate_pool': pool,
                   'benchmark_forecast': {'predictor': 'P', 'robust': True}}
        if interrupt is not None:
            request['interrupt_scenarios_after'] = interrupt
        return pool, request_native(request, binary=self.binary, timeout=5.25)

    def test_robust_compares_completed_equivalent_depth(self):
        pool, result = self.finalist_pool()
        self.assertIn(result['official_actions'], pool)
        robust = result['robust_search']
        self.assertGreaterEqual(robust['considered'], 2)
        self.assertEqual(robust['fully_evaluated'], robust['considered'])
        self.assertEqual(robust['selected_expected']['completed_depth'], 2)
        for branch in result['traffic_prediction']['scenarios'].values():
            self.assertEqual(branch['score']['completed_depth'], 2)

    def test_interrupted_robust_evaluation_keeps_validated_point_plan(self):
        pool, result = self.finalist_pool(interrupt=1)
        self.assertEqual(result['robust_search']['termination'], 'injected_interruption')
        self.assertEqual(result['robust_search']['interrupted'], 1)
        self.assertEqual(result['official_actions'], pool[result['point_index']])
        self.assertIsNone(result['traffic_prediction']['scenarios'])

    def test_short_absolute_deadline_returns_exact_valid_incumbent(self):
        game = {**tiny_game(10, steps=(8, 12, 8)), 'others': stationary(9)}
        response = request_native({**SETTINGS, 'operation': 'plan', 'game': game, 'seconds': 0.000001,
                                   'benchmark_forecast': {'predictor': 'P', 'robust': True}},
                                  binary=self.binary, timeout=0.25)
        independent_check(game, response['official_actions'], response['report'])
        self.assertTrue(response['report']['valid_locally'])
        self.assertNotIn('traffic_prediction', response['report'])

    def test_arena_uses_reported_predictor_and_exposes_baseline_separately(self):
        game = tiny_game(4, steps=(8, 12), busy=1, jam=4)
        seats = seats_for([[0, 7, 1]] * 4, [0, 0, 1])
        outcomes = {}
        for model in ('H0', 'P'):
            with ArenaProcess(self.arena) as evaluator:
                state = start(evaluator, game, seats, 'positions')
                visible = state['observations'][0]['game']
                warm = wait(visible)
                settings = {**SETTINGS, 'operation': 'refine', 'official_actions': warm, 'alns': {'iterations': 0},
                            'benchmark_forecast': {'predictor': model, 'robust': False}}
                submission, _, _ = invoke(visible, Policy(model, self.binary, settings),
                                           self.spec, ACTIVE_ACTIONS, 'test')
                self.assertEqual(submission['official_actions'], warm)
                resolved = evaluator.send({'operation': 'resolve', 'day': 1, 'submissions': {
                    '1': submission, **{str(team): submit(warm) for team in (2, 3, 4)}}})
                audit_day(state, resolved, [1], [], oracle_config(game))
                row = resolved['traffic']['teams'][0]
                self.assertEqual(row['baseline_next_condition'], [1])
                self.assertEqual(row['forecast_source'], 'planner')
                self.assertEqual(row['planner_forecast']['actions_sha256'], signature(warm))
                self.assertEqual(resolved['traffic']['actual_next_condition'], [2])
                outcomes[model] = row['predicted_next_condition']
        self.assertEqual(outcomes, {'H0': [1], 'P': [2]})

    def test_missing_or_wrong_action_identity_is_unavailable(self):
        game = tiny_game(2, steps=(8, 12))
        seats = seats_for([[0, 7, 1]] * 2, [0, 0, 1])
        for omit in (False, True):
            with ArenaProcess(self.arena) as evaluator:
                state = start(evaluator, game, seats, 'positions')
                visible = state['observations'][0]['game']
                matrix = wait(visible)
                forecast = self.forecast(visible, ('P',))['P']
                row = {**submit(matrix), 'forecast_policy': 'reported'}
                if not omit:
                    row['forecast'] = {**forecast, 'action_fingerprint': 'wrong-action'}
                resolved = evaluator.send({'operation': 'resolve', 'day': 1, 'submissions': {'1': row}})
                telemetry = resolved['traffic']['teams'][0]
                self.assertEqual(telemetry['forecast_source'], 'unavailable')
                self.assertIsNone(telemetry['predicted_next_condition'])
                self.assertIsNotNone(telemetry['baseline_next_condition'])
                self.assertEqual(resolved['teams'][0]['status'], 'accepted')

    def test_observation_history_stays_bounded_and_excludes_future_days(self):
        game = tiny_game(2, steps=(8, 12, 10))
        seats = seats_for([[0, 7, 1]] * 2, [0, 0, 1])
        with ArenaProcess(self.arena) as evaluator:
            state = start(evaluator, game, seats, 'positions')
            previous, _ = observations_with_history(state, {})
            next_state = evaluator.send({'operation': 'resolve', 'day': 1, 'submissions': {}})['next']
            _, following = observations_with_history(next_state, previous)
            self.assertEqual(following[1]['opponent_history']['day'], 1)
            self.assertEqual(following[1]['opponent_history']['others'], previous[1]['others'])
            _, out_of_order = observations_with_history(state, following)
            self.assertNotIn('opponent_history', out_of_order[1])


if __name__ == '__main__':
    unittest.main()

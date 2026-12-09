"""Coverage, legality and deadline regressions for the opt-in serving search."""

from copy import deepcopy
from time import perf_counter
import unittest

from benchmarks.stage37c import frozen_observations, load, replay_day
from benchmarks.stage37c_capture import FIXTURE
from benchmarks.stage39 import recorded_budgets, settings
from benchmarks.stability import require_exact
from hexudon.api import APIContractError
from hexudon.native_bridge import plan_day, request_native
from test_rules import agent, board, spot


def refill_fixture(fuel=8, days=1):
    game = board(steps=8, cap=8, agents=[agent('p', 0, fuel, 'patrol'), agent('q', 1, fuel, 'patrol'),
                                        agent('t', 63, -1, 'refuel')],
                 spots=[spot(1, 'A', 1), spot(2, 'A', 3)])
    game.update(days=days, day_steps=[8] * days)
    return game


def refine(game, matrix, seconds, flags):
    return request_native({**settings('B0', seconds), 'operation': 'serving_refine', 'game': game,
                           'official_actions': matrix, 'benchmark_search': flags}, timeout=seconds + 0.25)


class AdaptiveServingTests(unittest.TestCase):
    def verify_exact(self, game, plan):
        native, independent, _ = replay_day(game, plan['official_actions'])
        require_exact(game, native, plan['report'])
        require_exact(game, native, independent)
        return native

    def test_residual_stock_distinct_visits_and_saturated_spots(self):
        game = refill_fixture()
        plan = refine(game, [[2, 5, 2, -2], [-8], [-8]], 0.25, {'serving': True})
        checked = self.verify_exact(game, plan)
        details = plan['report']['adaptive_search']
        opening, closing = details['starting_stock'], details['remaining_stock']
        self.assertEqual(opening[0], {'cell': 1, 'stock': 1, 'distinct_patrol_visitors': 2,
                                      'served': 1, 'remaining_obtainable': 0, 'patrols_without_visit': 0})
        self.assertEqual(opening[1]['remaining_obtainable'], 2)
        self.assertEqual(closing[1]['distinct_patrol_visitors'], 2)
        self.assertEqual(checked['score'], {'day_types': 1, 'new_match_types': 1, 'servings': 3})
        self.assertEqual(details['termination'], 'serving_ceiling')
        self.assertEqual([row['score'][2] for row in details['incumbent_progression']], [1, 3])

    def test_fuel_feasibility_and_invalid_warm_plan(self):
        game = refill_fixture(fuel=1)
        plan = refine(game, [[2, -6], [-8], [-8]], 0.25, {'serving': True, 'endgame': True})
        checked = self.verify_exact(game, plan)
        self.assertEqual(checked['score']['servings'], 2)
        self.assertEqual(checked['day_types'], ['A'])
        self.assertEqual(checked['fuel_spent']['p'], 1)
        with self.assertRaises(APIContractError):
            refine(game, [[2, 2, -4], [-8], [-8]], 0.1, {'serving': True})

    def test_final_day_uses_servings_even_when_it_spends_terminal_fuel(self):
        game = refill_fixture()
        matrix = [[-8], [-8], [-8]]
        candidate = refine(game, matrix, 0.2, {'serving': True, 'endgame': True})
        checked = self.verify_exact(game, candidate)
        self.assertEqual(checked['score']['servings'], 3)
        self.assertLess(sum(row['fuel'] for row in checked['end_agents'] if row['role'] == 'patrol'), 16)
        self.assertEqual(candidate['report']['adaptive_search']['forecast_attempts'], 0)

    def test_two_patrols_restructure_their_routes_under_shared_stock(self):
        game = board(steps=6, cap=8, agents=[agent('p', 0, 8, 'patrol'), agent('q', 3, 8, 'patrol'),
                                            agent('t', 63, -1, 'refuel')],
                     spots=[spot(1, 'A', 2), spot(2, 'B', 2), spot(9, 'A', 2), spot(10, 'B', 2)])
        game.update(days=1, day_steps=[6])
        original = [[2, 2, -2], [5, 5, -2], [-6]]
        plan = refine(game, original, 0.25, {'serving': True, 'endgame': True})
        checked = self.verify_exact(game, plan)
        self.assertEqual(checked['day_types'], ['A', 'B'])
        self.assertEqual(checked['score']['servings'], 6)
        self.assertNotEqual(plan['official_actions'][0], original[0])
        self.assertNotEqual(plan['official_actions'][1], original[1])
        operators = plan['report']['adaptive_search']['operators']
        self.assertGreater(operators['coordinated']['attempts'], 0)
        self.assertEqual(sum(row['serving_gain'] for row in operators.values()), 2)

    def test_deadline_prefix_is_always_legal_and_keeps_coverage(self):
        fixture = load(FIXTURE)
        games = frozen_observations(fixture)
        for index, flags in ((5, {'serving': True, 'endgame': True}), (4, {'batches': True, 'serving': True})):
            game, record = games[index], fixture['days'][index]
            for seconds in (0.00001, 0.023, 0.12):
                with self.subTest(day=index + 1, seconds=seconds):
                    started = perf_counter()
                    plan = refine(game, record['official_actions'], seconds, flags)
                    self.assertLess(perf_counter() - started, seconds + 0.25)
                    checked = self.verify_exact(game, plan)
                    self.assertTrue(set(record['local_report']['day_types']) <= set(checked['day_types']))
                    progression = plan['report']['adaptive_search'].get('incumbent_progression', [])
                    self.assertEqual([row['score'] for row in progression], sorted(row['score'] for row in progression))

    def test_finalist_extension_retains_the_covered_incumbent_under_interruptions(self):
        game = refill_fixture(days=3)
        default = plan_day(game, lookahead=2, alns_iterations=400, alns_workers=4,
                           traffic_profile='recovery', seconds=0.2)
        extended = request_native({**settings('B0', 0.2), 'game': game,
                                   'benchmark_search': {'batches': True, 'finalists': True}})
        checked = self.verify_exact(game, extended)
        self.assertEqual(checked['day_types'], default['report']['day_types'])
        self.assertGreaterEqual(checked['score']['servings'], default['report']['score']['servings'])
        self.assertNotIn('adaptive_search', default['report'])
        for row in extended['report'].get('adaptive_search', {}).get('incumbent_progression', [])[1:]:
            self.assertEqual(row['completed_depth'], 2)

    def test_future_observations_do_not_enter_earlier_plans(self):
        fixture = load(FIXTURE)
        budgets = recorded_budgets(fixture)
        modified = deepcopy(fixture)
        modified['days'][-1]['observation']['traffics'][0]['status'] = 2
        modified['days'][-1]['official_actions'] = [[-88] for _ in range(7)]
        self.assertEqual(frozen_observations(fixture)[:-1], frozen_observations(modified)[:-1])
        self.assertEqual(len(budgets), 6)
        self.assertTrue(all(value < 30 for value in budgets))


if __name__ == '__main__':
    unittest.main()

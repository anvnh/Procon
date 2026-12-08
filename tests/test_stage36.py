import unittest
from collections import Counter

from benchmarks.stage36 import CASES, FIXTURES, connected, make_fixture, road_conditions
from benchmarks.stability import load, policy
from hexudon.api import APIContractError
from hexudon.native_bridge import choose_official_roles, plan_day, request_native, select_roles, simulate_official
from hexudon.wire import normalize_official, official_plan
from test_rules import agent, board, spot


class ConfigurationMatrixTests(unittest.TestCase):
    def test_fixture_matrix_uses_runtime_configuration(self):
        counts = set()
        for name, (settings, sample) in CASES.items():
            with self.subTest(case=name):
                fixture = load(FIXTURES / f'{name}.json')
                self.assertEqual(fixture, make_fixture(name))
                self.assertEqual(fixture['source'], 'synthetic')
                config = fixture['config']
                game = normalize_official(config)
                size, days, seconds, spots, brands, stock, agents, role_seconds = settings
                self.assertEqual((game['width'], game['height'], game['days']), (size, size, days))
                self.assertEqual((len(game['agents']), len(game['spots'])), (agents, spots))
                self.assertEqual(len({item['chain'] for item in game['spots']}), brands)
                self.assertEqual({item['stock'] for item in game['spots']}, {stock})
                self.assertEqual((min(game['day_steps']), max(game['day_steps'])), (size * 2, size * 8))
                self.assertEqual(set(config['daySeconds']), {seconds})
                self.assertEqual(config['agent_selection_time_limit'], role_seconds)
                self.assertEqual(game['fuel_capacity'], sample[0])
                self.assertEqual(game['traffic_thresholds'], dict(zip(('teams', 'busy', 'jam'), sample[1:4])))
                self.assertTrue(connected(game))
                self.assertEqual(set(game['terrain']), {'plain', 'road', 'mountain', 'pond'})
                counts.add(game['traffic_thresholds']['teams'])
        self.assertEqual(counts, {1, 4, 6, 8, 10})

    def test_official_players_and_thresholds_must_be_supplied(self):
        config = make_fixture('easy-v12')['config']
        for key in ('players', 'busyThreshold', 'jammedThreshold'):
            with self.subTest(key=key), self.assertRaises(APIContractError):
                normalize_official({k: value for k, value in config.items() if k != key})
        for invalid in (None, True, 0, '10'):
            with self.subTest(invalid=invalid), self.assertRaises(APIContractError):
                normalize_official({**config, 'players': invalid})
        # Player counts above the tournament round sizes are valid API inputs.
        self.assertEqual(normalize_official({**config, 'players': 61})['traffic_thresholds']['teams'], 61)


class SharedTrafficTests(unittest.TestCase):
    @staticmethod
    def traffic(game, matrix):
        return request_native({'operation': 'simulate_official', 'game': game,
                               'official_actions': matrix, 'traffic_details': True}, timeout=2)

    def test_exact_normalization_and_window_at_each_team_count(self):
        for teams in (1, 4, 6, 8, 10):
            with self.subTest(teams=teams):
                config = {'players': teams, 'busyThreshold': 2, 'jammedThreshold': 4}
                last_day = {'1': teams * 2 - 1, '2': teams * 2,
                            '3': teams * 4 - 1, '4': teams * 4}
                self.assertEqual(road_conditions(last_day, [last_day], config),
                                 {'1': 'smooth', '2': 'congested', '3': 'congested', '4': 'jam'})
                self.assertEqual(road_conditions(['1'], [{'1': 1}, last_day], config), {'1': 'congested'})
                self.assertEqual(road_conditions(['1'], [{}, {'1': 1}], config), {'1': 'smooth'})

                terrain = ['plain'] * 64
                terrain[1] = 'road'
                game = board(terrain=terrain, steps=5, agents=[agent('a', 1, 6, 'patrol')])
                game['traffic_thresholds'] = {'teams': teams, 'busy': 2, 'jam': 4}
                day_one = self.traffic(game, [[-5]])
                self.assertEqual(day_one['forecast_road_carry'], {'1': 0})
                self.assertEqual(day_one['forecast_next_road_conditions'], road_conditions(['1'], [{'1': 5}], config))

                game.update(day=2, agents=[agent('a', 0, 6, 'patrol')],
                            road_conditions={'1': 'jam'}, road_history=[{'1': 3}])
                day_two = self.traffic(game, [[-5]])
                self.assertEqual(day_two['forecast_road_carry'], {'1': 3 if teams == 1 else 4 * teams})
                game.update(day=3, road_history=[{'1': 3}, {'1': 1}])
                day_three = self.traffic(game, [[-5]])
                carry = 3 if teams == 1 else 3 + (4 * teams - 4 + 1) // 2
                self.assertEqual(day_three['forecast_road_carry'], {'1': carry})
                self.assertEqual(day_three['forecast_next_road_conditions'], road_conditions(['1'], [{'1': carry}], config))

    def test_day_traffic_is_fixed_and_refuels_do_not_add_steps(self):
        terrain = ['plain'] * 64
        terrain[1:3] = ['road', 'road']
        game = board(terrain=terrain, steps=8, agents=[agent('p', 1, 2, 'patrol'),
            agent('r', 1, -1, 'refuel'), agent('q', 2, 6, 'patrol'), agent('s', 3, 6, 'patrol')],
            road_conditions={'1': 'jam', '2': 'smooth'})
        game['day'] = 2
        game['traffic_thresholds'] = {'teams': 4, 'busy': 2, 'jam': 4}
        matrix = [[2, -4], [-8], [-8], [-6, 5]]
        result = self.traffic(game, matrix)
        self.assertEqual(result['refuels'], [[1, 'p', 'r', 1]])
        self.assertEqual(result['end_agents'][0]['fuel'], 4)
        self.assertEqual(result['road_stay_by_agent'], {'p': {'1': 4, '2': 4},
                         'r': {'1': 8}, 'q': {'2': 8}, 's': {}})
        self.assertEqual(result['road_stay'], {'1': 12, '2': 12})
        game['road_history'] = [{'1': 100, '2': 100}]
        self.assertEqual(self.traffic(game, matrix)['road_stay'], result['road_stay'])
        with self.assertRaises(APIContractError):
            official_plan(game, {'official_actions': [[2, -7], *matrix[1:]]}, 'synthetic')


class DuplicateBrandTests(unittest.TestCase):
    def test_increments_match_exact_stock_and_distinct_brand_totals(self):
        game = board(agents=[agent('a', 0, 6, 'patrol'), agent('b', 0, 6, 'patrol'),
            agent('c', 7, 6, 'patrol'), agent('d', 8, 6, 'patrol')],
            spots=[spot(1, 'A', 1), spot(6, 'A', 2), spot(9, 'B', 2), spot(63, 'B', 2)],
            steps=8, seen=['A', 'previous'])
        game.update(day=2, days=2)
        matrix = [[2, 5, 2, -2], [2, -6], [5, -6], [2, -6]]
        exact = simulate_official(game, matrix)
        self.assertEqual(exact['day_types'], ['A', 'B'])
        self.assertEqual(exact['score'], {'day_types': 2, 'new_match_types': 1, 'servings': 3})
        self.assertEqual(exact['match_types_after_day'], ['A', 'B', 'previous'])
        probe = request_native({**policy('A'), 'operation': 'alns_probe', 'game': game,
                                'alns': {'iterations': 60, 'workers': 2}, 'checkpoints': [10, 30, 60],
                                'official_actions': matrix}, timeout=5)
        self.assertEqual(probe['warm']['exact_objective'], [3, 2, 3])
        self.assertEqual(len(probe['workers']), 2)
        for worker in probe['workers']:
            self.assertEqual(len(worker['checkpoints']), 3)
            self.assertTrue(all(row['incremental_consistent'] for row in worker['checkpoints']))
        seeded = plan_day(game, seed=42, seconds=0.3)
        self.assertEqual(seeded['report']['score']['day_types'], 2)

    def test_recovery_can_use_the_reachable_alternate_spot(self):
        game = board(agents=[agent('p', 0, 4, 'patrol'), agent('r', 0, -1, 'refuel'),
                             agent('q', 7, 0, 'patrol')],
                     spots=[spot(1, 'A', 1), spot(63, 'B', 2), spot(9, 'B', 1)], steps=8, cap=4)
        game['days'] = 1
        matrix = [[2, -6], [-8], [-8]]
        refined = request_native({**policy('A'), 'operation': 'traffic_refine', 'game': game,
                                  'seconds': 0.5, 'official_actions': matrix}, timeout=2)
        self.assertEqual(refined['report']['day_types'], ['A', 'B'])
        self.assertEqual(simulate_official(game, refined['official_actions'])['score']['servings'], 2)
        self.assertEqual(refined['report']['score']['day_types'], 2)


class RoleAndFallbackTests(unittest.TestCase):
    def test_hidden_visible_and_deadline_role_counts(self):
        for count in (4, 5, 7):
            config = {'board_withheld': True, 'agents': list(range(count))}
            fallback = choose_official_roles(config, seed=42, seconds=0.000001)
            self.assertEqual(fallback['types'], [0] * (count - 1) + [1])
            manual = [1, 0, 1] + [0] * (count - 3)
            self.assertEqual(choose_official_roles(config, types=manual)['types'], manual)
            with self.assertRaises(APIContractError):
                choose_official_roles(config, types=manual[:-1])

            for capacity in (3, 2000):
                with self.subTest(agents=count, capacity=capacity):
                    game = board(agents=[agent(str(i), i * 8, capacity, 'unknown') for i in range(count)],
                                 spots=[spot(1, 'A', 1), spot(9, 'A', 2), spot(10, 'B', 1)], cap=capacity)
                    types, report = select_roles(game, seed=42, seconds=0.2)
                    self.assertEqual(len(types), count)
                    self.assertTrue(set(types) <= {0, 1})
                    candidates = Counter(len(row['tankers']) for row in report['candidates'])
                    self.assertIn(1, candidates)
                    if capacity == 3 and count >= 5:
                        self.assertIn(2, candidates)
                    if capacity == 2000:
                        self.assertIn(0, candidates)
                    expired, _ = select_roles(game, seed=42, seconds=0.000001)
                    self.assertEqual(len(expired), count)
                    self.assertTrue(set(expired) <= {0, 1})

    def test_routing_supports_no_tanker_two_tankers_and_no_patrol(self):
        for tankers in (0, 2, 7):
            capacity = 9
            game = board(agents=[agent(str(i), i, -1 if i < tankers else capacity,
                          'refuel' if i < tankers else 'patrol') for i in range(7)],
                         spots=[spot(8, 'A', 1), spot(11, 'A', 4), spot(17, 'B', 7)],
                         cap=capacity, steps=16)
            with self.subTest(tankers=tankers):
                plan = plan_day(game, seconds=0.1, seed=42, lookahead=2,
                                alns_iterations=40, alns_workers=4, traffic_profile='recovery')
                self.assertEqual(simulate_official(game, plan['official_actions'])['score'], plan['report']['score'])
                if tankers < 7:
                    self.assertEqual(plan['report']['score']['day_types'], 2)

    def test_expired_search_retains_full_duration_wait(self):
        game = board(spots=[spot(3, 'A', 1)], steps=16)
        plan = plan_day(game, seed=42, seconds=0.000001, lookahead=2, alns_iterations=400,
                        alns_workers=4, traffic_profile='recovery')
        self.assertEqual(plan['official_actions'], [[-16]] * len(game['agents']))
        self.assertEqual(official_plan(game, plan, 'synthetic')['actions'], plan['official_actions'])
        self.assertEqual(plan['report']['lookahead']['termination'], 'deadline')

    def test_fuel_totals_fit_large_server_capacities_and_refills(self):
        capacity = 2147483647
        game = board(cap=capacity, steps=6, agents=[agent('p', 0, 0, 'patrol'),
                     agent('q', 7, capacity, 'patrol'), agent('a', 0, -1, 'refuel'),
                     agent('b', 1, -1, 'refuel')])
        result = simulate_official(game, [[-1, 2, -3], [-6], [-6], [-6]])
        self.assertEqual(result['fuel_received']['p'], capacity + 1)
        self.assertEqual(result['end_agents'][0]['fuel'], capacity)
        unknown = [{**item, 'role': 'unknown'} for item in game['agents']]
        types, _ = select_roles({**game, 'agents': unknown}, seed=42, seconds=0.05)
        self.assertEqual(types, [0, 0, 0, 0])

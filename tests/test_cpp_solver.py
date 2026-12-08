"""Native integration tests; never contact a real server."""
from copy import deepcopy
import json
import os
from pathlib import Path
import random
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from hexudon.api import PRACTICE_ACTIONS, ROLES, APIContractError
from hexudon.config import Settings
from hexudon.native_bridge import (
    DEFAULT_BINARY, binary_path, plan_day, request_native,
    rollout, select_roles, simulate_official, prepare_game,
)
from hexudon.runner import MatchRunner

ROOT = Path(__file__).resolve().parent.parent


class BridgeFailureTests(unittest.TestCase):
    def test_missing_executable_is_actionable(self):
        with self.assertRaisesRegex(APIContractError, 'sh cpp/build.sh'):
            binary_path('/tmp/nonexistent-hexudon-test-binary')

    def test_solver_environment_and_cli_override(self):
        from hexudon.cli import live_settings, make_parser
        with patch.dict(os.environ, {'HEXUDON_SOLVER':'cpp',
                                     'HEXUDON_CPP_BINARY':'build/custom'}):
            settings=Settings.from_env()
        args=make_parser(settings).parse_args(
            ['run-api','--cpp-binary','build/override'])
        args.settings=settings
        self.assertEqual(live_settings(args).solver,'cpp')
        self.assertEqual(live_settings(args).cpp_binary,'build/override')

    def test_budget_defaults_and_overrides_reach_native_request(self):
        from hexudon.cli import live_settings, make_parser
        from hexudon.config import load_environment

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {}, clear=True):
            env = Path(tmp) / 'search.env'
            env.write_text('HEXUDON_SECONDS=5\nHEXUDON_SECONDS=20\n'
                           'HEXUDON_ALNS_ITERATIONS=400\nHEXUDON_TRAFFIC_PROFILE=recovery\n')
            load_environment(env)
            defaults = Settings.from_env()
            self.assertEqual((defaults.seconds, defaults.alns_iterations), (5, 400))
            os.environ['HEXUDON_SECONDS'] = '8'
            settings = Settings.from_env()
            self.assertEqual(settings.seconds, 8)
            args = make_parser(settings).parse_args(
                ['run-api', '--seconds', '10', '--alns-iterations', '800',
                 '--cpp-binary', 'build/hexudon_solver'])
            args.settings = settings
            effective = live_settings(args)
            with patch('hexudon.native_bridge.request_native',
                       return_value={'actions': {}, 'official_actions': [], 'report': {'score': {}}}) as native:
                plan_day({}, seconds=effective.seconds, trials=effective.trials,
                         seed=effective.seed, seed_offset=7, lookahead=effective.lookahead,
                         terminal_heuristic=effective.terminal_heuristic,
                         alns_iterations=effective.alns_iterations,
                         alns_workers=effective.alns_workers, traffic_profile=effective.traffic_profile,
                         binary=effective.cpp_binary)
            request = native.call_args.args[0]
            self.assertEqual((request['seconds'], request['trials'], request['seed'], request['seed_offset']),
                             (10, 6, 42, 7))
            self.assertEqual(request['alns'], {'iterations': 800, 'workers': 4})
            self.assertEqual(request['traffic'], {'profile': 'recovery'})
            self.assertEqual(native.call_args.kwargs['binary'], 'build/hexudon_solver')

    def test_timeout_and_invalid_output_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary=Path(tmp)/'solver'
            binary.write_text('placeholder')
            with patch('hexudon.native_bridge.subprocess.run',
                       side_effect=subprocess.TimeoutExpired('solver',.01)), \
                    self.assertRaisesRegex(APIContractError,'timeout'):
                request_native({},binary=binary,timeout=.01)
            for stdout,code in [('not json',0),('[]',0),('',2)]:
                with self.subTest(stdout=stdout,code=code), \
                        patch('hexudon.native_bridge.subprocess.run',
                              return_value=subprocess.CompletedProcess(
                                  [],code,stdout,'failed')), \
                        self.assertRaises(APIContractError):
                    request_native({},binary=binary,timeout=1)


@unittest.skipUnless(DEFAULT_BINARY.is_file(),'Build native solver: sh cpp/build.sh')
class NativeSolverTests(unittest.TestCase):
    def setUp(self):
        self.game=json.loads((ROOT/'examples/normalized_day1.json').read_text())

    def test_native_rejects_invalid_moves_and_insufficient_fuel(self):
        for command in ({'type':'move','to':63},
                        {'type':'wait','steps':self.game['steps']+1}):
            actions={a['id']:[] for a in self.game['agents']}
            actions[self.game['agents'][0]['id']]=[command]
            with self.assertRaises(APIContractError):
                request_native({'operation':'simulate','game':self.game,
                                'actions':actions},timeout=2)
        game=deepcopy(self.game)
        game['agents']=[{'id':'p','position':0,'fuel':0,'role':'patrol'}]
        with self.assertRaises(APIContractError):
            request_native({'operation':'simulate','game':game,
                            'actions':{'p':[{'type':'move','to':1}]}},timeout=2)

    def test_refuel_on_arrival_before_the_next_departure(self):
        game = deepcopy(self.game)
        game.update(terrain=['plain'] * 64, spots=[], fuel_capacity=6,
                    road_conditions={}, agents=[
                        {'id': 'p', 'position': 0, 'fuel': 1, 'role': 'patrol'},
                        {'id': 'r', 'position': 1, 'fuel': -1, 'role': 'refuel'},
                    ])
        for steps, patrol, expected_fuel in ((2, [2], 6), (4, [2, 2], 5)):
            with self.subTest(steps=steps):
                game['steps'] = steps
                result = simulate_official(game, [patrol, [-steps]])
                self.assertEqual(result['end_agents'][0]['fuel'], expected_fuel)
                self.assertEqual(result['refuels'], [[2, 'p', 'r', 1]])

    def test_refuel_preserves_fuel_committed_to_an_unfinished_move(self):
        game = deepcopy(self.game)
        terrain = ['plain'] * 64
        terrain[1] = 'mountain'
        game.update(terrain=terrain, spots=[], fuel_capacity=6, steps=5,
                    road_conditions={}, agents=[
                        {'id': 'p', 'position': 1, 'fuel': 2, 'role': 'patrol'},
                        {'id': 'r', 'position': 1, 'fuel': -1, 'role': 'refuel'},
                    ])
        result = simulate_official(game, [[5, 3], [-1, 5, -1]])
        self.assertEqual(result['end_agents'][0]['position'], 9)
        self.assertEqual(result['end_agents'][0]['fuel'], 5)
        self.assertEqual(result['refuels'], [[1, 'p', 'r', 1], [4, 'p', 'r', 0]])

    def test_native_plan_has_valid_official_roundtrip(self):
        plan=plan_day(self.game,seconds=.3)
        self.assertGreaterEqual(plan['report']['score']['new_match_types'],1)
        self.assertEqual(plan['report']['validated_by'],'cpp')
        native=simulate_official(self.game,plan['official_actions'])
        self.assertEqual(native['official_actions'],plan['official_actions'])
        self.assertEqual(native['actions'],plan['commands'])

    def test_native_output_canonicalizes_consecutive_waits(self):
        steps=self.game['steps']
        matrix=[[-5,-(steps-5)]]+([[-steps]]*(len(self.game['agents'])-1))
        native=simulate_official(self.game,matrix)
        self.assertEqual(native['actions']['P0'],[{'type':'wait','steps':steps}])
        self.assertEqual(native['official_actions'][0],[-steps])

    def test_randomized_multi_day_plans_and_refuels(self):
        total_refuels = 0
        for seed in range(12):
            rng = random.Random(seed)
            game = deepcopy(self.game)
            terrain = rng.choices(['plain', 'road', 'mountain'], [75, 18, 7], k=64)
            starts = {agent['position'] for agent in game['agents']}
            for cell in starts:
                terrain[cell] = 'plain'
            cells = [cell for cell, kind in enumerate(terrain)
                     if kind == 'plain' and cell not in starts]
            game.update(terrain=terrain, steps=36, days=7, spots=[
                {'cell': cell, 'chain': str(i % 9), 'stock': rng.randint(1, 2)}
                for i, cell in enumerate(rng.sample(cells, 18))
            ])
            for day in range(1,4):
                game['day']=day
                game['road_conditions']={
                    str(i):('smooth','congested','jam')[(i+day)%3]
                    for i,kind in enumerate(game['terrain']) if kind=='road'}
                plan=plan_day(game,trials=4,seed=seed,seconds=.15)
                native=simulate_official(game,plan['official_actions'])
                total_refuels+=len(native.get('refuels',[]))
                game['agents']=native.get('end_agents',[])
                game['seen_global']=native.get('match_types_after_day',[])
        self.assertGreater(total_refuels,0)

    def test_native_rollout_preserves_known_road_conditions(self):
        game=deepcopy(self.game)
        game['day']=2
        game['days']=2
        game['road_conditions']={
            str(cell):('jam' if cell==11 else 'smooth')
            for cell,kind in enumerate(game['terrain']) if kind=='road'}
        result=rollout(game,trials=1,seconds=.05)
        self.assertEqual(result['projected_road_conditions']['11'],'jam')

    def test_lookahead_uses_daily_step_schedule_and_expires_old_traffic(self):
        game = deepcopy(self.game)
        game.update(day=3, days=5, steps=12, day_steps=[8, 9, 12, 5, 7],
                    spots=[], traffic_thresholds={'teams': 1, 'busy': 1, 'jam': 3})
        roads = [str(i) for i, terrain in enumerate(game['terrain']) if terrain == 'road']
        first, second = roads[:2]
        game['road_conditions'] = {cell: 'jam' if cell in (first, second) else 'smooth'
                                   for cell in roads}
        game['road_history'] = [{first: 1}, {first: 2, second: 3}]
        game['agents'] = [{'id': 'p', 'position': game['terrain'].index('plain'),
                           'fuel': 0, 'role': 'patrol'}]
        result = rollout(game, trials=1, seconds=.2, lookahead=4)
        days = result['daily_reports']
        self.assertEqual([day['steps'] for day in days], [12, 5, 7])
        self.assertEqual(days[0]['lookahead']['completed_depth'], 3)
        self.assertEqual(days[1]['road_conditions'][first], 'congested')
        self.assertEqual(days[1]['road_conditions'][second], 'smooth')
        self.assertEqual(days[2]['road_conditions'][first], 'smooth')

    def test_lookahead_keeps_a_valid_plan_on_a_tiny_budget(self):
        plan = plan_day(self.game, trials=4, seconds=.0001, lookahead=4)
        checked = simulate_official(self.game, plan['official_actions'])
        self.assertEqual(checked['score'], plan['report']['score'])
        self.assertEqual(checked['end_agents'], plan['report']['end_agents'])

    def test_alns_repairs_joint_routes_with_shared_stock(self):
        game = deepcopy(self.game)
        game.update(day=1, days=1, steps=8, terrain=['plain'] * 64, fuel_capacity=5,
                    road_conditions={}, agents=[
                        {'id': 'a', 'position': 0, 'fuel': 5, 'role': 'patrol'},
                        {'id': 'b', 'position': 8, 'fuel': 5, 'role': 'patrol'},
                        {'id': 'truck', 'position': 3, 'fuel': -1, 'role': 'refuel'},
                    ], spots=[
                        {'cell': 1, 'chain': 'A', 'stock': 1},
                        {'cell': 2, 'chain': 'B', 'stock': 1},
                        {'cell': 9, 'chain': 'C', 'stock': 1},
                        {'cell': 10, 'chain': 'D', 'stock': 1},
                    ])
        warm = [[-8], [-8], [-8]]
        result = request_native({'operation': 'refine', 'game': game, 'official_actions': warm,
                                 'seed': 42, 'trials': 2, 'seconds': .25, 'lookahead': 2,
                                 'alns': {'iterations': 50, 'workers': 2}})
        report = result['report']
        validated = simulate_official(game, result['official_actions'])
        self.assertEqual(report['score'], {'new_match_types': 4, 'day_types': 4, 'servings': 4})
        self.assertEqual(report['score'], validated['score'])
        self.assertEqual(report['end_agents'], validated['end_agents'])
        self.assertEqual(report['alns']['simulator_rejected'], 0)
        self.assertEqual(len(report['alns']['worker_iterations']), 2)
        self.assertEqual(report['alns']['initial_score'], [0, 0, 0])

    def test_alns_retains_forecast_and_keeps_warm_plan_on_timeout(self):
        base = plan_day(self.game, trials=2, seconds=.15, lookahead=2)
        request = {'operation': 'refine', 'game': self.game,
                   'official_actions': base['official_actions'], 'seed': 42, 'trials': 2,
                   'lookahead': 2, 'alns': {'iterations': 60}}
        timed_out = request_native({**request, 'seconds': .0001})
        self.assertEqual(timed_out['official_actions'], base['official_actions'])
        result = request_native({**request, 'seconds': .25})
        validated = simulate_official(self.game, result['official_actions'])
        metrics = result['report']['alns']
        self.assertEqual(result['report']['score'], validated['score'])
        self.assertGreaterEqual(metrics['selected_forecast'], metrics['baseline_forecast'])
        self.assertEqual(metrics['accepted'] + metrics['rejected'], metrics['iterations'])

    def test_alns_checks_at_most_sixteen_forecasts_across_both_pools(self):
        plan = plan_day(self.game, trials=2, seed=42, seconds=3, lookahead=2,
                        alns_iterations=400, alns_workers=4)
        stats = plan['report']['alns']
        self.assertEqual(stats['termination'], 'forecast_limit')
        self.assertEqual(stats['validated_candidates'], 16)
        self.assertEqual(stats['forecasts'], 16)
        official = simulate_official(self.game, plan['official_actions'])
        self.assertEqual(plan['report']['score'], official['score'])

    def test_fixed_cooling_preserves_worker_incumbents_at_nested_checkpoints(self):
        game = {**self.game, 'day_steps': [38, 60, 60, 60, 60, 60]}
        base = {'operation': 'alns_probe', 'game': game, 'seed': 42, 'trials': 2,
                'seconds': 3, 'lookahead': 2}
        short = request_native({**base, 'alns': {'iterations': 40, 'workers': 4},
                                'checkpoints': [10, 20, 40, 60]})
        long = request_native({**base, 'alns': {'iterations': 80, 'workers': 4, 'cooling_iterations': 40},
                               'checkpoints': [10, 20, 40, 60, 80, 120]})
        self.assertEqual(short['iteration_limit_per_worker'], 60)
        self.assertEqual(long['iteration_limit_per_worker'], 120)
        self.assertEqual(long['cooling_iterations'], 60)
        self.assertEqual(short['warm']['official_actions'], long['warm']['official_actions'])
        self.assertEqual(len(short['workers']), 4)
        self.assertEqual(len(long['workers']), 4)
        for left, right in zip(short['workers'], long['workers']):
            self.assertEqual((left['iterations'], right['iterations']), (60, 120))
            self.assertEqual(left['checkpoints'], right['checkpoints'][:4])
            points = right['checkpoints']
            keys = [(p['exact_objective'], p['worker_readiness']) for p in points]
            self.assertEqual(keys, sorted(keys))
            self.assertTrue(all(p['incremental_consistent'] and p['valid_locally'] for p in points))

    def test_parallel_alns_returns_a_valid_plan_when_workers_hit_deadline(self):
        warm = [[-self.game['steps']] for _ in self.game['agents']]
        response = request_native({'operation': 'refine', 'game': self.game,
                                   'official_actions': warm, 'seed': 42, 'trials': 6,
                                   'seconds': .1, 'lookahead': 2,
                                   'alns': {'iterations': 100_000, 'workers': 4}}, timeout=2)
        report = response['report']
        stats = report['alns']
        self.assertGreater(stats['iterations'], 0)
        self.assertTrue(all(worker['termination'] == 'deadline' for worker in stats['worker_search']))
        self.assertGreaterEqual(stats['selected_forecast'], stats['baseline_forecast'])
        exact = simulate_official(self.game, response['official_actions'])
        self.assertEqual(report['score'], exact['score'])
        self.assertEqual(report['end_agents'], exact['end_agents'])

    def test_traffic_counts_jammed_departure_and_tanker_wait_for_each_agent(self):
        game = deepcopy(self.game)
        terrain = ['plain'] * 64
        terrain[1] = 'road'
        game.update(day=2, days=2, steps=7, terrain=terrain, spots=[],
                    fuel_capacity=6, road_conditions={'1': 'jam'},
                    traffic_thresholds={'teams': 1, 'busy': 1, 'jam': 2},
                    road_history=[{'1': 2}], agents=[
                        {'id': 'p', 'position': 1, 'fuel': 4, 'role': 'patrol'},
                        {'id': 't', 'position': 1, 'fuel': -1, 'role': 'refuel'},
                    ])
        report = request_native({'operation': 'simulate_official', 'game': game,
                                 'official_actions': [[2, -3], [-7]], 'traffic_details': True})
        self.assertEqual(report['road_stay_by_agent'], {'p': {'1': 4}, 't': {'1': 7}})
        self.assertEqual(report['road_stay'], {'1': 11})
        self.assertEqual(report['end_agents'][0]['fuel'], 4)
        self.assertEqual(report['refuels'], [[1, 'p', 't', 1]])

    def test_targeted_traffic_recovery_replays_its_final_matrix(self):
        game = deepcopy(self.game)
        game.update(day=1, days=1, steps=8, terrain=['plain'] * 64, fuel_capacity=8,
                    road_conditions={}, spots=[
                        {'cell': cell, 'chain': str(cell), 'stock': 1}
                        for cell in (1, 2, 9, 10)
                    ], agents=[
                        {'id': 'a', 'position': 0, 'fuel': 8, 'role': 'patrol'},
                        {'id': 'b', 'position': 8, 'fuel': 8, 'role': 'patrol'},
                    ])
        request = {'operation': 'traffic_refine', 'game': game, 'official_actions': [[-8], [-8]],
                   'trials': 2, 'seed': 42, 'seconds': .2, 'traffic': {'profile': 'recovery'}}
        result = request_native(request)
        official = simulate_official(game, result['official_actions'])
        self.assertGreaterEqual(result['report']['score']['day_types'], 3)
        self.assertEqual(official['score'], result['report']['score'])
        self.assertEqual(official['end_agents'], result['report']['end_agents'])
        timed = request_native({**request, 'seconds': .0001})
        self.assertEqual(timed['official_actions'], request['official_actions'])

    def test_recovery_reports_the_forecast_of_the_submitted_plan(self):
        from benchmarks.alns import start_next_day

        fixture = json.loads((ROOT / 'benchmarks/fixtures/stage2-practice.json').read_text())
        game = fixture['game']
        start_next_day(game, simulate_official(game, fixture['official_actions'][0]))
        result = plan_day(game, trials=6, seed=42, seed_offset=1, seconds=10,
                          lookahead=2, alns_iterations=400, alns_workers=4,
                          traffic_profile='recovery')
        report = result['report']
        recovery = report['traffic_search']
        self.assertTrue(recovery['changed_plan'])
        self.assertGreater(recovery['forecast_selected'], report['alns']['selected_forecast'])
        self.assertEqual(report['lookahead']['forecast_objective'], recovery['forecast_selected'])
        self.assertEqual(report['lookahead']['forecast_daily_types'], [31, 32])
        self.assertEqual(report['lookahead']['forecast_daily_types'], recovery['forecast_daily_types'])
        self.assertEqual(report['lookahead']['forecast_readiness'], recovery['forecast_readiness'])
        exact = simulate_official(game, result['official_actions'])
        self.assertEqual(report['score'], exact['score'])

    def test_planner_refuels_empty_small_tank_for_next_day(self):
        game = deepcopy(self.game)
        game.update(terrain=['plain'] * 64, spots=[], steps=6, fuel_capacity=3,
                    agents=[
                        {'id': 'p', 'position': 3, 'fuel': 0, 'role': 'patrol'},
                        {'id': 'r', 'position': 2, 'fuel': -1, 'role': 'refuel'},
                    ])
        plan = plan_day(game, trials=1, seconds=.1)
        native = simulate_official(game, plan['official_actions'])
        self.assertEqual(native['end_agents'][0]['fuel'], 3)

    def test_empty_map_no_trucks_and_tiny_budget(self):
        games=[]
        empty=deepcopy(self.game); empty['spots']=[]; games.append(empty)
        patrol=deepcopy(self.game)
        patrol['agents']=[a for a in patrol['agents'] if a['role']=='patrol']
        games.append(patrol)
        refuel=deepcopy(self.game)
        refuel['agents']=[a for a in refuel['agents'] if a['role']=='refuel']
        games.append(refuel)
        for game in games:
            self.assertIsInstance(plan_day(game,seconds=.000001)['commands'],dict)

    def test_role_selection_uses_native_daily_planner(self):
        game=deepcopy(self.game)
        for agent in game['agents']:
            agent['role']='unknown'
        types,report=select_roles(game,trials=2,seconds=.2)
        self.assertEqual(report['solver'],'cpp')
        self.assertTrue(report['candidates'])
        self.assertTrue(all(kind in (0,1) for kind in types))
        expected={a['id']:('patrol' if kind==0 else 'refuel')
                  for a,kind in zip(game['agents'],types)}
        self.assertEqual(report['selected_roles'],expected)

    def test_roles_preserve_fixed_choices_and_empty_map(self):
        types,report=select_roles(self.game)
        self.assertEqual(types,[0,0,0,1])
        self.assertTrue(report['roles_fixed'])
        empty=deepcopy(self.game); empty['spots']=[]
        for agent in empty['agents']:
            agent['role']='unknown'
        types,_=select_roles(empty,seconds=.1)
        self.assertTrue(all(kind==0 for kind in types))

    def test_native_roles_reject_invalid_input_roles(self):
        for role in ('invalid', True, 2):
            game = deepcopy(self.game)
            game['agents'][0]['role'] = role
            with self.subTest(role=role), self.assertRaises(APIContractError):
                select_roles(game)

    def test_bridge_passes_native_report_through_without_revalidation(self):
        native_report = {'score': {'servings': 123}, 'solver': 'cpp'}
        response = {'actions': {}, 'official_actions': [], 'report': native_report}
        with patch('hexudon.native_bridge.request_native', return_value=response) as request:
            plan = plan_day({}, seed=-10, seconds=.1)
        self.assertIs(plan['report'], native_report)
        self.assertEqual(request.call_count, 1)
        self.assertEqual(request.call_args.args[0]['seed'], -10)
        self.assertNotIn('validated_by', native_report)

    def test_prepare_game_preserves_fixed_roles_and_remaining_fuel(self):
        self.game['agents'][0]['fuel'] = 1
        original = deepcopy(self.game)
        selected, report = prepare_game(self.game, seconds=.1)
        self.assertEqual(selected, original)
        self.assertTrue(report['roles_fixed'])
        self.assertEqual(self.game, original)

    def test_prepare_game_initializes_selected_roles_in_cpp(self):
        for agent in self.game['agents']:
            agent['role'] = 'unknown'
            agent['fuel'] = 0
        selected, report = prepare_game(self.game, seconds=.1)
        self.assertFalse(report['roles_fixed'])
        for agent in selected['agents']:
            self.assertEqual(agent['role'], report['selected_roles'][agent['id']])
            self.assertEqual(agent['fuel'], self.game['fuel_capacity']
                             if agent['role'] == 'patrol' else -1)
        self.assertTrue(all(a['role'] == 'unknown' for a in self.game['agents']))
        plan_day(selected, seconds=.05)

    def test_official_normalization_rules_are_enforced_by_native_binary(self):
        config = json.loads((ROOT/'tests/fixtures/official_config.json').read_text())
        day = json.loads((ROOT/'tests/fixtures/official_day.json').read_text())
        request = {'operation': 'normalize_official', 'config': config,
                   'day_data': day, 'seen_global': None}
        for invalid in (True, -1, 4):
            config['map']['cells'][0][0] = invalid
            with self.subTest(terrain=invalid), self.assertRaises(APIContractError):
                request_native(request, timeout=2)
        config['map']['cells'][0][0] = 0
        day['day'] = 1
        with self.assertRaisesRegex(APIContractError, 'server-confirmed'):
            request_native(request, timeout=2)
        request['seen_global'] = ['0']
        game = request_native(request, timeout=2)
        self.assertEqual((game['day'], game['steps']), (2, config['daySteps'][1]))

    def test_native_timing_computes_elapsed_time_budget_and_clock_fallback(self):
        request = {'operation': 'timing', 'state': {'day_deadline_in': 12},
                   'field': 'day_deadline_in', 'observed_at': 100, 'now': 103,
                   'seconds': 20, 'margin': 2, 'ends_at': 1, 'clock': {}}
        timing = request_native(request)['result']
        self.assertEqual(timing, {'remaining': 9, 'seconds': 7, 'open': True})
        request.update(state={}, ends_at=1010,
                       clock={'server_timestamp': 1000, 'observed_at': 100})
        timing = request_native(request)['result']
        self.assertEqual(timing, {'remaining': 6, 'seconds': 4, 'open': True})
        request.update(now=110)
        self.assertFalse(request_native(request)['result']['open'])

    def test_native_summary_counts_only_complete_confirmed_replay(self):
        config = {'agents': [0, 1, 2], 'daySteps': [12, 14],
                  'spots': [{'brand': 0, 'stocks': 3}, {'brand': 1, 'stocks': 1}]}
        team = {'agents': [{'type': 'patrol'}, {'kind': 0}, {'type': 'refuel'}],
                'distinct_types': [0, 0, 1], 'total_servings': 7}
        request = {'operation': 'collection_summary', 'config': config,
                   'team': team, 'team_id': '7', 'result': {}, 'replay': {'days': [
                       {'day': 0, 'teams': [{'team_id': 7, 'types': ['A', 'A', 'B']}]},
                       {'day': 1, 'teams': [{'team_id': 7, 'types': 1}]}]}}
        summary = request_native(request)['result']
        self.assertEqual(summary['types'], 2)
        self.assertEqual(summary['servings'], 7)
        self.assertEqual(summary['bounds']['upper_bound'], 6)
        self.assertEqual(summary['replay']['maximum'], 2)
        request['replay']['days'].pop()
        self.assertIsNone(request_native(request)['result']['replay']['maximum'])

    def test_complete_mock_api_match_with_cpp(self):
        from test_api import FakeServer
        server=FakeServer()
        with tempfile.TemporaryDirectory() as tmp:
            settings=Settings(base_url='https://test.invalid',token='dummy-test-token',
                              game_id='sample',team_id='7',runtime_dir=tmp,
                              agent_types=(0,0,1),solver='cpp',seconds=.1,trials=2)
            runner=MatchRunner(settings,server.client(),submit=True,log=lambda _:None)
            with patch('hexudon.runner.time.sleep'):
                self.assertEqual(runner.run(),'finished')
            self.assertEqual([path for path,_ in server.posts],
                             [ROLES,PRACTICE_ACTIONS,PRACTICE_ACTIONS])
            for path in runner.directory.glob('day-*.report.json'):
                self.assertEqual(json.loads(path.read_text())['solver'],'cpp')

    def test_cli_offline_solve_and_roles(self):
        from hexudon.cli import main
        with tempfile.TemporaryDirectory() as tmp:
            env=Path(tmp)/'empty.env'; env.touch()
            output=Path(tmp)/'plan.json'
            self.assertEqual(main(['--env-file',str(env),'solve','--solver','cpp',
                                   '--input',str(ROOT/'examples/normalized_day1.json'),
                                   '--output',str(output),'--seconds','.2']),0)
            self.assertEqual(json.loads(output.read_text())['report']['solver'],'cpp')


if __name__=='__main__':
    unittest.main()

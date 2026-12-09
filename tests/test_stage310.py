"""Exercise policy selection through the native planner and the offline Active runner."""

import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
import unittest
from unittest.mock import patch

from benchmarks.stability import load, require_exact
from benchmarks.stage36 import FIXTURES
from benchmarks.stage310 import options, request_options
from hexudon.api import ACTIVE_ACTIONS, APIContractError
from hexudon.cli import live_settings, make_parser
from hexudon.config import SOLVER_POLICIES, Settings, load_environment
from hexudon.native_bridge import plan_day, request_native, simulate_official
from hexudon.runner import MatchRunner, write_json
from hexudon.wire import normalize_official
from test_multiplayer import tiny_game, wait
from test_rules import spot
from test_stage36_runtime import ActiveServer
from test_stage38 import opponent


def policy_game(teams=3):
    game = tiny_game(teams, road_cells=(56,), steps=(8, 8), spots=[spot(0, 'A', 1), spot(1, 'A', 2)])
    if teams > 1:
        game['others'] = [opponent(1, (7, 0), (0, 0), (56, 1))]
    return game


class NativePolicyTests(unittest.TestCase):
    def plan(self, game, policy, seconds=0.35, **values):
        settings = {**options('B0', 42, seconds), **values}
        plan = plan_day(game, solver_policy=policy, timeout=seconds + 0.25, **settings)
        exact = simulate_official(game, plan['official_actions'])
        require_exact(game, plan['report'], exact)
        self.assertEqual(plan['report']['solver_policy']['requested'], policy)
        return plan

    def test_default_recovery_matches_existing_native_path(self):
        game = policy_game()
        settings = request_options('B0', 42, 1)
        archived_path = request_native({**settings, 'game': game}, timeout=1.25)
        current = self.plan(game, 'recovery', seconds=1)
        self.assertEqual(current['official_actions'], archived_path['official_actions'])
        require_exact(game, current['report'], archived_path['report'])
        self.assertNotIn('adaptive_search', current['report'])
        self.assertNotIn('traffic_prediction', current['report'])

    def test_unknown_native_policy_and_conflicting_flags(self):
        request = {**request_options('B0', 42, 0.1), 'game': policy_game()}
        with self.assertRaisesRegex(APIContractError, 'Unknown solver_policy'):
            request_native({**request, 'solver_policy': 'fast'}, timeout=1)
        with self.assertRaisesRegex(APIContractError, 'cannot be combined'):
            request_native({**request, 'solver_policy': 'ase', 'benchmark_search': {}}, timeout=1)

    def test_partial_and_missing_opponents_preserve_authoritative_roster(self):
        game = policy_game()
        partial = self.plan(game, 'predictive')['report']
        self.assertEqual(partial['solver_policy']['participant_count'], 3)
        self.assertEqual(partial['solver_policy']['effective'], 'predictive')
        self.assertEqual(partial['traffic_prediction']['predictor'], 'P')
        self.assertEqual(partial['traffic_prediction']['opponent_observation'], 'partial')
        del game['others']
        missing = self.plan(game, 'predictive')['report']
        self.assertEqual(missing['traffic_prediction']['predictor'], 'H2')
        self.assertEqual(missing['solver_policy']['predictor_fallback_reason'], 'no_usable_opponent_positions')
        self.assertEqual(missing['traffic_prediction']['previous_opponent_observation'], 'missing')

    def test_single_team_and_final_day_use_the_applicable_policy(self):
        game = policy_game(teams=1)
        for policy, effective in (('predictive', 'recovery'), ('hybrid', 'ase')):
            report = self.plan(game, policy)['report']
            self.assertEqual(report['solver_policy']['effective'], effective)
            self.assertEqual(report['solver_policy']['predictor_fallback_reason'], 'single_team_transition')
        game.update(day=2, road_conditions={'56': 'smooth'})
        for policy, effective in (('ase', 'ase'), ('hybrid', 'ase'), ('predictive', 'recovery')):
            report = self.plan(game, policy)['report']
            self.assertEqual(report['solver_policy']['effective'], effective)
            self.assertNotIn('hybrid_search', report)
            if effective == 'ase':
                self.assertEqual(report['adaptive_search']['forecast_attempts'], 0)
            if policy in ('hybrid', 'predictive'):
                self.assertEqual(report['solver_policy']['predictor_fallback_reason'], 'final_day')

    def test_hybrid_uses_one_deadline_and_accounts_for_its_bounded_incumbent(self):
        game = policy_game()
        started = perf_counter()
        response = self.plan(game, 'hybrid', seconds=0.35)
        self.assertLess(perf_counter() - started, 0.60)
        report = response['report']
        hybrid = report['hybrid_search']
        incumbent = hybrid['incumbent']
        self.assertEqual(incumbent['scope'], 'bounded_recovery')
        self.assertLess(incumbent['budget_seconds'], hybrid['budget_seconds'])
        self.assertGreater(incumbent['elapsed_seconds'], 0)
        self.assertLessEqual(incumbent['elapsed_seconds'] + hybrid['adaptive_seconds'] + hybrid['comparison_seconds'],
                             report['optimizer_seconds'])
        self.assertLess(report['optimizer_seconds'], 0.37)
        self.assertEqual(report['solver_policy']['selected'], 'hybrid')
        if not hybrid['promoted']:
            self.assertEqual(report['solver_policy']['plan_source'], 'bounded_recovery_incumbent')
        short = self.plan(game, 'hybrid', seconds=0.00001)['report']
        self.assertEqual(short['solver_policy']['effective'], 'recovery')
        self.assertEqual(short['solver_policy']['fallback_reason'], 'insufficient_portfolio_budget')

    def test_common_scenarios_preserve_coverage_and_return_incumbent_on_interruption(self):
        game = policy_game()
        game['agents'][1]['position'] = 0  # Refill after the extra visit so the terminal is unchanged.
        base = wait(game)
        extra = [[2, 5, -4], *base[1:]]

        def compare(incumbent, challenger, seconds):
            return request_native({**request_options('B0', 42, seconds), 'operation': 'hybrid_finalist_probe',
                                   'game': game, 'candidate_pool': [incumbent, challenger]}, timeout=seconds + 0.25)

        pair = compare(base, extra, 0.5)
        self.assertTrue(pair['promoted'])
        self.assertEqual(pair['official_actions'], extra)
        comparison = pair['comparison']
        for scenario in ('expected', 'optimistic', 'pessimistic'):
            a = comparison['recovery_scenarios'][scenario]
            b = comparison['challenger_scenarios'][scenario]
            self.assertEqual(a['completed_depth'], 2)
            self.assertEqual(a['forecast_daily_types'], b['forecast_daily_types'])
            self.assertEqual(a['forecast_objective'][2] + 1, b['forecast_objective'][2])
        interrupted = compare(base, extra, 1e-9)
        self.assertEqual(interrupted['official_actions'], base)
        self.assertEqual(interrupted['comparison']['termination'], 'comparison_deadline')
        game['spots'][1]['chain'] = 'B'
        regression = compare(extra, base, 0.5)
        self.assertEqual(regression['official_actions'], extra)
        self.assertEqual(regression['comparison']['termination'], 'current_coverage_regression')

    def test_auto_keeps_recovery_on_low_fuel_single_location_brands(self):
        game = policy_game()
        game['spots'][1]['chain'] = 'B'
        automatic = self.plan(game, 'auto')
        self.assertEqual(automatic['official_actions'], self.plan(game, 'recovery')['official_actions'])
        decision = automatic['report']['solver_policy']
        self.assertEqual(decision['selected'], 'recovery')
        self.assertIn('coverage_risk', decision['reason'])
        self.assertEqual(decision['features']['brands'], 2)

    def test_auto_enables_ase_only_with_qualified_search_configuration(self):
        config = load(FIXTURES / 'hard-v12.json')['config']
        roster = [{'pos': pos, 'kind': int(i == 4), 'fuel': config['fuelLimits']}
                  for i, pos in enumerate(config['agents'])]
        game = normalize_official(config, {'day': 0, 'agents': roster}, seen_global=[])
        promoted = self.plan(game, 'auto', seconds=5)['report']
        self.assertEqual(promoted['solver_policy']['selected'], 'ase')
        self.assertIn('adaptive_search', promoted)
        capped = self.plan(game, 'auto', seconds=0.3)['report']
        self.assertEqual(capped['solver_policy']['selected'], 'recovery')
        self.assertEqual(capped['solver_policy']['reason'], 'unqualified_search_configuration')
        different_seed = self.plan(game, 'auto', seconds=5, seed=271)['report']['solver_policy']
        self.assertEqual(different_seed['selected'], 'recovery')
        self.assertEqual(different_seed['reason'], 'unqualified_seed_schedule')

    def test_disabled_alns_remains_disabled_for_adaptive_policy(self):
        plan = self.plan(policy_game(), 'ase', alns_iterations=0)
        report = plan['report']
        self.assertNotIn('adaptive_search', report)
        self.assertEqual(report['alns_termination'], 'disabled')
        self.assertEqual(report['solver_policy']['effective'], 'recovery')


class ActivePolicyTests(unittest.TestCase):
    def make_runner(self, directory, server, policy):
        with patch.dict(os.environ, {}, clear=True):
            load_environment(Path(directory) / 'active.env')
            defaults = Settings.from_env()
        args = make_parser(defaults).parse_args(['run-api'])
        args.settings = defaults
        settings = live_settings(args)
        self.assertEqual(settings.solver_policy, policy)
        return MatchRunner(settings, server.client(), submit=True, once=True, confirm_active=True, log=lambda _: None)

    def setup_active(self, directory, policy, window):
        server = ActiveServer()
        server.config.update(players=2, daySteps=[12, 14, 14, 14], daySeconds=[window] * 4)
        server.config['map']['cells'][0][1] = 1
        server.day.update(others=[opponent(1, (7, 0), (0, 0), (1, 1))], traffics=[{'pos': 1, 'status': 0}])
        server.day['others'][0]['agents'][2]['fuel'] = 'ignored'
        server.status, server.types_selected, server.day_remaining = 'in_progress', True, window
        Path(directory, 'active.env').write_text(
            'HEXUDON_BASE_URL=https://test.invalid\nHEXUDON_MODE=active\nHEXUDON_GAME_ID=local-active\n'
            'HEXUDON_TEAM_ID=7\nHEXUDON_SECONDS=0.35\n'
            f'HEXUDON_RUNTIME_DIR={directory}\nHEXUDON_SOLVER_POLICY={policy}\n', encoding='utf-8')
        return server

    def test_environment_parsing_defaults_and_rejects_unknown_values(self):
        with patch.dict(os.environ, {}, clear=True):
            self.assertEqual(Settings.from_env().solver_policy, 'recovery')
            self.assertEqual(Settings.from_env().traffic_profile, 'recovery')
            for policy in SOLVER_POLICIES:
                os.environ['HEXUDON_SOLVER_POLICY'] = policy
                self.assertEqual(Settings.from_env().solver_policy, policy)
            for invalid in ('', 'experimental'):
                os.environ['HEXUDON_SOLVER_POLICY'] = invalid
                with self.assertRaisesRegex(APIContractError, 'HEXUDON_SOLVER_POLICY'):
                    Settings.from_env()

    def test_all_policies_use_the_actual_active_post_path(self):
        addresses = None
        for policy, window in zip(SOLVER_POLICIES, (30, 45, 60, 30, 45), strict=True):
            with self.subTest(policy=policy), TemporaryDirectory() as directory:
                server = self.setup_active(directory, policy, window)
                runner = self.make_runner(directory, server, policy)
                self.assertEqual(runner.run(), 'submitted')
                self.assertEqual(server.posts_to_active, [ACTIVE_ACTIONS])
                self.assertEqual(runner.checkpoint['submitted_days'], [0])
                self.assertIsNone(runner.checkpoint['pending'])
                saved = json.loads((runner.directory / 'day-000.report.json').read_text())
                self.assertEqual(saved['solver_policy']['requested'], policy)
                self.assertEqual(saved['solver_policy']['selected'], 'recovery' if policy == 'auto' else policy)
                self.assertIn('adaptive_search' if policy == 'ase' else 'timing', saved)
                self.assertEqual(saved['timing']['solver_budget_seconds'], 0.35)
                if policy in ('predictive', 'hybrid'):
                    self.assertEqual(saved['solver_policy']['predictor'], 'P')
                requests = [(method, path) for method, path, _ in server.requests]
                if addresses is None:
                    addresses = requests
                self.assertEqual(requests, addresses)

    def test_restart_reuses_only_previous_acknowledged_observation(self):
        with TemporaryDirectory() as directory:
            server = self.setup_active(directory, 'predictive', 45)
            runner = self.make_runner(directory, server, 'predictive')
            write_json(runner.directory / 'day-000.input.json', server.day)
            self.assertIsNone(runner._previous_observation(1))
            self.assertEqual(runner.run(), 'submitted')
            path = runner.checkpoint_path
            # Older checkpoints contain acknowledgment and road markers only.
            write_json(path, {'submitted_days': [0], 'pending': None, 'startsAt': server.config['startsAt']})
            restarted = self.make_runner(directory, server, 'predictive')
            self.assertEqual(restarted.directory, runner.directory)
            previous = restarted._previous_observation(1)
            following = normalize_official(server.config, server.day, seen_global=server.distinct, previous_day=previous)
            self.assertEqual(following['opponent_history']['day'], 1)
            self.assertEqual(following['opponent_history']['others'][0]['agents'][2], {'kind': 1, 'pos': 1})
            self.assertEqual(restarted.run(), 'submitted')
            report = json.loads((runner.directory / 'day-001.report.json').read_text())
            self.assertEqual(report['traffic_prediction']['previous_opponent_observation'], 'full')
            self.assertTrue(report['traffic_prediction']['own_previous_occupancy_known'])
            self.assertEqual(restarted.checkpoint['submitted_days'], [0, 1])
            third = self.make_runner(directory, server, 'predictive')
            self.assertEqual(third.run(), 'submitted')
            report = json.loads((runner.directory / 'day-002.report.json').read_text())
            self.assertEqual(report['traffic_prediction']['previous_road_observation_count'], 1)
            self.assertEqual(third.checkpoint['submitted_days'], [0, 1, 2])

    def test_runner_attempts_recovery_with_remaining_budget_then_validated_wait(self):
        with TemporaryDirectory() as directory:
            server = self.setup_active(directory, 'hybrid', 30)
            runner = self.make_runner(directory, server, 'hybrid')
            game = normalize_official(server.config, server.day, seen_global=[])
            calls = []

            def fault(game, **kwargs):
                calls.append(kwargs)
                if kwargs['solver_policy'] == 'hybrid':
                    raise APIContractError('injected search failure')
                return plan_day(game, **kwargs)

            with patch('hexudon.runner.plan_day', side_effect=fault):
                report, _, _ = runner._plan_payload(game, 0, 0.35, None)
            self.assertEqual([call['solver_policy'] for call in calls], ['hybrid', 'recovery'])
            self.assertLess(calls[-1]['seconds'], calls[0]['seconds'])
            self.assertEqual(report['solver_policy']['requested'], 'hybrid')
            self.assertEqual(report['solver_policy']['effective'], 'recovery')
            self.assertEqual(report['fallback'], 'native_search_failed')
            with patch('hexudon.runner.plan_day', side_effect=APIContractError('injected failure')):
                report, body, _ = runner._plan_payload(game, 0, 0.01, None)
            self.assertEqual(report['solver_policy']['effective'], 'wait')
            self.assertEqual(body['actions'], wait(game))


if __name__ == '__main__':
    unittest.main()

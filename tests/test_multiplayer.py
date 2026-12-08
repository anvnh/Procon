"""Exercise the native arena and local solver processes with no network access."""

from copy import deepcopy
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from benchmarks.alns import replay
from benchmarks.multiplayer import (
    ARENA_BINARY, ARCHIVE, MASTER_SEED, MIXED, PRACTICE, STRESS, SWAPPED,
    ArenaProcess, Match, Policy, archive_reference, build_arena, collect_plans,
    invoke, make_stress_fixture, policies_for, prepare_match, run_match, starting_assignments,
)
from benchmarks.multiplayer_metrics import audit_day, forecast_totals
from benchmarks.stage36 import CASES, FIXTURES, OPENAPI, connected, make_fixture
from benchmarks.stability import load, require_exact, save
from hexudon.api import ACTIVE_ACTIONS, APIContractError
from hexudon.native_bridge import binary_path
from hexudon.wire import normalize_official
from test_rules import agent, board, spot


def tiny_game(count, *, road_cells=(1,), steps=(6, 6, 6, 6, 6),
              busy=2, jam=4, spots=None, cap=6):
    terrain = ['road' if cell in road_cells else 'plain' for cell in range(64)]
    return {**board(terrain=terrain, steps=steps[0], cap=cap, spots=spots or [spot(0, 'A', 1)]),
            'days': len(steps), 'day_steps': steps,
            'traffic_thresholds': {'teams': count, 'busy': busy, 'jam': jam}}


def seats_for(positions, roles):
    return [{'id': index, 'roles': roles, 'positions': starts} for index, starts in enumerate(positions, 1)]


def wait(game, steps=None):
    return [[-(steps or game['steps'])] for _ in game['agents']]


def submit(matrix):
    return {'status': 'submitted', 'official_actions': matrix}


def start(arena, game, seats, visibility='own'):
    return arena.send({'operation': 'start', 'game': game, 'teams': seats, 'visibility': visibility,
                       'probe_successors': False})


def resolve(arena, day, matrices):
    return arena.send({'operation': 'resolve', 'day': day,
                       'submissions': {str(team): submit(matrix) for team, matrix in matrices.items()}})


class ArenaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.arena = build_arena()
        cls.solver = binary_path()
        cls.spec = load(OPENAPI)

    def test_single_team_matches_independent_published_practice_replay(self):
        fixture, archive = load(PRACTICE), archive_reference()
        self.assertEqual(archive, load(ARCHIVE))
        game = fixture['game']
        positions = [a['position'] for a in game['agents']]
        roles = [int(a['role'] == 'refuel') for a in game['agents']]
        native_states, native_days = replay(game, archive['official_actions'], self.solver)
        road_cells = [i for i, terrain in enumerate(game['terrain']) if terrain == 'road']
        config = {'players': 1, 'busyThreshold': 1, 'jammedThreshold': 2}
        history = []
        with ArenaProcess(self.arena) as arena:
            state = start(arena, game, seats_for([positions], roles))
            for days, (matrix, native_game, native_result) in enumerate(
                    zip(archive['official_actions'], native_states, native_days, strict=True), 1):
                observed = state['observations'][0]['game']
                if days > 1:
                    self.assertEqual(observed['road_conditions'], native_game['road_conditions'])
                result = resolve(arena, days, {1: matrix})
                self.assertEqual(result['teams'][0]['official_actions'], matrix)
                require_exact(observed, result['teams'][0]['checked'], native_result)
                history = audit_day(state, result, road_cells, history, config)
                state = result['next']
        self.assertEqual(result['rankings'][0]['score'], [32, 313, 389])
        self.assertIsNone(state)

    def test_traffic_exact_thresholds_at_each_round_size(self):
        for count in (4, 6, 8, 10, 13):
            with self.subTest(count=count):
                game = tiny_game(count, steps=(5, 9), road_cells=(1, 3, 5, 7))
                game['agents'].append(agent('s', 7, 6, 'patrol'))
                seats = seats_for([[1, 3, 5, 7]] * count, [0, 1, 0, 1])
                matrices = {}
                for team in range(1, count + 1):
                    stays = [2 - (team == 1), 2, 4 - (team == 1), 4]
                    matrices[team] = [[*([1 - stay] if stay > 1 else []), 5, stay - 5] for stay in stays]
                with ArenaProcess(self.arena) as arena:
                    state = start(arena, game, seats)
                    resolved = resolve(arena, 1, matrices)
                self.assertEqual(resolved['traffic']['actual_condition'], [0, 0, 0, 0])
                self.assertEqual(resolved['traffic']['resolved_occupancy'], [2 * count - 1, 2 * count, 4 * count - 1, 4 * count])
                self.assertEqual(resolved['traffic']['actual_next_condition'], [0, 1, 1, 2])
                for row in resolved['next']['observations']:
                    self.assertEqual(row['game']['road_conditions'], {'1': 'smooth', '3': 'congested',
                                                                     '5': 'congested', '7': 'jam'})
                    self.assertEqual(row['game']['steps'], 9)
                audit_day(state, resolved, [1, 3, 5, 7], [],
                          {'players': count, 'busyThreshold': 2, 'jammedThreshold': 4})

    def test_threshold_multiplication_does_not_wrap_at_32_bits(self):
        game = tiny_game(4, busy=2**30, jam=2**30 + 1)
        with ArenaProcess(self.arena) as arena:
            start(arena, game, seats_for([[1, 1, 1]] * 4, [0, 1, 0]))
            row = resolve(arena, 1, {i: wait(game) for i in range(1, 5)})['traffic']
        self.assertEqual(row['resolved_occupancy'], [72])
        self.assertEqual(row['actual_next_condition'], [0])

    def test_two_day_window_and_expiration(self):
        game = tiny_game(4, busy=3, jam=6)
        history = []
        with ArenaProcess(self.arena) as arena:
            state = start(arena, game, seats_for([[1, 24, 63]] * 4, [0, 0, 1]))
            for day, (current, previous, two_days, new) in enumerate(
                    zip((0, 2, 2, 1, 0), (0, 24, 16, 0, 0), (0, 24, 40, 16, 0), (24, 16, 0, 0, 0)), 1):
                matrix = [[2, -2], [-6], [-6]] if day == 2 else wait(game)
                resolved = resolve(arena, day, {i: matrix for i in range(1, 5)})
                row = resolved['traffic']
                self.assertEqual(row['actual_condition'], [current])
                self.assertEqual(row['previous_day_occupancy'], [previous])
                self.assertEqual(row['preceding_two_day_occupancy'], [two_days])
                self.assertEqual(row['resolved_occupancy'], [new])
                history = audit_day(state, resolved, [1], history, {'players': 4, 'busyThreshold': 3, 'jammedThreshold': 6})
                state = resolved['next']

    def test_fixed_road_jam_departure_refueling_and_final_arrival(self):
        game = tiny_game(2, steps=(4, 4, 4, 4), road_cells=(1, 2), spots=[spot(6, 'A', 1)])
        seats = seats_for([[0, 1, 7]] * 2, [0, 1, 0])
        with ArenaProcess(self.arena) as arena:
            state = start(arena, game, seats)
            day1 = resolve(arena, 1, {1: [[2, -2], [-4], [-4]], 2: [[2, -2], [-4], [-4]]})
            day2 = resolve(arena, 2, {1: [[2], [-4], [-2, 5]], 2: [[2], [-4], [-2, 5]]})
        self.assertEqual(day1['teams'][0]['checked']['refuels'], [[2, 'p', 'r', 1]])
        self.assertEqual(day1['teams'][0]['checked']['fuel_received']['p'], 1)
        self.assertEqual(day2['traffic']['actual_condition'], [2, 0])
        for team in day2['teams']:
            self.assertEqual(team['checked']['road_stay'], {'1': 8})
            self.assertEqual(team['checked']['end_agents'][0]['position'], 2)
            self.assertEqual(team['checked']['end_agents'][0]['fuel'], 4)
            self.assertEqual(team['checked']['day_types'], ['A'])
            self.assertEqual(team['motion']['road_wait_steps'], {'1': 4})
            self.assertEqual(team['motion']['waiting_steps'], 6)
            self.assertEqual(team['motion']['additional_movement_steps_vs_smooth'], 3)
            self.assertEqual(team['motion']['additional_fuel_vs_smooth_on_same_path'], 0)
        config = {'players': 2, 'busyThreshold': 2, 'jammedThreshold': 4}
        history = audit_day(state, day1, [1, 2], [], config)
        audit_day(day1['next'], day2, [1, 2], history, config)

    def test_independent_stock_daily_reset_and_duplicate_brand_collection(self):
        game = tiny_game(2, road_cells=(), steps=(6, 6), spots=[spot(0, 'A', 1), spot(1, 'A', 2)])
        matrix = [[2, 5, -2], [-6], [-6]]
        with ArenaProcess(self.arena) as arena:
            start(arena, game, seats_for([[0, 0, 63]] * 2, [0, 0, 1]))
            day1 = resolve(arena, 1, {1: matrix, 2: matrix})
            day2 = resolve(arena, 2, {1: matrix, 2: matrix})
        for stage, new in ((day1, 1), (day2, 0)):
            for row in stage['teams']:
                self.assertEqual(row['checked']['score'], {'new_match_types': new, 'day_types': 1, 'servings': 2})
                self.assertEqual(row['checked']['day_types'], ['A'])

    def test_independent_brand_masks(self):
        game = tiny_game(2, road_cells=(), steps=(2, 2), spots=[spot(0, 'A', 1), spot(1, 'B', 1)])
        with ArenaProcess(self.arena) as arena:
            start(arena, game, seats_for([[0, 55, 63], [1, 55, 63]], [0, 0, 1]))
            day1 = resolve(arena, 1, {1: wait(game), 2: wait(game)})
            day2 = resolve(arena, 2, {1: [[2], [-2], [-2]], 2: wait(game)})
        games = [row['game'] for row in day1['next']['observations']]
        self.assertEqual([g['seen_global'] for g in games], [['A'], ['B']])
        self.assertEqual([g['collected_day_types'] for g in games], [[], []])
        self.assertEqual([row['checked']['match_types_after_day'] for row in day2['teams']], [['A', 'B'], ['B']])

    def test_independent_fuel_with_cross_team_colocation(self):
        game = tiny_game(2, road_cells=(), steps=(2, 2), spots=[spot(1, 'A', 1)])
        with ArenaProcess(self.arena) as arena:
            start(arena, game, seats_for([[0, 1, 61], [0, 63, 61]], [0, 1, 0]))
            day1 = resolve(arena, 1, {1: [[2], [-2], [-2]], 2: [[2], [-2], [-2]]})
        self.assertEqual([row['checked']['refuels'] for row in day1['teams']], [[[2, 'p', 'r', 1]], []])
        self.assertEqual([row['game']['agents'][0]['fuel'] for row in day1['next']['observations']], [6, 5])

    def test_visibility_allowlist_and_invocation_order(self):
        game = tiny_game(3)
        game.update(others=[{'id': 99, 'fuel': 56}], future_opponent_actions=[[1]], exact_history=[900])
        seats = seats_for([[0, 6, 63], [2, 6, 63], [3, 6, 63]], [0, 0, 1])
        calls = []

        def spy(request, **_):
            calls.append(deepcopy(request))
            return {'official_actions': wait(request['game'])}

        planners = dict.fromkeys(range(1, 4), policies_for(self.solver, self.arena)['greedy'])
        with ArenaProcess(self.arena) as first, ArenaProcess(self.arena) as second:
            state = start(first, game, seats, 'positions')
            reversed_state = start(second, game, list(reversed(seats)), 'positions')
            self.assertEqual(state, reversed_state)
            for row in state['observations']:
                observation = row['game']
                self.assertEqual(set(observation), {'width', 'height', 'fuel_capacity', 'terrain', 'spots', 'days',
                                                   'day_steps', 'traffic_thresholds', 'day', 'steps', 'agents',
                                                   'road_conditions', 'road_history', 'seen_global',
                                                   'collected_day_types', 'others'})
                self.assertEqual(observation['road_history'], [])
                self.assertNotIn(row['team_id'], [other['id'] for other in observation['others']])
                for other in observation['others']:
                    self.assertEqual(set(other), {'id', 'agents'})
                    self.assertTrue(all(set(a) == {'kind', 'pos'} for a in other['agents']))
            with patch('benchmarks.multiplayer.request_native', side_effect=spy):
                normal, _, _ = collect_plans(state, [1, 2, 3], planners, self.spec, ACTIVE_ACTIONS, 'order', 30, None)
                reversed_plans, _, _ = collect_plans(state, [3, 2, 1], planners, self.spec, ACTIVE_ACTIONS, 'order', 30, None)
            self.assertEqual(calls[:3], list(reversed(calls[3:])))
            self.assertEqual(first.send({'operation': 'resolve', 'day': 1, 'submissions': normal}),
                             second.send({'operation': 'resolve', 'day': 1, 'submissions': reversed_plans}))

    def test_hidden_future_opponent_plans_change_only_resolved_roads(self):
        game = tiny_game(2, steps=(4, 4), busy=1, jam=2)
        seats = seats_for([[7, 63, 60], [1, 63, 60]], [0, 1, 0])
        with ArenaProcess(self.arena) as first, ArenaProcess(self.arena) as second:
            state = start(first, game, seats)
            self.assertEqual(state, start(second, game, seats))
            self.assertNotIn('others', state['observations'][0]['game'])
            a = resolve(first, 1, {1: wait(game), 2: wait(game)})
            b = resolve(second, 1, {1: wait(game), 2: [[5, -3], [-4], [-4]]})
        self.assertEqual(a['traffic']['teams'][0]['predicted_next_condition'], [0])
        self.assertEqual(a['traffic']['teams'][0]['predicted_next_condition'], b['traffic']['teams'][0]['predicted_next_condition'])
        self.assertEqual(a['traffic']['actual_next_condition'], [2])
        self.assertEqual(b['traffic']['actual_next_condition'], [0])
        self.assertEqual(a['next']['observations'][0]['game']['road_history'], [{}])

    def test_ranking_is_lexicographic_over_each_score_component(self):
        spots = [spot(0, 'A', 2), spot(1, 'B', 1), spot(2, 'C', 1), spot(8, 'A', 2)]
        game = tiny_game(4, road_cells=(), steps=(6, 6, 6, 6), spots=spots)
        game['agents'].append(agent('s', 63, -1, 'refuel'))
        seats = seats_for([[0, 1, 2, 63], [0, 1, 56, 63], [0, 0, 8, 63], [0, 56, 8, 63]], [0, 0, 0, 1])
        matrices = {1: [[2, 2, -2], [2, -4], [-6], [-6]], 2: wait(game),
                    3: [[2, 5, -2], [-6], [-6], [-6]], 4: [[2, 5, -2], [-6], [-6], [-6]]}
        with ArenaProcess(self.arena) as arena:
            start(arena, game, seats)
            resolve(arena, 1, matrices)
            for day in range(2, 5):
                result = resolve(arena, day, {i: wait(game) for i in range(1, 5)})
        self.assertEqual([(row['team_id'], row['rank'], row['score']) for row in result['rankings']],
                         [(1, 1, [3, 6, 6]), (2, 2, [2, 8, 8]), (3, 3, [2, 5, 13]), (4, 4, [2, 5, 9])])

    def test_exact_ties_skip_ranks_and_have_no_timing_tiebreak(self):
        game = tiny_game(4, steps=(6,))
        seats = seats_for([[0, 30, 63]] * 3 + [[6, 30, 63]], [0, 0, 1])
        with ArenaProcess(self.arena) as arena:
            start(arena, game, seats)
            rows = resolve(arena, 1, {i: wait(game) for i in range(1, 5)})['rankings']
        self.assertEqual([(row['rank'], row['tie_size']) for row in rows], [(1, 3), (1, 3), (1, 3), (4, 1)])
        self.assertTrue(all(row['official_cumulative_response_time'] is None for row in rows))

    def test_invalid_and_missing_matrices_resolve_as_explicit_waits(self):
        game = tiny_game(4, cap=1, road_cells=(1, 2), steps=(6,))
        seats = seats_for([[1, 30, 63]] * 4, [0, 0, 1])
        matrices = {1: [[2, -5], [-6], [-6]], 2: [[-5], [-6], [-6]], 3: {'unexpected': []}}
        with ArenaProcess(self.arena) as arena:
            start(arena, game, seats)
            resolved = resolve(arena, 1, matrices)
        self.assertEqual([row['status'] for row in resolved['teams']], ['invalid_action'] * 3 + ['missing_plan'])
        for row in resolved['teams']:
            self.assertEqual(row['fallback'], 'full_day_wait')
            self.assertEqual(row['official_actions'], wait(game))
            self.assertEqual(row['checked']['road_stay'], {'1': 6})
        self.assertEqual(resolved['traffic']['resolved_occupancy'], [24, 0])

    def test_subprocess_timeout_and_failure_are_scored_and_counted(self):
        game = tiny_game(4, steps=(6,))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            fixture = root / 'game.json'
            save(fixture, {'game': game})
            case = Match('failures', fixture, ('greedy', 'late', 'failed', 'empty'))
            policies = policies_for(self.solver, self.arena)
            for name, program in (('late', 'exec sleep 3'), ('failed', 'exit 7'), ('empty', "printf '%s\\n' '{}'")):
                binary = root / name
                binary.write_text(f'#!/bin/sh\n{program}\n', encoding='utf-8')
                binary.chmod(0o755)
                policies[name] = Policy(name, binary, {'seconds': 0.04, 'seed': MASTER_SEED, 'operation': 'plan'})
            result, _ = run_match(case, policies, self.solver, self.arena, self.spec, probe_successors=False)
        self.assertFalse(result['valid'])
        self.assertEqual([row['status'] for row in result['days'][0]['teams']], ['accepted', 'timeout', 'solver_error', 'missing_plan'])
        self.assertEqual(len(result['rankings']), 4)
        by_policy = {row['policy']: row for row in result['rankings']}
        self.assertEqual(by_policy['late']['missed_deadline_count'], 1)
        self.assertEqual(by_policy['late']['fallback_count'], 1)

    def test_invalid_planner_terminal_report_is_a_benchmark_failure(self):
        game = tiny_game(1, steps=(6,))
        with tempfile.TemporaryDirectory() as tmp:
            fixture = Path(tmp) / 'game.json'
            save(fixture, {'game': game})
            case = Match('wrong-terminal', fixture, ('greedy',))
            plan = {'official_actions': wait(game), 'report': {'end_agents': [{'position': -1}]}}
            with patch('benchmarks.multiplayer.request_native', return_value=plan):
                match, _ = run_match(case, policies_for(self.solver, self.arena), self.solver, self.arena, self.spec)
        row = match['days'][0]['teams'][0]
        self.assertEqual(row['status'], 'accepted')
        self.assertIsNotNone(row['planner_report_error'])
        self.assertFalse(match['valid'])

    def test_permutations_keep_team_identity_and_starting_state_separate(self):
        fixture = FIXTURES / 'medium-v12.json'
        first = Match('first', fixture, MIXED, starts='spread')
        second = Match('swap', fixture, SWAPPED, starts='spread', reverse_invocation=True)
        _, game, _, seats, _, _ = prepare_match(first, self.solver, self.spec)
        _, _, _, other_seats, _, _ = prepare_match(second, self.solver, self.spec)
        self.assertEqual(seats, other_seats)
        self.assertEqual(first.policies[:2], tuple(reversed(second.policies[:2])))
        self.assertEqual(first.policies[2:], second.policies[2:])
        distinct = {tuple(seat['positions']) for seat in seats}
        self.assertEqual(len(distinct), len(seats))
        self.assertEqual(starting_assignments(game, len(seats), 'spread')[0], [seat['positions'] for seat in seats])

    def test_stress_fixture_and_all_configuration_agent_counts(self):
        fixture = load(STRESS)
        self.assertEqual(make_stress_fixture(), fixture)
        self.assertTrue(connected(normalize_official(fixture['config'], binary=self.solver)))
        counts = set()
        for name in CASES:
            with self.subTest(fixture=name):
                config = load(FIXTURES / f'{name}.json')
                self.assertEqual(config, make_fixture(name))
                count = config['config']['players']
                case = Match(name, FIXTURES / f'{name}.json', ('greedy',) * count)
                _, game, _, seats, _, _ = prepare_match(case, self.solver, self.spec)
                with ArenaProcess(self.arena) as arena:
                    state = start(arena, game, seats)
                    self.assertEqual(len(state['observations']), count)
                    sizes = {len(row['game']['agents']) for row in state['observations']}
                    self.assertEqual(sizes, {len(game['agents'])})
                    counts.update(sizes)
        self.assertEqual(counts, {4, 5, 7})

    def test_hidden_role_selection_receives_only_agent_count(self):
        fixture = FIXTURES / 'medium-v12.json'
        case = Match('hidden', fixture, ('greedy', 'greedy'), roles='auto-hidden')
        from benchmarks.multiplayer import choose_official_roles
        with patch('benchmarks.multiplayer.choose_official_roles', wraps=choose_official_roles) as chooser:
            _, _, _, seats, _, _ = prepare_match(case, self.solver, self.spec)
        self.assertEqual([seat['roles'] for seat in seats], [[0, 0, 0, 1]] * 2)
        self.assertEqual([call.args[0] for call in chooser.call_args_list],
                         [{'board_withheld': True, 'agents': [None] * 4}] * 2)

    def test_forecast_confusion_distinguishes_missed_jams_from_false_jams(self):
        metrics = forecast_totals([[10, 1, 2], [3, 5, 4], [6, 7, 12]])
        self.assertEqual(metrics['samples'], 50)
        self.assertEqual(metrics['accuracy'], 27 / 50)
        self.assertEqual(metrics['smooth_to_congested'], 3)
        self.assertEqual(metrics['smooth_to_jammed'], 6)
        self.assertEqual(metrics['congested_to_jammed'], 7)
        self.assertEqual(metrics['false_jam_predictions'], 6)
        self.assertEqual(metrics['jam_recall'], 12 / 25)

    def test_actual_day_window_exceeded_falls_back_without_using_wall_time_as_rank(self):
        game = tiny_game(1)
        policy = policies_for(self.solver, self.arena)['greedy']
        with patch('benchmarks.multiplayer.request_native', return_value={'official_actions': wait(game)}):
            with patch('benchmarks.multiplayer.perf_counter', side_effect=(0, 2)):
                submission, _, _ = invoke(game, policy, self.spec, ACTIVE_ACTIONS, 'deadline', window=1)
        self.assertEqual(submission, {'status': 'missed_deadline'})
        with ArenaProcess(self.arena) as arena:
            start(arena, game, seats_for([[0, 7, 63]], [0, 0, 1]))
            resolved = arena.send({'operation': 'resolve', 'day': 1, 'submissions': {'1': submission}})
        self.assertEqual(resolved['teams'][0]['status'], 'missed_deadline')
        self.assertEqual(resolved['teams'][0]['official_actions'], wait(game))

    def test_unsupported_fixture_and_invalid_starts_fail_explicitly(self):
        game = tiny_game(2)
        game['terrain'][9] = 'pond'
        with self.assertRaisesRegex(APIContractError, 'Invalid team starting position'):
            with ArenaProcess(self.arena) as arena:
                start(arena, game, seats_for([[9, 7, 63]] * 2, [0, 0, 1]))
        game.pop('day_steps')
        with self.assertRaisesRegex(APIContractError, 'complete fresh day-one board'):
            with ArenaProcess(self.arena) as arena:
                start(arena, game, seats_for([[0, 7, 63]] * 2, [0, 0, 1]))

    def test_policies_have_fixed_seed_and_explicit_current_build_emulation(self):
        policies = policies_for(self.solver, ARENA_BINARY)
        self.assertIsNone(policies['stage2'].checkpoint)
        self.assertIn('emulation', policies['stage2'].identity)
        self.assertEqual(policies['recovery'].request['alns'], {'iterations': 400, 'workers': 4})
        self.assertEqual(policies['lookahead'].request['alns']['iterations'], 0)
        self.assertEqual({p.request['seed'] for p in policies.values()}, {42})

    def test_bad_outbound_schema_is_rejected_before_simulation(self):
        game = tiny_game(1)
        policy = policies_for(self.solver, self.arena)['greedy']
        with patch('benchmarks.multiplayer.request_native', return_value={'official_actions': [[True], [-6], [-6]]}):
            reply, _, metrics = invoke(game, policy, self.spec, ACTIVE_ACTIONS, 'invalid')
        self.assertEqual(reply['status'], 'invalid_action')
        self.assertIn('OpenAPI', metrics['failure'])

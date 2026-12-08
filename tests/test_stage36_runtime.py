import json
import tempfile
import unittest
from dataclasses import replace
from unittest.mock import patch

from benchmarks.stage36_diagnostic import inspect
from hexudon.api import (
    ACTIVE_ACTIONS, CONFIG, DAY, PRACTICE_ACTIONS, ROLES, STATE,
    APIContractError, APIHTTPError, APITransportError, Response,
)
from hexudon.config import Settings
from hexudon.runner import MatchRunner
from test_api import FakeServer


class ActiveServer(FakeServer):
    """Exercise the active API addresses with a deterministic local clock."""

    def __init__(self):
        super().__init__()
        self.config['is_practice'] = False
        self.config['daySeconds'] = [30, 60]
        self.config['agent_selection_time_limit'] = 120
        self.selection_opens_in = 0
        self.selection_remaining = 120
        self.day_remaining = 60
        self.monotonic = 100.0
        self.requests = []
        self.delay = {}
        self.history_status = None
        self.post_reply = None
        self.posts_to_active = []

    def state(self):
        state = super().state()
        state.update(selection_opens_in=self.selection_opens_in,
                     selection_deadline_in=self.selection_remaining,
                     day_deadline_in=self.day_remaining)
        return state

    def request(self, method, url, *, params, json, timeout):
        path = '/' + url.split('/', 3)[-1]
        self.requests.append((method, path, timeout))
        duration = self.delay.get((method, path), 0)
        if duration >= timeout:
            self.monotonic += timeout
            raise TimeoutError('mock socket timeout')
        self.monotonic += duration
        if params:
            assert params == {'game_id': 'local-active'}
            params = {'game_id': 'sample:7'}
        if method == 'GET' and path == ACTIVE_ACTIONS and self.history_status is not None:
            return self.response({'detail': 'history unavailable'}, self.history_status)
        if method == 'POST':
            assert json['game_id'] == 'local-active'
            self.posts_to_active.append(path)
            json = {**json, 'game_id': 'sample:7'}
            if path == ACTIVE_ACTIONS:
                url = url.removesuffix(ACTIVE_ACTIONS) + PRACTICE_ACTIONS
        result = super().request(method, url, params=params, json=json, timeout=timeout)
        return self.post_reply if method == 'POST' and self.post_reply is not None else result


class ActiveRuntimeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.server = ActiveServer()
        clock = patch('hexudon.runner.time.monotonic', side_effect=lambda: self.server.monotonic)
        clock.start()
        self.addCleanup(clock.stop)
        self.settings = Settings(base_url='https://test.invalid', team_id='7', game_id='local-active',
                                 mode='active', runtime_dir=directory.name, seconds=0.15,
                                 agent_types=(0, 0, 1), timeout=15, poll_seconds=0.01)

    def runner(self, *, submit=True, once=True, settings=None):
        return MatchRunner(settings or self.settings, self.server.client(), submit=submit, once=once,
                           confirm_active=True, log=lambda _: None)

    def playing(self, wire_day=0):
        self.server.status = 'in_progress'
        self.server.types_selected = True
        self.server.day['day'] = wire_day

    def test_complete_active_lifecycle_from_before_selection(self):
        self.server.selection_opens_in = 1
        runner = self.runner(once=False)

        def advance_poll(seconds):
            self.assertEqual(seconds, self.settings.poll_seconds)
            self.server.selection_opens_in = 0

        with patch('hexudon.runner.time.sleep', side_effect=advance_poll):
            self.assertEqual(runner.run(), 'finished')
        self.assertEqual(self.server.posts_to_active, [ROLES, ACTIVE_ACTIONS, ACTIVE_ACTIONS])
        self.assertEqual(runner.checkpoint['submitted_days'], [0, 1])
        self.assertTrue((runner.directory / 'roles.timing.json').is_file())
        self.assertTrue((runner.directory / 'result.json').is_file())

    def test_midmatch_restart_and_runtime_directory_identity(self):
        self.server.types_selected = True
        self.assertEqual(self.runner().run(), 'waiting')
        self.playing(1)
        original = self.runner()
        self.assertEqual(original.run(), 'submitted')
        self.assertEqual(self.runner().run(), 'finished')
        changed = self.runner(settings=replace(self.settings, game_id='another-match'))
        self.assertNotEqual(changed.directory, original.directory)
        self.assertEqual(changed.checkpoint['submitted_days'], [])
        self.assertEqual(self.server.posts_to_active, [ACTIVE_ACTIONS])

    def test_all_long_windows_accept_configured_search_budget(self):
        settings = replace(self.settings, seconds=5)
        runner = self.runner(settings=settings)
        for value in (30, 45, 60, 90, 120):
            with self.subTest(deadline=value):
                timing = runner._timing({'deadline': value}, 'deadline', self.server.monotonic)
                self.assertTrue(timing['open'])
                self.assertEqual(timing['seconds'], 5)
                self.assertEqual(timing['remaining'], value)

    def test_slow_state_response_counts_against_day_and_role_windows(self):
        self.server.delay[('GET', STATE)] = 2.5
        self.server.selection_remaining = 4
        with patch('hexudon.runner.choose_roles') as choose:
            self.assertEqual(self.runner().run(), 'waiting')
            choose.assert_not_called()
        self.playing()
        self.server.day_remaining = 4
        with patch('hexudon.runner.plan_day') as plan:
            self.assertEqual(self.runner().run(), 'waiting')
            plan.assert_not_called()
        self.assertEqual(self.server.posts_to_active, [])

    def test_slow_fresh_history_keeps_late_payload_off_server(self):
        self.playing()
        self.server.day_remaining = 5
        request = self.server.request
        histories = 0

        def delay_second_history(method, url, **kwargs):
            nonlocal histories
            if method == 'GET' and url.endswith(ACTIVE_ACTIONS):
                histories += 1
                if histories == 2:
                    self.server.delay['GET', ACTIVE_ACTIONS] = 3.5
            return request(method, url, **kwargs)

        self.server.request = delay_second_history
        self.assertEqual(self.runner().run(), 'waiting')
        self.assertEqual(self.server.posts_to_active, [])
        history_timeouts = [value for method, endpoint, value in self.server.requests
                            if method == 'GET' and endpoint == ACTIVE_ACTIONS]
        self.assertEqual(history_timeouts, [15, 5])

    def test_post_socket_timeout_is_capped_and_uncertain_action_is_not_replayed(self):
        self.playing()
        self.server.day_remaining = 6
        self.server.delay['POST', ACTIVE_ACTIONS] = 7
        runner = self.runner()
        with self.assertRaises(APITransportError):
            runner.run()
        self.assertEqual(self.server.requests[-1], ('POST', ACTIVE_ACTIONS, 6))
        self.assertEqual(runner.checkpoint['pending']['kind'], 'actions')
        with self.assertRaisesRegex(APIContractError, 'uncertain'):
            self.runner().run()
        self.assertEqual([method for method, _, _ in self.server.requests].count('POST'), 1)

    def test_malformed_or_unrelated_acknowledgements_stay_pending_until_history(self):
        replies = [self.server.response({}), self.server.response({'ok': True, 'day': 9}),
                   self.server.response({'ok': False, 'day': 9}),
                   Response(headers={'Content-Type': 'application/json'}, content=b'<html>bad</html>')]
        for reply in replies:
            with self.subTest(content=reply.text):
                self.playing()
                self.server.history.clear()
                self.server.post_reply = reply
                runner = self.runner()
                runner.checkpoint_path.unlink(missing_ok=True)
                runner.checkpoint = {'submitted_days': [], 'pending': None}
                with self.assertRaises(APIContractError):
                    runner.run()
                self.assertEqual(runner.checkpoint['submitted_days'], [])
                pending = runner.checkpoint['pending']['body']
                self.assertEqual(pending['day'], 0)
                resumed = self.runner(submit=False)
                resumed._reconcile(self.server.state(), self.server.state()['teams']['7'])
                self.assertEqual(resumed.checkpoint['submitted_days'], [0])
                self.assertEqual(resumed.checkpoint['unverified_road_days'], [])

    def test_reconciliation_uses_only_matching_routes_for_local_road_history(self):
        self.playing(1)
        runner = self.runner()
        runner.checkpoint['pending'] = {'kind': 'actions', 'body': {'day': 0, 'actions': [[-12]] * 3}}
        self.server.history = [{'team_id': '7', 'day': 0, 'actions': [[2, -10], [-12], [-12]]}]
        state = self.server.state()
        runner._reconcile(state, state['teams']['7'])
        self.assertEqual(runner.checkpoint['submitted_days'], [0])
        self.assertEqual(runner.checkpoint['unverified_road_days'], [0])
        self.assertEqual(runner._road_history(1, []), [None])

    def test_native_plan_failure_and_invalid_matrix_use_validated_wait(self):
        self.playing()
        invalid_plan = {'report': {'score': {}}, 'official_actions': [[], [], []]}
        for fault in ({'side_effect': APIContractError('native process failed')}, {'return_value': invalid_plan}):
            with self.subTest(fault=fault), patch('hexudon.runner.plan_day', **fault) as planner:
                runner = self.runner(submit=False)
                self.assertEqual(runner.run(), 'planned')
                self.assertEqual(planner.call_args.kwargs['seconds'], 0.15)
                self.assertAlmostEqual(planner.call_args.kwargs['timeout'], 0.40)
                self.assertEqual(json.loads(runner.payload_path.read_text())['actions'], [[-12]] * 3)
                self.assertIn('fallback', json.loads((runner.directory / 'day-000.report.json').read_text()))
        self.assertEqual(self.server.posts_to_active, [])

    def test_unavailable_validator_and_incomplete_state_block_submission(self):
        self.playing()
        with (patch('hexudon.runner.plan_day', side_effect=APIContractError('failed')),
              patch('hexudon.runner.simulate_official', side_effect=APIContractError('validator failed')),
              self.assertRaisesRegex(APIContractError, 'validator failed')):
            self.runner().run()
        request = self.server.request

        def incomplete_day(method, url, **kwargs):
            if method == 'GET' and url.endswith(DAY):
                return self.server.response({'day': 0, 'traffics': []})
            return request(method, url, **kwargs)

        with patch.object(self.server, 'request', side_effect=incomplete_day), self.assertRaises(APIContractError):
            self.runner().run()
        self.assertEqual(self.server.posts_to_active, [])

    def test_temporarily_unopened_day_is_polled_without_submitting(self):
        self.playing()
        request = self.server.request

        def unavailable(method, url, **kwargs):
            if url.endswith(DAY):
                return self.server.response({'detail': 'No playable day'}, 409)
            return request(method, url, **kwargs)

        self.server.request = unavailable
        self.assertEqual(self.runner().run(), 'waiting')
        self.assertEqual(self.server.posts_to_active, [])

    def test_checkpoint_lock_blocks_simultaneous_runner(self):
        import fcntl

        first = self.runner()
        with (first.directory / 'runner.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaisesRegex(APIContractError, 'Another runner'):
                self.runner().run()
        self.assertEqual(first.run(), 'roles')
        self.assertEqual(self.server.posts_to_active, [ROLES])

    def test_read_only_diagnostic_emits_shapes_without_agency_identifiers(self):
        self.playing()
        self.server.day['others'] = [{'id': 987654, 'agents': [{'kind': 0, 'pos': 63}]}]
        diagnostic = inspect(self.settings, self.server.client())
        shape = diagnostic['observations'][DAY]['summary']
        self.assertEqual(shape['opponent_team_shapes'], [{'keys': ['agents', 'id'], 'count': 1}])
        self.assertEqual(shape['opponent_agent_shapes'], [{'keys': ['kind', 'pos'], 'count': 1}])
        self.assertEqual(diagnostic['observations'][CONFIG]['summary']['players'], 1)
        self.assertNotIn('987654', str(diagnostic))
        self.assertEqual([method for method, _, _ in self.server.requests], ['GET', 'GET', 'GET'])

    def test_competitive_practice_no_reset_stays_refused(self):
        server = FakeServer()
        server.config['no_reset'] = True
        runner = MatchRunner(replace(self.settings, mode='practice', game_id='sample'),
                             server.client(), submit=True, once=True, log=lambda _: None)
        for _ in range(2):
            with self.assertRaisesRegex(APIContractError, 'competitive practice'):
                runner.run()
        self.assertEqual(server.posts, [])

    def test_lost_last_day_reply_reconciles_on_finished_restart(self):
        self.playing(1)
        self.server.post_reply = self.server.response({'detail': 'gateway failure'}, 500)
        first = self.runner()
        with self.assertRaises(APIHTTPError) as raised:
            first.run()
        self.assertEqual(raised.exception.status_code, 500)
        self.assertEqual(first.checkpoint['pending']['kind'], 'actions')
        resumed = self.runner()
        self.assertEqual(resumed.run(), 'finished')
        self.assertIsNone(resumed.checkpoint['pending'])
        self.assertEqual(resumed.checkpoint['submitted_days'], [1])
        self.assertEqual(self.server.posts_to_active, [ACTIVE_ACTIONS])

    def test_get_timeout_and_408_retry_without_reposting(self):
        self.playing(1)
        request = self.server.request
        failures = [None, 408]

        def intermittent(method, url, **kwargs):
            if method == 'GET' and url.endswith(STATE) and failures:
                status = failures.pop(0)
                if status is None:
                    raise TimeoutError('mock GET timeout')
                return self.server.response({'detail': 'request timeout'}, status)
            return request(method, url, **kwargs)

        self.server.request = intermittent
        with patch('hexudon.runner.time.sleep') as sleep:
            self.assertEqual(self.runner(once=False).run(), 'finished')
        self.assertEqual([call.args[0] for call in sleep.call_args_list], [0.02, 0.04, 0.01])
        self.assertEqual(self.server.posts_to_active, [ACTIVE_ACTIONS])

    def test_date_sample_accounts_for_response_latency(self):
        client = self.server.client()

        def delayed(*args, **kwargs):
            self.server.monotonic += 1.5
            return Response(headers={'Date': 'Tue, 08 Dec 2026 00:00:00 GMT'}, content=b'{}')

        with patch.object(client.session, 'request', side_effect=delayed):
            client.request('GET', STATE)
        self.assertEqual(client.clock_samples()['observed_at'], 100.0)
        self.assertEqual(self.server.monotonic, 101.5)

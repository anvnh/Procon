"""Protocol fixtures follow the Formats PDF; OpenAPI fixture is a live snapshot.

The in-memory HTTP transport exercises requests, CLI configuration and the full
daily workflow without credentials or mutations to a real competition.
"""
from copy import deepcopy
from dataclasses import replace
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import requests

from hexudon.api import (Client, APIContractError, APIHTTPError, APITransportError,
                         CONFIG, DAY, ROLES, STATE, RESULT, REPLAY, PRACTICE_ACTIONS,
                         ACTIVE_ACTIONS, validate_post_body)
from hexudon.cli import main
from hexudon.config import Settings, load_environment, effective_game_id
from hexudon.model import Command
from hexudon.runner import MatchRunner, choose_roles
from hexudon.simulator import simulate
from hexudon.wire import (normalize_official, encode_actions, decode_actions,
                         direction_destination, confirmed_types, official_plan)

FIXTURES = Path(__file__).parent / 'fixtures'


def fixture(name):
    return json.loads((FIXTURES / name).read_text(encoding='utf-8'))


class FakeServer:
    """A minimal two-day practice game behind the actual requests.Client boundary."""
    def __init__(self):
        self.config = fixture('official_config.json')
        self.day = fixture('official_day.json')
        self.spec = fixture('openapi.json')
        self.status = 'selecting_agents'
        self.types_selected = False
        self.distinct = set()
        self.servings = 0
        self.posts = []
        self.reject = False
        self.drop_post_response = False
        self.get_calls = []
        self.history = []
        self.daily_results = []

    def state(self):
        return {'status': self.status, 'day': self.day['day'],
                'steps_today': self.config['daySteps'][min(self.day['day'], 1)],
                'selection_opens_in': 0,
                'teams': {'7': {'types_selected': self.types_selected,
                                 'distinct_types': sorted(self.distinct),
                                 'total_servings': self.servings, 'submit_count': 0,
                                 'agents': [{'agent_id': i, 'type': 'patrol' if a['kind'] == 0 else 'refuel',
                                             'cell': a['pos'], 'fuel': a['fuel']}
                                            for i, a in enumerate(self.day['agents'])]
                                           if self.status != 'selecting_agents' else []}}}

    def request(self, method, url, *, params, json, timeout):
        path = '/' + url.split('/', 3)[-1]
        if path == '/openapi.json':
            data = self.spec
        else:
            if method == 'GET':
                self.get_calls.append(path)
                assert params == {'game_id': 'sample:7'}, params
                if path == STATE:
                    data = self.state()
                elif path == CONFIG:
                    data = self.config
                elif path == DAY:
                    data = self.day
                elif path == RESULT:
                    data = {'detail': {'7': {'distinct_types': len(self.distinct),
                                             'total_servings': self.servings}}}
                elif path == ACTIVE_ACTIONS:
                    data = {'actions': self.history}
                elif path == REPLAY:
                    data = {'days': self.daily_results}
                else:
                    raise AssertionError(path)
            else:
                assert method == 'POST'
                assert json['game_id'] == 'sample:7'
                self.posts.append((path, deepcopy(json)))
                validate_post_body(self.spec, path, json)
                if self.reject:
                    return self.response({'valid': False, 'error': 'invalid plan'})
                if path == ROLES:
                    assert len(json['types']) == 3
                    self.types_selected = True
                    self.status = 'in_progress'
                    for agent, kind in zip(self.day['agents'], json['types']):
                        agent['kind'] = kind
                elif path == PRACTICE_ACTIONS:
                    assert json['day'] == self.day['day']
                    self.history.append({'team_id':'7','day':json['day'],'actions':json['actions']})
                    game = normalize_official(self.config, self.day, seen_global=set(map(str, self.distinct)))
                    result = simulate(game, decode_actions(game, json['actions']))
                    self.daily_results.append({'day': json['day'], 'teams': [
                        {'team_id': '7', 'types': len(result.day_types), 'servings': result.servings}]})
                    self.distinct.update(map(int, result.global_types))
                    self.servings += result.servings
                    self.day['agents'] = [{'kind': 0 if a.role == 'patrol' else 1,
                                           'pos': a.position, 'fuel': max(0, a.fuel)} for a in result.agents]
                    self.day['day'] += 1
                    if self.day['day'] == len(self.config['daySteps']):
                        self.status = 'finished'
                else:
                    raise AssertionError(path)
                if self.drop_post_response:
                    raise requests.Timeout('lost response after acceptance')
                data = {'ok': True}
        return self.response(deepcopy(data))

    @staticmethod
    def response(data, status=200):
        response = requests.Response()
        response.status_code = status
        response.headers['Content-Type'] = 'application/json'
        response._content = json.dumps(data).encode()
        return response

    def client(self):
        client = Client('https://test.invalid', 'dummy-test-token')
        client.session.request = self.request
        return client


class ConfigurationTests(unittest.TestCase):
    def test_dotenv_quotes_bom_and_environment_precedence(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {}, clear=True):
            path = Path(folder) / '.env'
            path.write_text('HEXUDON_TOKEN="file-value"\nHEXUDON_GAME_ID=sample\n'
                            'HEXUDON_TEAM_ID=7\nHEXUDON_AGENT_TYPES=0,0,1\n', encoding='utf-8-sig')
            os.environ['HEXUDON_TOKEN'] = 'shell-value'
            load_environment(path)
            settings = Settings.from_env()
            self.assertEqual(settings.token, 'shell-value')
            self.assertEqual(settings.agent_types, (0, 0, 1))
            self.assertEqual(settings.game_id, 'sample')
            self.assertNotIn('shell-value', repr(settings))

    def test_api_key_alias_and_bearer_prefix(self):
        with patch.dict(os.environ, {'HEXUDON_API_KEY': 'Bearer dummy-key'}, clear=True):
            self.assertEqual(Settings.from_env().token, 'dummy-key')

    def test_invalid_env_settings_fail_early(self):
        for env in ({'HEXUDON_MODE': 'unknown'}, {'HEXUDON_SECONDS': 'nan'},
                    {'HEXUDON_AGENT_TYPES': '0,2,1'}, {'HEXUDON_TRIALS': '0'}):
            with self.subTest(env=env), patch.dict(os.environ, env, clear=True):
                with self.assertRaises(APIContractError):
                    Settings.from_env()

    def test_practice_ids_do_not_get_double_suffixes(self):
        self.assertEqual(effective_game_id('sample', '7', 'practice'), 'sample:7')
        self.assertEqual(effective_game_id('sample:7', '7', 'practice'), 'sample:7')
        self.assertEqual(effective_game_id('sample', '7', 'active'), 'sample')
        self.assertEqual(effective_game_id('sample', None, 'practice'), 'sample')
        with self.assertRaises(APIContractError):
            effective_game_id('sample:8', '7', 'practice')

    def test_env_file_option_after_subcommand_and_cli_override(self):
        with tempfile.TemporaryDirectory() as folder, patch.dict(os.environ, {}, clear=True):
            env = Path(folder) / '.env'
            env.write_text('HEXUDON_GAME_ID=from-env\nHEXUDON_TEAM_ID=7\nHEXUDON_SECONDS=1.5\n', encoding='utf-8')
            with patch('hexudon.cli.run') as run:
                self.assertEqual(main(['run-api', '--env-file', str(env), '--game-id', 'from-cli']), 0)
                args = run.call_args.args[0]
                self.assertEqual(args.game_id, 'from-cli')
                self.assertEqual(args.team_id, '7')
                self.assertEqual(args.seconds, 1.5)


class OfficialFormatTests(unittest.TestCase):
    def test_openapi_request_body_reference_and_unresolvable_schema(self):
        spec=fixture('openapi.json')
        operation=spec['paths'][ROLES]['post']
        spec['components']['requestBodies']={'Roles':operation['requestBody']}
        operation['requestBody']={'$ref':'#/components/requestBodies/Roles'}
        validate_post_body(spec,ROLES,{'game_id':'sample','types':[0,1,0]})
        spec['components']['schemas']['SelectAgentTypesRequest']={'$ref':'#/components/schemas/Missing'}
        with self.assertRaises(APIContractError):
            validate_post_body(spec,ROLES,{'game_id':'sample','types':[0,1,0]})

    def test_numeric_terrain_traffic_and_day_conversion(self):
        config, day = fixture('official_config.json'), fixture('official_day.json')
        config['map']['cells'][0][1:4] = [1, 2, 3]
        day['day'] = 1
        day['traffics'] = [{'pos': 1, 'status': 2}]
        game = normalize_official(config, day, seen_global={'0'})
        self.assertEqual(game.day, 2)
        self.assertEqual(game.steps, 14)
        self.assertEqual(game.terrain[:4], ['plain', 'road', 'mountain', 'pond'])
        self.assertEqual(game.road_conditions, {1: 'jam'})
        self.assertEqual([a.id for a in game.agents], ['0', '1', '2'])
        self.assertEqual(game.agents[2].role, 'refuel')

    def test_missing_traffic_or_history_on_day_two_fails(self):
        config, day = fixture('official_config.json'), fixture('official_day.json')
        config['map']['cells'][0][1] = 1
        day['day'] = 1
        with self.assertRaises(APIContractError):
            normalize_official(config, day)
        with self.assertRaises(APIContractError):
            normalize_official(config, day, seen_global=set())

    def test_direction_codes_for_both_row_parities(self):
        game = normalize_official(fixture('official_config.json'), fixture('official_day.json'))
        self.assertEqual([direction_destination(game,18,d) for d in range(6)], [10,11,19,27,26,17])
        self.assertEqual([direction_destination(game,26,d) for d in range(6)], [17,18,27,34,33,25])
        with self.assertRaises(APIContractError):
            direction_destination(game,0,0)

    def test_encode_directions_negative_waits_and_exact_step_padding(self):
        game = normalize_official(fixture('official_config.json'), fixture('official_day.json'))
        commands = {'0': [Command('move',to=1),Command('wait',steps=2)]}
        body = official_plan(game, commands, 'sample:7')
        self.assertEqual(body, {'game_id':'sample:7','day':0,'actions':[[2,-10],[-12],[-12]]})
        validate_post_body(fixture('openapi.json'),PRACTICE_ACTIONS,body)
        decoded = decode_actions(game,body['actions'])
        self.assertEqual(simulate(game,commands).agents,simulate(game,decoded).agents)

    def test_all_six_moves_encode_using_published_direction_order(self):
        game = normalize_official(fixture('official_config.json'), fixture('official_day.json'))
        for cell in (18,26):
            game = game.clone(agents=[replace(a,position=cell) for a in game.agents])
            for direction in range(6):
                target = direction_destination(game,cell,direction)
                matrix = encode_actions(game,{'0':[Command('move',to=target)]})
                self.assertEqual(matrix[0],[direction,-10])

    def test_command_matrices_reject_wrong_duration_and_invalid_values(self):
        game = normalize_official(fixture('official_config.json'),fixture('official_day.json'))
        for matrix in ([[2],[-12],[-12]], [[6,-10],[-12],[-12]],
                       [[True,-10],[-12],[-12]], [[0,-10],[-12],[-12]]):
            with self.subTest(matrix=matrix), self.assertRaises(APIContractError):
                decode_actions(game,matrix)

    def test_hidden_board_roles_and_manual_override(self):
        config = {'board_withheld':True,'agents':[0,7,56]}
        self.assertEqual(choose_roles(config,Settings())[0], [0,0,1])
        self.assertEqual(choose_roles(config,Settings(agent_types=(0,1,0)))[0],[0,1,0])
        with self.assertRaises(APIContractError):
            choose_roles(config,Settings(agent_types=(0,1)))

    def test_history_selects_own_team_and_requires_confirmed_data(self):
        state={'teams':{'7':{'distinct_types':[1,4]},'8':{'distinct_types':[2]}}}
        self.assertEqual(confirmed_types(state,'7'),{'1','4'})
        with self.assertRaises(APIContractError):
            confirmed_types(state,'9')


class RunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.server = FakeServer()
        self.settings = Settings(base_url='https://test.invalid',token='dummy-test-token',
                                 game_id='sample',team_id='7',runtime_dir=self.temp.name,
                                 agent_types=(0,0,1),seconds=.2,trials=2,poll_seconds=.01)

    def runner(self, **kwargs):
        return MatchRunner(self.settings,self.server.client(),log=lambda x:None,**kwargs)

    def test_complete_match_selects_roles_and_plays_each_day_once(self):
        runner = self.runner(submit=True)
        with patch('hexudon.runner.time.sleep'):
            self.assertEqual(runner.run(),'finished')
        self.assertEqual([p for p,b in self.server.posts],[ROLES,PRACTICE_ACTIONS,PRACTICE_ACTIONS])
        self.assertEqual([b['day'] for p,b in self.server.posts if p==PRACTICE_ACTIONS],[0,1])
        self.assertIsNone(runner.checkpoint['pending'])
        self.assertTrue((runner.directory/'result.json').exists())
        self.assertNotIn('dummy-test-token',runner.checkpoint_path.read_text())

    def test_summary_caps_each_spot_by_patrol_count_and_separates_map_stock(self):
        runner=self.runner()
        runner.config=deepcopy(self.server.config)
        runner.config.update(agents=[0,7,56,63],daySteps=[12]*10,
                             spots=[{'brand':i%20,'pos':i,'stocks':4} for i in range(32)])
        state={'teams':{'7':{'agents':[{'type':r} for r in ['patrol','patrol','refuel','refuel']],
                             'distinct_types':[],'total_servings':0}}}
        result={'detail':{'7':{'distinct_types':20,'cumulative_daily_types':39,'total_servings':40}}}
        self.server.daily_results=[{'day':day,'teams':[
            {'team_id':'7','types':count},{'team_id':'8','types':20}]}
            for day,count in enumerate([8,4,6,2,2,11,0,0,0,6])]
        messages=[]
        runner.log=messages.append
        runner._print_collection_totals(state,result)
        self.assertEqual(len(messages),4)
        self.assertIn('Loại (đã thu thập/tổng): 20/20',messages)
        self.assertIn('Tổng số loại tối đa đã thu thập 1 ngày: 11',messages)
        self.assertIn('Tổng thu thập: 40 suất',messages)
        self.assertIn('Tổng số quán: 32 -> tổng tối đa: 640',messages)

    def test_summary_uses_lower_stock_when_it_is_less_than_patrol_count(self):
        runner=self.runner()
        runner.config=deepcopy(self.server.config)
        runner.config['spots']=[{'brand':i,'pos':i,'stocks':stock} for i,stock in enumerate([1,3,4])]
        self.server.status='finished'
        state=self.server.state()  # Two patrols, one refueler.
        messages=[]
        runner.log=messages.append
        runner._print_collection_totals(state,{'detail':{'7':{'distinct_types':0,'total_servings':0}}})
        self.assertIn('Tổng thu thập: 0 suất',messages)
        self.assertIn('Tổng số quán: 3 -> tổng tối đa: 10',messages)

    def test_summary_does_not_use_stock_as_collectible_maximum_when_roles_are_unknown(self):
        runner=self.runner()
        runner.config=deepcopy(self.server.config)
        messages=[]
        runner.log=messages.append
        state={'teams':{'7':{'distinct_types':[],'total_servings':0}}}
        runner._print_collection_totals(state,{'detail':{}})
        self.assertIn('Tổng số quán: 3 -> tổng tối đa: chưa xác định (thiếu vai trò xe)',messages)

    def test_daily_peak_requires_complete_server_history_and_ignores_predictions(self):
        runner=self.runner()
        runner.config=deepcopy(self.server.config)
        self.server.status='finished'
        self.server.daily_results=[{'day':0,'teams':[{'team_id':'7','types':2}]}]
        (runner.directory/'day-001.report.json').write_text(json.dumps({'day_types':list(range(99))}))
        messages=[]
        runner.log=messages.append
        runner._print_collection_totals(self.server.state(),{'detail':{}})
        self.assertIn('Tổng số loại tối đa đã thu thập 1 ngày: chưa có đủ dữ liệu server',messages)

    def test_dry_run_does_not_post_roles_or_actions(self):
        self.assertEqual(self.runner().run(),'roles')
        self.assertEqual(self.server.posts,[])
        self.server.status='in_progress'
        self.server.types_selected=True
        self.assertEqual(self.runner().run(),'planned')
        self.assertEqual(self.server.posts,[])

    def test_server_rejection_does_not_commit_checkpoint(self):
        self.server.reject=True
        runner=self.runner(submit=True,once=True)
        with self.assertRaises(APIContractError):
            runner.run()
        self.assertIsNone(runner.checkpoint['pending'])
        self.assertFalse(runner.checkpoint.get('roles_sent'))

    def test_lost_post_response_is_not_retried_and_reconciles_on_restart(self):
        self.server.drop_post_response=True
        runner=self.runner(submit=True,once=True)
        with self.assertRaises(APITransportError):
            runner.run()
        self.assertEqual(len(self.server.posts),1)
        self.assertEqual(runner.checkpoint['pending']['kind'],'roles')
        self.server.drop_post_response=False
        resumed=self.runner(submit=True,once=True)
        self.assertEqual(resumed.run(),'submitted')
        self.assertEqual([p for p,b in self.server.posts],[ROLES,PRACTICE_ACTIONS])

    def test_unconfirmed_pending_post_stops_without_resending(self):
        runner=self.runner(submit=True,once=True)
        runner.checkpoint['pending']={'kind':'roles','body':{'game_id':'sample:7','types':[0,0,1]}}
        runner._save()
        with self.assertRaisesRegex(APIContractError,'uncertain'):
            runner.run()
        self.assertEqual(self.server.posts,[])

    def test_existing_server_submission_is_not_replaced(self):
        self.server.status='in_progress'
        self.server.types_selected=True
        self.server.history=[{'team_id':'7','day':0,'actions':[[-12],[-12],[-12]]}]
        original=self.server.state
        def already_submitted():
            state=original()
            state['teams']['7']['submit_count']=1
            return state
        self.server.state=already_submitted
        self.assertEqual(self.runner(submit=True,once=True).run(),'waiting')
        self.assertEqual(self.server.posts,[])

    def test_cumulative_submission_count_does_not_skip_later_days(self):
        original=self.server.state
        def cumulative():
            state=original()
            state['teams']['7']['submit_count']=len(self.server.history)
            return state
        self.server.state=cumulative
        with patch('hexudon.runner.time.sleep'):
            self.assertEqual(self.runner(submit=True).run(),'finished')
        self.assertEqual([row['day'] for row in self.server.history],[0,1])

    def test_stale_day_is_not_posted(self):
        self.server.status='in_progress'
        self.server.types_selected=True
        from hexudon.planner import plan_day
        def changed_day(game,**kwargs):
            actions,report=plan_day(game,**kwargs)
            self.server.day['day']=1
            return actions,report
        with patch('hexudon.runner.plan_day',side_effect=changed_day):
            self.assertEqual(self.runner(submit=True,once=True).run(),'waiting')
        self.assertEqual(self.server.posts,[])

    def test_active_mode_requires_explicit_confirmation(self):
        self.settings=replace(self.settings,mode='active')
        with self.assertRaisesRegex(APIContractError,'confirm-active'):
            self.runner(submit=True)

    def test_active_deadline_prevents_expensive_planning(self):
        self.settings=replace(self.settings,mode='active',game_id='sample:7')
        self.server.config['is_practice']=False
        self.server.status='in_progress'
        self.server.types_selected=True
        original=self.server.state
        def closing():
            state=original()
            state['day_deadline_in']=.001
            return state
        self.server.state=closing
        with patch('hexudon.runner.plan_day') as planner:
            self.assertEqual(self.runner(submit=True,once=True,confirm_active=True).run(),'waiting')
        planner.assert_not_called()

    def test_reset_after_role_selection_allows_selecting_again(self):
        self.assertEqual(self.runner(submit=True,once=True).run(),'roles')
        self.server.status='selecting_agents'
        self.server.types_selected=False
        self.assertEqual(self.runner(submit=True,once=True).run(),'roles')
        self.assertEqual([p for p,b in self.server.posts],[ROLES,ROLES])

    def test_mode_mismatch_is_detected_before_post(self):
        self.settings=replace(self.settings,mode='active',game_id='sample:7')
        with self.assertRaisesRegex(APIContractError,'MODE'):
            self.runner(submit=True,once=True,confirm_active=True).run()
        self.assertEqual(self.server.posts,[])

    def test_http_errors_redact_token_and_preserve_status(self):
        client=self.server.client()
        client.session.request=lambda *a,**k:self.server.response({'error':'dummy-test-token'},401)
        with self.assertRaises(APIHTTPError) as error:
            client.request('GET',STATE)
        self.assertEqual(error.exception.status_code,401)
        self.assertNotIn('dummy-test-token',str(error.exception))

    def test_get_rate_limit_is_retried_without_duplicate_posts(self):
        client=self.server.client()
        request=client.session.request
        failed=False
        def throttled(method,url,**kwargs):
            nonlocal failed
            if url.endswith(STATE) and not failed:
                failed=True
                response=self.server.response({'detail':'rate limited'},429)
                response.headers['Retry-After']='1'
                return response
            return request(method,url,**kwargs)
        client.session.request=throttled
        runner=MatchRunner(self.settings,client,log=lambda x:None)
        with patch('hexudon.runner.time.sleep') as sleep:
            self.assertEqual(runner.run(),'roles')
        sleep.assert_called_once_with(1.0)
        self.assertEqual(self.server.posts,[])


if __name__ == '__main__':
    unittest.main()

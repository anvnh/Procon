"""Native integration tests; never contact a real server."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from hexudon.api import PRACTICE_ACTIONS, ROLES, APIContractError
from hexudon.config import Settings
from hexudon.cpp_solver import (
    DEFAULT_BINARY, binary_path, game_to_wire, plan_day, request_native,
    rollout, select_roles, simulate_official,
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

    def test_timeout_and_invalid_output_fail_closed(self):
        with tempfile.TemporaryDirectory() as tmp:
            binary=Path(tmp)/'solver'
            binary.write_text('placeholder')
            with patch('hexudon.cpp_solver.subprocess.run',
                       side_effect=subprocess.TimeoutExpired('solver',.01)), \
                    self.assertRaisesRegex(APIContractError,'timeout'):
                request_native({},binary=binary,timeout=.01)
            for stdout,code in [('not json',0),('[]',0),('',2)]:
                with self.subTest(stdout=stdout,code=code), \
                        patch('hexudon.cpp_solver.subprocess.run',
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
                request_native({'operation':'simulate','game':game_to_wire(self.game),
                                'actions':actions},timeout=2)
        game=deepcopy(self.game)
        game['agents']=[{'id':'p','position':0,'fuel':0,'role':'patrol'}]
        with self.assertRaises(APIContractError):
            request_native({'operation':'simulate','game':game_to_wire(game),
                            'actions':{'p':[{'type':'move','to':1}]}},timeout=2)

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
        from benchmarks.compare import generate
        total_refuels=0
        for seed in range(12):
            game=generate(seed)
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

    def test_roles_reject_invalid_native_types(self):
        game=deepcopy(self.game)
        for agent in game['agents']:
            agent['role']='unknown'
        for types in ([],[True]*len(game['agents']),[2]*len(game['agents'])):
            with self.subTest(types=types), \
                    patch('hexudon.cpp_solver.request_native',return_value={'types':types}), \
                    self.assertRaisesRegex(APIContractError,'Invalid C\\+\\+ roles'):
                select_roles(game)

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

import json
import random
import unittest

from hexudon.cpp_solver import plan_day, select_roles
from hexudon.api import APIContractError, validate_post_body
from hexudon.profile import normalize_wire, substitute
from hexudon.wire import normalize_official


def board(*, agents=None, spots=None, road_conditions=None, steps=12,
          cap=6, terrain=None, seen=None):
    if terrain is None:
        terrain = ['plain'] * 64
    if agents is None:
        agents = [agent('p', 0, cap, 'patrol'),
                  agent('r', 63, -1, 'refuel'),
                  agent('q', 56, cap, 'patrol')]
    return {'width':8, 'height':8, 'terrain':terrain, 'spots':spots or [],
            'agents':agents, 'fuel_capacity':cap, 'steps':steps, 'day':1,
            'days':7, 'road_conditions':road_conditions or {},
            'seen_global':sorted(seen or ()), 'collected_day_types':[]}


def agent(agent_id, position, fuel, role):
    return {'id':agent_id, 'position':position, 'fuel':fuel, 'role':role}


def spot(cell, chain, stock):
    return {'cell':cell, 'chain':chain, 'stock':stock}


# RuleTests (Python-only logic tests) have been removed.
# All simulation logic is now owned by the C++ solver.
# Use NativeSolverTests in test_cpp_solver.py to verify C++ simulation rules.


class StrategyTests(unittest.TestCase):
    def test_uses_refuel_and_collects_diverse_types(self):
        g=board(agents=[agent('p',0,5,'patrol'),agent('q',7,5,'patrol'),
                        agent('r',63,-1,'refuel')],cap=5,steps=30,
                spots=[spot(9,'A',2),spot(14,'B',1),spot(27,'C',2),
                       spot(33,'D',2),spot(42,'E',1),spot(54,'F',2)])
        report=plan_day(g,trials=5,seconds=3)['report']
        self.assertTrue(report['valid_locally'])
        self.assertGreaterEqual(report['score']['servings'],3)

    def test_select_roles(self):
        agents=[agent(str(i),pos,8,'unknown') for i,pos in enumerate([0,7,56,63])]
        g=board(agents=agents,cap=8,steps=30,
                spots=[spot(9,'A',2),spot(21,'B',2),spot(37,'C',2)])
        assigned,_=select_roles(g,trials=2,seconds=3)
        self.assertIn(1, assigned)
        self.assertIn(0, assigned)

    def test_randomized_plans_always_locally_valid(self):
        for seed in range(20):
            rng=random.Random(seed)
            cells=[rng.choices(['plain','mountain','road'],weights=[70,10,20])[0]
                   for _ in range(64)]
            # Only choose positions on non-pond cells.
            locations=rng.sample(range(64),18)
            spots=[spot(c,str(i%7),rng.randint(1,3)) for i,c in enumerate(locations[:10])]
            for s in spots:
                cells[s['cell']]='plain'
            agents=[agent(str(i),locations[10+i],rng.randint(4,12) if i<3 else -1,
                          'patrol' if i<3 else 'refuel') for i in range(5)]
            g=board(agents=agents,spots=spots,cap=12,steps=rng.randint(15,45),
                    terrain=cells)
            report=plan_day(g,trials=3,seed=seed,seconds=1.5)['report']
            self.assertTrue(report['valid_locally'])


class AdapterTests(unittest.TestCase):
    def test_openapi_validation_uses_actual_schema_and_refs(self):
        spec = {'openapi':'3.1.0',
                'paths':{'/api/game/actions':{'post':{
                    'requestBody':{'content':{'application/json':{
                        'schema':{'$ref':'#/components/schemas/ActionPayload'}}}}}}},
                'components':{'schemas':{'ActionPayload':{
                    'type':'object','required':['game_id','actions'],
                    'properties':{'game_id':{'type':'string'},
                                  'actions':{'type':'array','items':{'type':'integer'}}},
                    'additionalProperties':False}}}}
        validate_post_body(spec,'/api/game/actions',{'game_id':'x','actions':[1,2]})
        with self.assertRaises(APIContractError):
            validate_post_body(spec,'/api/game/actions',{'game_id':'x','actions':'bad'})
        with self.assertRaises(APIContractError):
            validate_post_body(spec,'/not-a-real-endpoint',{'game_id':'x'})

    def test_day_two_missing_traffic_is_rejected(self):
        """The native model/grid rejects day 2+ without full road conditions."""
        terrain=['plain']*64
        terrain[10]='road'
        g=board(terrain=terrain,steps=12)
        g['day']=2
        with self.assertRaises(APIContractError):
            plan_day(g, seconds=.1)
        g['road_conditions']={'10':'congested'}
        plan_day(g, seconds=.1)

    def test_substitution_does_not_convert_lists_to_strings(self):
        template={'n':'$game_id','roles':'$agent_roles','count':2}
        self.assertEqual(substitute(template,{'game_id':'x','agent_roles':['patrol','refuel']}),
                         {'n':'x','roles':['patrol','refuel'],'count':2})
        with self.assertRaises(APIContractError):
            substitute({'bad':'$not_a_real_field'},{'game_id':'x'})

    def test_explicit_mapping(self):
        data={'meta':{'board':{'w':8,'h':8,'terrain':['plain']*64,
                               'spots':[{'cell':1,'chain':'A','stock':1}]}},
              'settings':{'fuel':6,'days':5}}
        day={'payload':{'vehicles':[{'id':'p','position':0,'role':'patrol','fuel':6}],
                        'steps':8,'day':1}}
        mapping={'normalized_fields':{'width':'config.meta.board.w',
                                      'height':'config.meta.board.h',
                                      'terrain':'config.meta.board.terrain',
                                      'spots':'config.meta.board.spots',
                                      'agents':'day.payload.vehicles',
                                      'fuel_capacity':'config.settings.fuel',
                                      'steps':'day.payload.steps',
                                      'day':'day.payload.day',
                                      'days':'config.settings.days'}}
        norm=normalize_wire(data,day,mapping)
        self.assertEqual(norm['width'],8)
        self.assertEqual(norm['spots'][0]['chain'],'A')


if __name__=='__main__':
    unittest.main()

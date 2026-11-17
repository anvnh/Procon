import json
import random
import unittest

from hexudon.model import Game, Spot, Agent, Command, normalize
from hexudon.grid import Grid
from hexudon.simulator import InvalidPlan, simulate
from hexudon.planner import plan_day, select_roles
from hexudon.api import substitute, normalize_wire, APIContractError, serialize_plan, validate_post_body


def board(*, agents=None, spots=None, road_conditions=None, steps=12,
          cap=6, terrain=None, seen=None):
    if terrain is None:
        terrain = ['plain'] * 64
    if agents is None:
        agents = [Agent('p', 0, cap, 'patrol'),
                  Agent('r', 63, -1, 'refuel'),
                  Agent('q', 56, cap, 'patrol')]
    return Game(8, 8, terrain, spots or [], agents, cap, steps,
                road_conditions=road_conditions or {}, seen_global=seen or set())


class RuleTests(unittest.TestCase):
    def test_hex_neighbors_are_symmetric(self):
        g = Grid(board())
        for cell in range(64):
            for neighbor in g.neighbors[cell]:
                self.assertIn(cell, g.neighbors[neighbor])
                self.assertNotEqual(cell, neighbor)
                self.assertLessEqual(len(g.neighbors[cell]), 6)
        self.assertEqual(set(g.neighbors[0]), {1,8,9})
        self.assertEqual(set(g.neighbors[8]), {0,9,16})

    def test_road_traffic_time_and_fuel_departure(self):
        terrain = ['plain']*64
        terrain[0] = 'road'
        terrain[1] = 'mountain'
        for condition, duration in [('smooth',1),('congested',2),('jam',4)]:
            g = board(terrain=terrain,road_conditions={0:condition},steps=7,
                      agents=[Agent('p',0,4,'patrol'),Agent('r',63,-1,'refuel')])
            g.day = 2
            steps = [Command('move',to=1),Command('move',to=2)]
            result = simulate(g, {'p':steps})
            self.assertEqual(result.agents[0].fuel,0)  # road 2 + mountain 2
            self.assertEqual(result.agents[0].position,2)
            self.assertEqual(Grid(g).times[0],duration)

    def test_pond_and_non_neighbor_rejected(self):
        terrain=['plain']*64
        terrain[1]='pond'
        g=board(terrain=terrain)
        with self.assertRaises(InvalidPlan):
            simulate(g,{'p':[Command('move',to=1)]})
        with self.assertRaises(InvalidPlan):
            simulate(g,{'p':[Command('move',to=42)]})

    def test_time_and_fuel_exceed_are_invalid(self):
        g = board(steps=1)
        with self.assertRaises(InvalidPlan):
            simulate(g,{'p':[Command('move',to=1)]})
        g = board(steps=3, cap=0)
        with self.assertRaises(InvalidPlan):
            simulate(g,{'p':[Command('move',to=1)]})

    def test_fuel_replenished_after_one_full_shared_wait_step(self):
        g=board(agents=[Agent('p',0,1,'patrol'),Agent('r',0,-1,'refuel')],
                steps=3,cap=6)
        act={'p':[Command('wait',steps=1),Command('move',to=1)]}
        sim=simulate(g,act)
        self.assertEqual(sim.agents[0].fuel,5)
        self.assertEqual(len(sim.refuels),1)
        self.assertEqual(sim.refuels[0][0],1)

    def test_stock_per_team_and_once_per_patrol_per_day(self):
        # Both patrols hit spot 1; only one can take it due stock=1.
        g=board(agents=[Agent('p',0,10,'patrol'),Agent('q',2,10,'patrol')],
                spots=[Spot(1,'A',1)],steps=8,cap=10)
        act={'p':[Command('move',to=1),Command('move',to=0),Command('move',to=1)],
             'q':[Command('move',to=1)]}
        sim=simulate(g,act)
        self.assertEqual(sim.servings,1)
        self.assertEqual(sim.day_types,{'A'})
        self.assertEqual(sim.final_stock[1],0)

    def test_starting_on_spot_does_not_count_as_arrival(self):
        g=board(agents=[Agent('p',1,6,'patrol')],
                spots=[Spot(1,'A',1)],steps=4)
        self.assertEqual(simulate(g,{'p':[Command('wait',steps=4)]}).servings,0)
        self.assertEqual(simulate(g,{'p':[Command('move',to=0),Command('move',to=1)]}).servings,1)

    def test_refuel_truck_does_not_pick_spots(self):
        g=board(agents=[Agent('r',0,-1,'refuel')],spots=[Spot(1,'A',1)])
        sim=simulate(g,{'r':[Command('move',to=1)]})
        self.assertEqual(sim.servings,0)
        self.assertEqual(sim.final_stock[1],1)

    def test_score_lexicographic(self):
        g=board(spots=[Spot(1,'A',1),Spot(9,'B',1)],seen={'A'})
        sim=simulate(g,{'p':[Command('move',to=1),Command('move',to=9)]})
        self.assertEqual(sim.score({'A'}),(1,2,2))


class StrategyTests(unittest.TestCase):
    def test_uses_refuel_and_collects_diverse_types(self):
        g=board(agents=[Agent('p',0,5,'patrol'),Agent('q',7,5,'patrol'),
                        Agent('r',63,-1,'refuel')],cap=5,steps=30,
                spots=[Spot(9,'A',2),Spot(14,'B',1),Spot(27,'C',2),
                       Spot(33,'D',2),Spot(42,'E',1),Spot(54,'F',2)])
        actions,report=plan_day(g,trials=5,seconds=3)
        self.assertTrue(report['valid_locally'])
        self.assertGreaterEqual(simulate(g,actions).servings,3)

    def test_select_roles(self):
        agents=[Agent(str(i),pos,8,'unknown') for i,pos in enumerate([0,7,56,63])]
        g=board(agents=agents,cap=8,steps=30,
                spots=[Spot(9,'A',2),Spot(21,'B',2),Spot(37,'C',2)])
        assigned,_=select_roles(g,trials=2,seconds=3)
        self.assertIn('refuel',[a.role for a in assigned.agents])
        self.assertIn('patrol',[a.role for a in assigned.agents])

    def test_randomized_plans_always_locally_valid(self):
        for seed in range(20):
            rng=random.Random(seed)
            cells=[rng.choices(['plain','mountain','road'],weights=[70,10,20])[0]
                   for _ in range(64)]
            # Only choose positions on non-pond cells.
            locations=rng.sample(range(64),18)
            spots=[Spot(c,str(i%7),rng.randint(1,3)) for i,c in enumerate(locations[:10])]
            for s in spots:
                cells[s.cell]='plain'
            agents=[Agent(str(i),locations[10+i],rng.randint(4,12) if i<3 else -1,
                          'patrol' if i<3 else 'refuel') for i in range(5)]
            g=board(agents=agents,spots=spots,cap=12,steps=rng.randint(15,45),
                    terrain=cells)
            actions,report=plan_day(g,trials=3,seed=seed,seconds=1.5)
            sim=simulate(g,actions)
            self.assertEqual(report['score']['servings'],sim.servings)
            self.assertEqual(report['score']['day_types'],len(sim.day_types))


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
        terrain=['plain']*64
        terrain[10]='road'
        g=board(terrain=terrain,steps=12)
        g.day=2
        with self.assertRaises(ValueError):
            Grid(g)
        g.road_conditions={10:'congested'}
        self.assertEqual(Grid(g).times[10],2)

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
        self.assertEqual(norm.width,8)
        self.assertEqual(norm.spots[0].chain,'A')


if __name__=='__main__':
    unittest.main()

"""Reproducible synthetic stress test. Not organizer leaderboard results.

Usage: python benchmarks/compare.py --maps 30 --output benchmarks/results.json
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import random
import sys
from collections import Counter
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from hexudon.model import Game, Agent, Spot, Command
from hexudon.grid import Grid
from hexudon.simulator import simulate
from hexudon.planner import plan_day


def generate(seed:int) -> Game:
    rng = random.Random(seed)
    w = h = 8
    terrain = [rng.choices(['plain','road','mountain'],[75,18,7])[0]
               for _ in range(w*h)]
    starts = [0,7,56,63]
    for c in starts:
        terrain[c] = 'plain'
    candidate = [i for i in range(w*h) if i not in starts and terrain[i] == 'plain']
    spots = [Spot(c, str(i % 9), rng.randint(1,2))
             for i,c in enumerate(rng.sample(candidate, 18))]
    agents = [Agent(str(i),p,10 if i < 3 else -1,
                    'patrol' if i < 3 else 'refuel') for i,p in enumerate(starts)]
    return Game(w,h,terrain,spots,agents,10,36)


def nearest_baseline(g:Game) -> dict:
    grid=Grid(g)
    commands={a.id:[] for a in g.agents}
    stock={s.cell:s.stock for s in g.spots}
    seen_global=set(g.seen_global)
    seen_day=set()
    for a in g.agents:
        if a.role!='patrol':
            commands[a.id]=[Command('wait',steps=g.steps)]
            continue
        pos,fuel,t=a.position,a.fuel,0
        local=set()
        while t<g.steps:
            routes=grid.fuel_routes(pos,fuel,g.steps-t)
            candidates=[]
            for s in g.spots:
                if stock[s.cell] < 1 or s.cell in local:
                    continue
                for route in routes.get(s.cell,[])[:1]:
                    new_global=int(s.chain not in seen_global)
                    new_day=int(s.chain not in seen_day)
                    score=(new_global,new_day,-route.time)
                    candidates.append((score,s,route))
            if not candidates:
                break
            score,s,route=max(candidates,key=lambda p:p[0])
            commands[a.id].extend(Command('move',to=c) for c in route.nodes[1:])
            # Accounting includes any encountered spots on this simple baseline.
            sm=g.spot_by_cell
            for x in route.nodes[1:]:
                if x in sm and x not in local:
                    local.add(x)
                    if stock[x]>0:
                        stock[x]-=1
                        seen_day.add(sm[x].chain)
                        seen_global.add(sm[x].chain)
            t+=route.time
            pos,fuel=route.nodes[-1],route.fuel
        if t<g.steps:
            commands[a.id].append(Command('wait',steps=g.steps-t))
    return commands


def run(num:int):
    records=[]
    wins=draws=losses=0
    for i in range(num):
        g=generate(i)
        base=simulate(g,nearest_baseline(g)).score(g.seen_global)
        a,rep=plan_day(g,trials=6,seed=i+10,seconds=2.0)
        our=simulate(g,a).score(g.seen_global)
        if our>base:wins+=1
        elif our==base:draws+=1
        else:losses+=1
        records.append({'seed':i,'nearest_no_refuel':base,'fuel_hubs':our})
    n=len(records)
    avg=lambda which,j:round(sum(record[which][j] for record in records)/n,2)
    return {'note':'Synthetic 8x8 maps; no server validation; baseline is nearest-neighbor without refuel.',
            'maps':n,'wins':wins,'ties':draws,'losses':losses,
            'average_score_baseline':[avg('nearest_no_refuel',j) for j in range(3)],
            'average_score_fuel_hubs':[avg('fuel_hubs',j) for j in range(3)],
            'records':records}


if __name__=='__main__':
    p=argparse.ArgumentParser()
    p.add_argument('--maps',type=int,default=30)
    p.add_argument('--output',default='benchmarks/results.json')
    x=p.parse_args()
    r=run(x.maps)
    Path(x.output).write_text(json.dumps(r,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    print({k:v for k,v in r.items() if k!='records'})

"""Reproducible native solver benchmark. Not organizer leaderboard results.

Usage: python benchmarks/compare.py --maps 30 --output benchmarks/results.json
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import random
import sys
sys.path.insert(0,str(Path(__file__).resolve().parent.parent))
from hexudon.cpp_solver import plan_day


def generate(seed:int) -> dict:
    rng = random.Random(seed)
    w = h = 8
    terrain = [rng.choices(['plain','road','mountain'],[75,18,7])[0]
               for _ in range(w*h)]
    starts = [0,7,56,63]
    for c in starts:
        terrain[c] = 'plain'
    candidate = [i for i in range(w*h) if i not in starts and terrain[i] == 'plain']
    spots = [{'cell':c, 'chain':str(i % 9), 'stock':rng.randint(1,2)}
             for i,c in enumerate(rng.sample(candidate, 18))]
    agents = [{'id':str(i), 'position':p, 'fuel':10 if i < 3 else -1,
               'role':'patrol' if i < 3 else 'refuel'}
              for i,p in enumerate(starts)]
    return {'width':w, 'height':h, 'terrain':terrain, 'spots':spots,
            'agents':agents, 'fuel_capacity':10, 'steps':36, 'day':1,
            'days':7, 'road_conditions':{}, 'seen_global':[],
            'collected_day_types':[]}


def run(num: int):
    import time
    records = []
    for seed in range(num):
        game = generate(seed)
        start = time.perf_counter()
        plan = plan_day(game, trials=6, seed=seed+10, seconds=2)
        report = plan['report']
        score = report.get('score', {})
        records.append({'seed': seed, 'score': [score.get('new_match_types', 0),
                                                 score.get('day_types', 0),
                                                 score.get('servings', 0)],
                        'wall_seconds': time.perf_counter()-start,
                        'layouts': report['candidate_layouts_checked']})
    return {'note': 'Synthetic maps, C++ solver; no server validation.',
            'maps': num, 'records': records}


if __name__ == '__main__':
    p = argparse.ArgumentParser()
    p.add_argument('--maps', type=int, default=10)
    p.add_argument('--output', default='/tmp/hexudon-benchmark.json')
    args = p.parse_args()
    if args.maps < 1:
        p.error('maps must be positive')
    result = run(args.maps)
    Path(args.output).write_text(json.dumps(result, indent=2)+'\n', encoding='utf-8')
    print('Saved native benchmark:', args.output)

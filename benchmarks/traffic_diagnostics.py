"""Replay official actions independently and diagnose coverage constraints."""

import argparse
from collections import Counter
from functools import lru_cache
import heapq
import json
from pathlib import Path

from benchmarks.alns import replay, score
from benchmarks.lookahead import verify_capture


def network(game, smooth=False):
    times = []
    adjacent = []
    for cell, terrain in enumerate(game['terrain']):
        status = 'smooth' if smooth else game['road_conditions'].get(str(cell), 'smooth')
        times.append({'plain': 2, 'mountain': 3, 'pond': 0,
                      'road': {'smooth': 1, 'congested': 2, 'jam': 4}[status]}[terrain])
        row, col = divmod(cell, game['width'])
        offsets = ([(-1, 0), (-1, 1), (0, 1), (1, 1), (1, 0), (0, -1)] if row % 2 == 0 else
                   [(-1, -1), (-1, 0), (0, 1), (1, 0), (1, -1), (0, -1)])
        neighbors = []
        for dr, dc in offsets:
            r, c = row + dr, col + dc
            if 0 <= r < game['height'] and 0 <= c < game['width']:
                target = r * game['width'] + c
                neighbors.append(target if game['terrain'][target] != 'pond' else None)
            else:
                neighbors.append(None)
        adjacent.append(neighbors)
    return times, adjacent


def trace(game, actions):
    times, adjacent = network(game)
    timelines = []
    for agent, row in zip(game['agents'], actions):
        cell, time = agent['position'], 0
        occupancy, commands, arrivals = [], [], {0: cell}
        for action in row:
            duration = -action if action < 0 else times[cell]
            target = cell if action < 0 else adjacent[cell][action]
            if duration <= 0 or target is None:
                raise ValueError('Invalid command in independent replay')
            commands.append((time, cell, duration, target, action >= 0))
            occupancy.extend([cell] * duration)
            cell, time = target, time + duration
            if action >= 0:
                arrivals[time] = cell
        if time != game['steps']:
            raise ValueError('Incorrect step count in independent replay')
        timelines.append((occupancy + [cell], commands, arrivals))

    spots = {s['cell']: s for s in game['spots']}
    stock = {cell: s['stock'] for cell, s in spots.items()}
    types, seen = set(game['collected_day_types']), set(game['seen_global'])
    fuel = [a['fuel'] for a in game['agents']]
    committed = [0] * len(fuel)
    spent = [0] * len(fuel)
    received = [0] * len(fuel)
    visited = [set() for _ in fuel]
    fuel_timeline = [[] for _ in fuel]
    refuels = []
    departures = [{t: (cell, duration) for t, cell, duration, _, move in line[1] if move}
                  for line in timelines]
    for t in range(game['steps'] + 1):
        for i, agent in enumerate(game['agents']):
            if agent['role'] != 'patrol':
                continue
            if t > 0 and t in timelines[i][2]:
                committed[i] = 0
            if t > 0:
                position = timelines[i][0][t]
                for j, other in enumerate(game['agents']):
                    if other['role'] == 'refuel' and timelines[j][0][t] == position:
                        refill = game['fuel_capacity'] - committed[i] - fuel[i]
                        if refill > 0:
                            received[i] += refill
                            fuel[i] += refill
                            refuels.append([t, agent['id'], other['id'], position])
                        break
            fuel_timeline[i].append(fuel[i])
            cell = timelines[i][2].get(t)
            if cell in spots and cell not in visited[i]:
                visited[i].add(cell)
                if stock[cell] > 0:
                    stock[cell] -= 1
                    types.add(spots[cell]['chain'])
                    seen.add(spots[cell]['chain'])
            if t in departures[i]:
                origin, _ = departures[i][t]
                cost = 1 if game['terrain'][origin] == 'plain' else 2
                fuel[i] -= cost
                committed[i] = cost
                spent[i] += cost
                if fuel[i] < 0:
                    raise ValueError('Fuel overdraft in independent replay')

    rows = []
    for i, (agent, (occupancy, commands, arrivals)) in enumerate(zip(game['agents'], timelines)):
        road_move = Counter()
        road_wait = Counter()
        for _, cell, duration, _, move in commands:
            if game['terrain'][cell] == 'road':
                (road_move if move else road_wait)[str(cell)] += duration
        move_steps = sum(duration for _, _, duration, _, move in commands if move)
        delay = sum(duration - 1 for _, cell, duration, _, move in commands
                    if move and game['terrain'][cell] == 'road')
        finish = max(t + duration for t, _, duration, _, move in commands if move) if len(arrivals) > 1 else 0
        meetings = [r for r in refuels if agent['id'] in r[1:3]]
        refuel_wait = sum(duration for t, cell, duration, _, move in commands if not move and
                          any(t < meeting[0] <= t + duration and cell == meeting[3] for meeting in meetings))
        rows.append({
            'id': agent['id'], 'role': agent['role'],
            'start_position': agent['position'], 'end_position': occupancy[-1],
            'start_fuel': agent['fuel'], 'end_fuel': fuel[i],
            'fuel_spent': spent[i], 'fuel_received': received[i],
            'moves': len(arrivals) - 1, 'movement_steps': move_steps,
            'waiting_steps': game['steps'] - move_steps,
            'trailing_wait_steps': game['steps'] - finish,
            'wait_intervals_with_refuel_steps': refuel_wait,
            'road_move_steps': road_move, 'road_wait_steps': road_wait,
            'congestion_delay_vs_smooth': delay, 'refuels': meetings,
            'visited_cells': sorted(visited[i]),
        })
    return {'rows': rows, 'types': sorted(types), 'global_types': sorted(seen), 'refuels': refuels,
            'servings': sum(s['stock'] - stock[s['cell']] for s in game['spots'])}, timelines, fuel_timeline


def distance_tables(game):
    times, adjacent = network(game)
    smooth, _ = network(game, smooth=True)
    gas = [1 if kind == 'plain' else 2 for kind in game['terrain']]

    @lru_cache(maxsize=None)
    def walk(source, metric):
        costs = (times, smooth, gas)[metric]
        dist = [1_000_000] * len(costs)
        dist[source] = 0
        queue = [(0, source)]
        while queue:
            cost, cell = heapq.heappop(queue)
            if cost != dist[cell]:
                continue
            for other in adjacent[cell]:
                if other is not None and cost + costs[cell] < dist[other]:
                    dist[other] = cost + costs[cell]
                    heapq.heappush(queue, (dist[other], other))
        return dist

    return walk


def refueling_detours(game, observation, timelines, walk):
    by_id = {agent['id']: i for i, agent in enumerate(game['agents'])}
    locations = {spot['cell'] for spot in game['spots']}
    details = []
    for time, patrol, tanker, meeting in observation['refuels']:
        occupancy, commands, arrivals = timelines[by_id[patrol]]
        earlier = max((t for t, cell in arrivals.items() if t <= time and cell in locations), default=0)
        later = min((t for t, cell in arrivals.items() if t >= time and cell in locations),
                    default=game['steps'])
        before, after = occupancy[earlier], occupancy[later]
        detour = walk(before, 0)[meeting] + walk(meeting, 0)[after] - walk(before, 0)[after]
        motion = sum(max(0, min(later, start + duration) - max(earlier, start))
                     for start, _, duration, _, move in commands if move)
        details.append({'step': time, 'patrol': patrol, 'tanker': tanker, 'cell': meeting,
                        'previous_spot_or_start': before, 'next_spot_or_end': after,
                        'minimum_via_detour_steps': detour, 'movement_steps_between_anchors': motion})
    return details


def missing_bounds(game, observation, timelines, levels, walk):
    counts = Counter(cell for row in observation['rows'] for cell in row['visited_cells'])
    misses = []
    for spot in game['spots']:
        if spot['chain'] in observation['types']:
            continue
        target = spot['cell']
        by_car = []
        for i, row in enumerate(observation['rows']):
            if row['role'] != 'patrol':
                continue
            _, _, arrivals = timelines[i]
            anchors = {0: row['start_position'], game['steps']: row['end_position']}
            earliest = {cell: t for t, cell in reversed(tuple(arrivals.items()))}
            anchors.update((earliest[cell], cell) for cell in row['visited_cells'] if counts[cell] == 1)
            for time, patrol, _, cell in observation['refuels']:
                if patrol == row['id']:
                    anchors[time] = cell
            windows = []
            points = sorted(anchors.items())
            for (start, a), (finish, b) in zip(points, points[1:]):
                needed = [walk(a, metric)[target] + walk(target, metric)[b] for metric in range(3)]
                windows.append((needed[0] - (finish - start), needed[1] - (finish - start),
                                needed[2] - levels[i][start], start, finish, a, b))
            best = min(windows)
            tail = walk(row['end_position'], 0)[target]
            tail_fuel = walk(row['end_position'], 2)[target]
            by_car.append({'patrol': row['id'], 'start_travel_steps': walk(row['start_position'], 0)[target],
                           'start_minimum_fuel': walk(row['start_position'], 2)[target],
                           'fixed_anchor_time_shortfall': best[0],
                           'fixed_anchor_smooth_shortfall': min(w[1] for w in windows),
                           'fuel_shortfall_at_best_time_window': best[2],
                           'shortfall_window': list(best[3:]),
                           'tail_travel_steps': tail, 'tail_minimum_fuel': tail_fuel,
                           'tail_reachable_lower_bound': tail <= row['trailing_wait_steps'] and
                                                        tail_fuel <= levels[i][game['steps'] - row['trailing_wait_steps']]})
        best_time = min(entry['fixed_anchor_time_shortfall'] for entry in by_car)
        best_smooth = min(entry['fixed_anchor_smooth_shortfall'] for entry in by_car)
        if best_time > 0 and best_smooth <= 0:
            evidence = 'congestion blocks a fixed-anchor time window that fits with smooth roads'
        elif best_time > 0:
            evidence = 'fixed-anchor time shortage persists with smooth roads'
        elif all(entry['fuel_shortfall_at_best_time_window'] > 0 for entry in by_car
                 if entry['fixed_anchor_time_shortfall'] <= 0):
            evidence = 'minimum fuel exceeds available fuel in the best time-feasible windows'
        else:
            evidence = 'a fixed-anchor insertion survives lower bounds, so test route ordering and exact fuel'
        misses.append({'brand': spot['chain'], 'cell': target, 'evidence': evidence, 'patrol_bounds': by_car})
    return misses


def diagnostics(states, days):
    output = []
    for game, expected in zip(states, days):
        observed, timelines, fuel = trace(game, expected['official_actions'])
        road = Counter()
        for row in observed['rows']:
            road.update(row['road_move_steps'])
            road.update(row['road_wait_steps'])
        checks = (road == expected['road_stay'],
                  observed['types'] == expected['day_types'],
                  observed['global_types'] == expected['match_types_after_day'],
                  observed['refuels'] == expected['refuels'],
                  observed['servings'] == expected['score']['servings'],
                  [(a['end_position'], a['end_fuel']) for a in observed['rows']] ==
                  [(a['position'], a['fuel']) for a in expected['end_agents']])
        if not all(checks):
            raise ValueError(f"Day {game['day']} differs from the independent simulator: {checks}")
        current = {str(cell): game['road_conditions'].get(str(cell), 'smooth')
                   for cell, kind in enumerate(game['terrain']) if kind == 'road'}
        previous = output[-1]['road_conditions'] if output else current
        transition = Counter(f'{previous[cell]} -> {condition}' for cell, condition in current.items())
        walk = distance_tables(game)
        output.append({
            'day': game['day'], 'steps': game['steps'], 'score': expected['score'],
            'road_conditions': current, 'road_counts': Counter(current.values()),
            'transitions': transition, 'road_history': game.get('road_history', []),
            'road_stay': road, 'most_occupied_roads': road.most_common(12),
            'agents': observed['rows'], 'official_actions': expected['official_actions'],
            'refueling_detours': refueling_detours(game, observed, timelines, walk),
            'missing': missing_bounds(game, observed, timelines, fuel, walk),
        })
    return output


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    inputs = parser.add_mutually_exclusive_group(required=True)
    inputs.add_argument('--capture', type=Path)
    inputs.add_argument('--fixture', type=Path)
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    if args.capture:
        initial, reference = verify_capture(args.capture, None)
        matrices = [day['official_actions'] for day in reference]
    else:
        fixture = json.loads(args.fixture.read_text(encoding='utf-8'))
        initial, matrices = fixture['game'], fixture['official_actions']
    states, days = replay(initial, matrices, None)
    detail = diagnostics(states, days)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps({'score': score(days), 'days': detail}, indent=2) + '\n',
                           encoding='utf-8')
    for day in detail:
        print(day['day'], [(m['brand'], m['cell'], m['evidence']) for m in day['missing']])


if __name__ == '__main__':
    main()

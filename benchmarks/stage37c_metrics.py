"""Measure recorded routes and static bounds without generating alternative plans."""

from collections import Counter

from benchmarks.traffic_diagnostics import distance_tables


CONDITIONS = ('smooth', 'congested', 'jam')
ROLES = ('patrol', 'refuel')
MOTION_FIELDS = ('moves', 'movement_steps', 'waiting_steps', 'trailing_wait_steps',
                 'fuel_spent', 'fuel_received', 'congestion_delay_vs_smooth')


def spot_outcomes(game, rows):
    patrols = [row for row in rows if row['role'] == 'patrol']
    visits = Counter(cell for row in patrols for cell in row['visited_cells'])
    outcomes = []
    for spot in game['spots']:
        cell, stock = spot['cell'], spot['stock']
        collected = min(stock, visits[cell])
        ceiling = min(stock, len(patrols))
        outcomes.append({'cell': cell, 'brand': spot['chain'], 'starting_stock': stock,
                         'distinct_patrol_visits': visits[cell], 'collected': collected,
                         'remaining_stock': stock - collected, 'serving_ceiling': ceiling,
                         'uncollected_within_ceiling': ceiling - collected})
    return outcomes


def insertion_bounds(game, rows, timelines, fuel_levels, spots, walk):
    """Screen unserved spot visits against independent shortest-time and fuel bounds."""
    candidates = {spot['cell']: {'fixed_anchor_window_patrols': 0, 'free_tail_patrols': 0}
                  for spot in spots if spot['uncollected_within_ceiling'] > 0}
    for row, (_, _, arrivals), levels in zip(rows, timelines, fuel_levels, strict=True):
        if row['role'] != 'patrol':
            continue
        visits = set(row['visited_cells'])
        first = {cell: time for time, cell in reversed(tuple(arrivals.items())) if cell in visits}
        anchors = {0: row['start_position'], game['steps']: row['end_position']}
        anchors.update((time, cell) for cell, time in first.items())
        points = sorted(anchors.items())
        refuels = [event[0] for event in row['refuels']]
        windows = [(start, origin, finish, target) for (start, origin), (finish, target)
                   in zip(points, points[1:]) if not any(start < time <= finish for time in refuels)]
        last_move = game['steps'] - row['trailing_wait_steps']
        for cell in candidates.keys() - visits:
            if any(walk(origin, 0)[cell] + walk(cell, 0)[target] <= finish - start
                   and walk(origin, 2)[cell] + walk(cell, 2)[target] <= levels[start]
                   for start, origin, finish, target in windows):
                candidates[cell]['fixed_anchor_window_patrols'] += 1
            terminal = row['end_position']
            if (walk(terminal, 0)[cell] <= row['trailing_wait_steps']
                    and walk(terminal, 2)[cell] <= levels[last_move]):
                candidates[cell]['free_tail_patrols'] += 1
    return candidates


def readiness(game, rows, walk):
    tankers = {row['end_position'] for row in rows if row['role'] == 'refuel'}
    patrols = []
    for row in rows:
        if row['role'] != 'patrol':
            continue
        cell, fuel = row['end_position'], row['end_fuel']
        min_fuel = min((walk(cell, 2)[tanker] for tanker in tankers), default=None)
        patrols.append({'id': row['id'], 'fuel': fuel, 'on_road': game['terrain'][cell] == 'road',
                        'with_tanker': cell in tankers, 'minimum_fuel_to_stationary_tanker': min_fuel,
                        'can_pay_for_departure': fuel >= (1 if game['terrain'][cell] == 'plain' else 2)})
    return {
        'patrol_fuel_total': sum(row['fuel'] for row in patrols),
        'patrol_fuel_minimum': min(row['fuel'] for row in patrols),
        'patrols_with_tanker': sum(row['with_tanker'] for row in patrols),
        'patrols_below_tanker_fuel_bound': sum(row['fuel'] < row['minimum_fuel_to_stationary_tanker']
                                               for row in patrols if row['minimum_fuel_to_stationary_tanker'] is not None),
        'patrols_unable_to_pay_for_departure': sum(not row['can_pay_for_departure'] for row in patrols),
        'agents_ending_on_roads': sum(game['terrain'][row['end_position']] == 'road' for row in rows),
        'patrols': patrols,
    }


def daily_metrics(game, observed, timelines, fuel_levels):
    rows = observed['rows']
    walk = distance_tables(game)
    spots = spot_outcomes(game, rows)
    bounds = insertion_bounds(game, rows, timelines, fuel_levels, spots, walk)
    for spot in spots:
        if spot['cell'] in bounds:
            spot.update(bounds[spot['cell']])
    roads = game['road_conditions']
    status_counts = Counter(roads.values())
    exposure = {name: {'road_cells': status_counts[name], 'movement_steps': 0, 'waiting_steps': 0,
                       'departures': 0} for name in CONDITIONS}
    for row, (_, commands, _) in zip(rows, timelines, strict=True):
        for cell, steps in row['road_move_steps'].items():
            exposure[roads[cell]]['movement_steps'] += steps
        for cell, steps in row['road_wait_steps'].items():
            exposure[roads[cell]]['waiting_steps'] += steps
        for _, cell, _, _, move in commands:
            if move and str(cell) in roads:
                exposure[roads[str(cell)]]['departures'] += 1
    return {
        'serving_ceiling': sum(spot['serving_ceiling'] for spot in spots),
        'uncollected_servings_within_ceiling': sum(spot['uncollected_within_ceiling'] for spot in spots),
        'starting_stock': sum(spot['starting_stock'] for spot in spots),
        'remaining_stock': sum(spot['remaining_stock'] for spot in spots),
        'refueling_events': len(observed['refuels']),
        'motion_by_role': {role: {key: sum(row[key] for row in rows if row['role'] == role)
                                 for key in MOTION_FIELDS} for role in ROLES},
        'agent_motion': [{key: row[key] for key in ('id', 'role', *MOTION_FIELDS)} for row in rows],
        'congestion_exposure': exposure,
        'terminal_readiness': readiness(game, rows, walk),
        'spots': spots,
    }


def search_summary(search, reference_seconds):
    timing = search['timing']
    return {**search, 'nominal_day_seconds': reference_seconds,
            'unused_solver_budget_seconds': round(timing['solver_budget_seconds'] - timing['solver_wall_seconds'], 6)}

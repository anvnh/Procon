"""HEXUDON fuel-aware rolling-horizon multi-agent planner.

No optimality guarantee. It searches stationary mobile-hub layouts and greedily
interleaves time/fuel-feasible patrol tours, with randomized tie-breaking.
Every candidate plan is checked by the independent rule simulator.
"""
from __future__ import annotations
from collections import defaultdict
from dataclasses import dataclass, field, replace
import itertools
import math
import random
import time
from .model import Game, Agent, Command
from .grid import Grid, Route
from .simulator import InvalidPlan, simulate


@dataclass
class Hub:
    truck: str
    cell: int
    arrive: int
    path: tuple[int, ...]


@dataclass
class PatrolState:
    agent: Agent
    pos: int
    fuel: int
    t: int = 0
    seen_cells: set[int] = field(default_factory=set)
    commands: list[Command] = field(default_factory=list)


@dataclass
class Proposal:
    agent: str
    legs: tuple[Route, ...]
    hub_wait: int
    elapsed: int
    remaining_fuel: int
    gain: tuple[int, int, int]
    visits: tuple[int, ...]
    utility: float
    station: Hub | None = None


def hex_distance(w: int, a: int, b: int) -> int:
    ar, ac = divmod(a, w)
    br, bc = divmod(b, w)
    aq = ac - (ar + (ar & 1)) // 2
    bq = bc - (br + (br & 1)) // 2
    return max(abs(aq - bq), abs(ar - br), abs(aq + ar - bq - br))


def _hub_candidates(game: Game, grid: Grid, truck: Agent, rng: random.Random,
                    top: int = 10) -> list[int]:
    dist, _ = grid.walk(truck.position, max_time=game.steps)
    possible = {truck.position}
    spot_cells = {s.cell for s in game.spots}
    for s in game.spots:
        possible.update(grid.neighbors[s.cell])
    # Include midpoints between geographically separated spots.
    for s in game.spots[:50]:
        possible.add(s.cell)
    seen_chains = set(game.seen_global)
    chains: dict[str, list[int]] = defaultdict(list)
    for s in game.spots:
        chains[s.chain].append(s.cell)
    ranked = []
    for x in possible:
        if x >= len(dist) or dist[x] > max(0, game.steps - 1):
            continue
        if game.terrain[x] == 'pond':
            continue
        coverage = 0.0
        for chain, cells in chains.items():
            d = min(hex_distance(game.width, x, s) for s in cells)
            weight = 3.0 if chain not in seen_chains else 1.0
            coverage += weight / (1 + d) ** 1.15
        # Low-fuel agents are an important source of emergency demand.
        for a in game.agents:
            if a.role == 'patrol' and a.fuel < game.fuel_capacity // 2:
                d = hex_distance(game.width, x, a.position)
                coverage += 5 / (1 + d)
        travel_penalty = 0.09 * dist[x]
        if x in spot_cells:
            travel_penalty += 0.3  # avoid unnecessary stock collisions
        ranked.append((coverage - travel_penalty + rng.random() * 0.004, x))
    ranked.sort(reverse=True)
    out = [truck.position]
    out.extend(x for _, x in ranked if x not in out)
    return out[:top]


def _hub_layouts(game: Game, grid: Grid, attempts: int, seed: int) -> list[list[Hub]]:
    trucks = [a for a in game.agents if a.role == 'refuel']
    if not trucks:
        return [[]]
    rng = random.Random(seed)
    candidate_cells = [_hub_candidates(game, grid, a, rng, top=12) for a in trucks]
    layouts = []
    seen = set()
    n = max(1, attempts)
    for trial in range(n * 3 + 2):
        occupied = []
        hubs = []
        for i, truck in enumerate(trucks):
            opts = candidate_cells[i]
            if trial == 0:
                chosen = opts[min(1, len(opts)-1)] if len(opts) > 1 else opts[0]
            elif trial == 1:
                chosen = opts[0]
            else:
                take = min(len(opts), 7)
                ranked = sorted(opts[:take], key=lambda x:
                                min((hex_distance(game.width, x, prev)
                                     for prev in occupied), default=100), reverse=True)
                chosen = ranked[rng.randrange(min(4, len(ranked)))]
            route = grid.walk_route(truck.position, chosen,
                                    max_time=max(0, game.steps - 1))
            if route is None:
                route = Route((truck.position,), 0, 0)
            hubs.append(Hub(truck.id, route.nodes[-1], route.time, route.nodes))
            occupied.append(route.nodes[-1])
        key = tuple(h.cell for h in hubs)
        if key not in seen:
            seen.add(key)
            layouts.append(hubs)
        if len(layouts) >= n:
            break
    if not layouts:
        return [[Hub(a.id, a.position, 0, (a.position,)) for a in trucks]]
    return layouts


def _visit_gain(game: Game, stock: dict[int, int], visited: set[int],
                global_types: set[str], day_types: set[str],
                legs: tuple[Route, ...]) -> tuple[tuple[int, int, int], tuple[int, ...]]:
    local_visited = set(visited)
    depleted = defaultdict(int)
    new_global = set()
    new_day = set()
    visits = []
    by_cell = game.spot_by_cell
    servings = 0
    for leg in legs:
        for cell in leg.nodes[1:]:
            if cell in local_visited or cell not in by_cell:
                continue
            local_visited.add(cell)
            visits.append(cell)
            if stock[cell] - depleted[cell] <= 0:
                continue
            depleted[cell] += 1
            servings += 1
            chain = by_cell[cell].chain
            if chain not in global_types:
                new_global.add(chain)
            if chain not in day_types:
                new_day.add(chain)
    return (len(new_global), len(new_day), servings), tuple(visits)


def _utility(gain: tuple[int, int, int], elapsed: int, remaining: int,
             initial_cap: int, rng: random.Random, risk: float) -> float:
    # Scale separation: a new match-long chain dominates day-only chains,
    # and a new day-only chain dominates incidental extra servings.
    base = 1_000_000 * gain[0] + 15_000 * gain[1] + 80 * gain[2]
    if not base:
        return -1e20
    fuel_penalty = 0.65 if remaining < min(2, initial_cap) else 1.0
    val = base / (1.0 + elapsed) ** 0.82
    val *= fuel_penalty * risk
    return val * (0.93 + 0.14 * rng.random())


def _route_moves(path: tuple[int, ...]) -> list[Command]:
    return [Command('move', to=c) for c in path[1:]]


def _candidate_for_agent(game: Game, grid: Grid, state: PatrolState,
                         hubs: list[Hub], full_hub_routes: dict[int, dict[int, list[Route]]],
                         stock: dict[int, int], global_types: set[str],
                         day_types: set[str], rng: random.Random,
                         deadline: float | None = None) -> Proposal | None:
    remaining_t = game.steps - state.t
    if remaining_t < 1:
        return None
    routes = grid.fuel_routes(state.pos, state.fuel, remaining_t,
                              deadline=deadline)
    spot_cells = game.spot_by_cell
    best: Proposal | None = None

    def consider(legs: tuple[Route, ...], extra_wait: int,
                 finish_fuel: int, hub: Hub | None = None):
        nonlocal best
        travel = sum(leg.time for leg in legs)
        elapsed = extra_wait + travel
        if elapsed < 1 or state.t + elapsed > game.steps:
            return
        gain, visits = _visit_gain(game, stock, state.seen_cells,
                                  global_types, day_types, legs)
        if not gain[2]:
            return
        # Prefer plans leaving fuel for the next decision, but never disallow
        # stranded agents: the refueler can relocate next day to rescue them.
        risk = 1.0
        if finish_fuel == 0 and state.t + elapsed < game.steps - 1:
            risk = 0.78
        utility = _utility(gain, elapsed, finish_fuel,
                           game.fuel_capacity, rng, risk)
        proposal = Proposal(state.agent.id, legs, extra_wait, elapsed,
                            finish_fuel, gain, visits, utility, hub)
        if best is None or proposal.utility > best.utility:
            best = proposal

    for spot_cell, spot in spot_cells.items():
        if deadline is not None and time.monotonic() > deadline:
            break
        if stock[spot_cell] <= 0 or spot_cell in state.seen_cells:
            continue
        for route in routes.get(spot_cell, []):
            consider((route,), 0, route.fuel)
        # Refuel en route at a tanker station. Reservation is guaranteed by
        # explicit stationary overlap, not an assumed instant-on-arrival refill.
        for hub in hubs:
            paths_to_hub = [Route((state.pos,), 0, state.fuel)] if state.pos == hub.cell \
                            else routes.get(hub.cell, [])
            if not paths_to_hub:
                continue
            from_hub = full_hub_routes[hub.cell].get(spot_cell, [])
            if not from_hub:
                continue
            for to_hub in paths_to_hub[:3]:
                arrival_t = state.t + to_hub.time
                if arrival_t >= game.steps:
                    continue
                # Must wait through a full step at/after both cars reach hub.
                wait = max(1, hub.arrive - arrival_t + 1)
                for onward in from_hub[:3]:
                    if state.t + to_hub.time + wait + onward.time > game.steps:
                        continue
                    consider((to_hub, onward), wait, onward.fuel, hub)
    return best


def _run_layout(game: Game, grid: Grid, hubs: list[Hub],
                seed: int, deadline: float | None = None) -> dict[str, list[Command]]:
    rng = random.Random(seed)
    commands = {a.id: [] for a in game.agents}
    for hub in hubs:
        commands[hub.truck].extend(_route_moves(hub.path))
        if game.steps > hub.arrive:
            commands[hub.truck].append(Command('wait', steps=game.steps - hub.arrive))
    states = {a.id: PatrolState(a, a.position, a.fuel)
              for a in game.agents if a.role == 'patrol'}
    stock = {s.cell: s.stock for s in game.spots}
    seen_global = set(game.seen_global)
    seen_day = set(game.collected_day_types)
    full_hub_routes = {h.cell: grid.fuel_routes(h.cell, game.fuel_capacity,
                                               game.steps, deadline=deadline)
                       for h in hubs}
    max_decisions = max(20, len(game.spots) * max(1, len(states)) + 16)
    for _ in range(max_decisions):
        if deadline is not None and time.monotonic() > deadline:
            break
        proposals = []
        for state in states.values():
            if deadline is not None and time.monotonic() > deadline:
                break
            p = _candidate_for_agent(game, grid, state, hubs, full_hub_routes,
                                     stock, seen_global, seen_day, rng, deadline)
            if p is not None:
                proposals.append(p)
        if not proposals:
            break
        best = max(proposals, key=lambda x: x.utility)
        state = states[best.agent]
        # Path to hub (if present), then explicitly wait, then leave hub.
        if best.station is None:
            state.commands.extend(_route_moves(best.legs[0].nodes))
        else:
            state.commands.extend(_route_moves(best.legs[0].nodes))
            state.commands.append(Command('wait', steps=best.hub_wait))
            state.commands.extend(_route_moves(best.legs[1].nodes))
        state.t += best.elapsed
        state.pos = best.legs[-1].nodes[-1]
        state.fuel = best.remaining_fuel
        for cell in best.visits:
            state.seen_cells.add(cell)
            if stock[cell] > 0:
                stock[cell] -= 1
                chain = game.spot_by_cell[cell].chain
                seen_global.add(chain)
                seen_day.add(chain)
        if not any(stock.values()):
            break
    for state in states.values():
        if state.t < game.steps:
            state.commands.append(Command('wait', steps=game.steps - state.t))
        commands[state.agent.id] = state.commands
    return commands


def plan_day(game: Game, trials: int = 6, seed: int = 42,
             seconds: float = 5.0) -> tuple[dict[str, list[Command]], dict]:
    """Return validated commands and report with exact lexicographic day score.

    Search time is best-effort, with at least one full candidate tried.
    No HTTP request is made.
    """
    if any(a.role == 'unknown' for a in game.agents):
        raise ValueError('roles unset; first run the roles command')
    grid = Grid(game)
    start = time.monotonic()
    deadline = start + max(0.01, seconds)
    layouts = _hub_layouts(game, grid, max(1, trials), seed)
    baseline = {a.id: [Command('wait', steps=game.steps)] for a in game.agents}
    baseline_sim = simulate(game, baseline)
    best = baseline
    best_sim = baseline_sim
    best_score = (*baseline_sim.score(game.seen_global), -10**9)
    tried = 0
    for idx, hubs in enumerate(layouts):
        if idx > 0 and time.monotonic() - start >= seconds:
            break
        try:
            actions = _run_layout(game, grid, hubs, seed + idx * 1021, deadline)
            sim = simulate(game, actions)
            # Prefer arriving in good fuel shape if collection scores are equal.
            future_fuel = sum(a.fuel for a in sim.agents if a.role == 'patrol')
            candidate_score = (*sim.score(game.seen_global), future_fuel)
            if candidate_score > best_score:
                best = actions
                best_sim = sim
                best_score = candidate_score
            tried += 1
        except InvalidPlan as exc:
            raise AssertionError('internal planner generated invalid actions') from exc
    return best, {
        'day': game.day,
        'score': {'new_match_types': best_score[0],
                  'day_types': len(best_sim.day_types),
                  'servings': best_sim.servings},
        'match_types_after_day': sorted(best_sim.global_types),
        'day_types': sorted(best_sim.day_types),
        'end_agents': [{'id': a.id, 'role': a.role, 'position': a.position,
                        'fuel': a.fuel} for a in best_sim.agents],
        'refuels': best_sim.refuels,
        'candidate_layouts_checked': tried,
        'optimizer_seconds': round(time.monotonic() - start, 3),
        'valid_locally': True,
    }


def select_roles(game: Game, trials: int = 3, seed: int = 17,
                 seconds: float = 9.0) -> tuple[Game, dict]:
    """Choose tanker IDs and counts, using short multi-layout rollout.

    Only to be used before team types are irreversibly registered.
    If roles are already fixed, returns them unchanged.
    """
    if all(a.role in ('patrol', 'refuel') for a in game.agents):
        return game, {'roles_fixed': True}
    n = len(game.agents)
    if n < 2:
        raise ValueError('needs at least 2 agents')
    spots = game.spots
    if not spots:
        assigned = game.clone(agents=[replace(a, role='patrol', fuel=game.fuel_capacity)
                                     for a in game.agents])
        return assigned, {'roles_fixed': False, 'reason': 'no spots'}
    dist_scores = sorted(((sum(hex_distance(game.width, a.position, s.cell)
                                for s in spots) / len(spots), i)
                          for i, a in enumerate(game.agents)))
    likely_tankers = [i for _, i in dist_scores[:min(n, 5)]]
    candidates: list[tuple[int, ...]] = []
    # Over an entire multi-day game, at least one refueler is normally needed.
    if game.fuel_capacity >= game.days * game.steps * 2:
        candidates.append(())
    for idx in likely_tankers[:min(3, len(likely_tankers))]:
        candidates.append((idx,))
    if n >= 5 and game.fuel_capacity <= game.steps * 2:
        for a, b in itertools.combinations(likely_tankers[:min(4, n)], 2):
            candidates.append((a, b))
    candidates = candidates[:10]
    best_game = None
    best_key = None
    records = []
    start = time.monotonic()
    for ix, tanker_ids in enumerate(candidates):
        if ix > 0 and time.monotonic() - start > seconds:
            break
        new_agents = []
        for i, agent in enumerate(game.agents):
            role = 'refuel' if i in tanker_ids else 'patrol'
            new_agents.append(replace(agent, role=role,
                                      fuel=game.fuel_capacity if role == 'patrol' else -1))
        variant = game.clone(agents=new_agents)
        projection = variant
        simulated_days = min(2, game.days - game.day + 1)
        daily_type_sum = servings_sum = 0
        for offset in range(simulated_days):
            actions, _ = plan_day(projection, trials=trials,
                                  seed=seed+ix+offset*103,
                                  seconds=max(0.5, seconds/max(1, len(candidates)*simulated_days)))
            sim = simulate(projection, actions)
            daily_type_sum += len(sim.day_types)
            servings_sum += sim.servings
            projected_roads = dict(projection.road_conditions)
            for cell, kind in enumerate(projection.terrain):
                if kind == 'road' and cell not in projected_roads:
                    projected_roads[cell] = 'smooth'
            projection = projection.clone(agents=sim.agents,
                     day=min(game.days, projection.day+1),
                     road_conditions=projected_roads,
                     seen_global=sim.global_types, collected_day_types=set())
        # The priority order is exactly the contest lexicographic scoring.
        # Traffic forecasts for the second day are approximate, however.
        key = (len(projection.seen_global - game.seen_global),
               daily_type_sum, servings_sum, -len(tanker_ids),
               sum(a.fuel for a in projection.agents if a.role == 'patrol'))
        records.append({'tankers': [game.agents[i].id for i in tanker_ids],
                        'two_day_projection_score': key[:3]})
        if best_key is None or key > best_key:
            best_game, best_key = variant, key
    if best_game is None:
        raise RuntimeError('role selection did not evaluate any candidate')
    return best_game, {'roles_fixed': False, 'candidates': records,
                       'selected_roles': {a.id: a.role for a in best_game.agents},
                       'selection_seconds': round(time.monotonic()-start, 3)}

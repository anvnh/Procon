"""Conservative, self-contained HEXUDON daily simulation / action validation.

We only credit refueling on an explicit full step of shared stationary presence,
which is a safe subset of the co-location rule. We do not assume that merely
starting a day already positioned on a spot automatically collects it.
"""
from __future__ import annotations
from dataclasses import dataclass
from collections import defaultdict
from .grid import Grid
from .model import Game, Agent, Command, Result


class InvalidPlan(ValueError):
    pass


@dataclass
class Timeline:
    positions: list[int]   # positions at integer times 0..steps
    busy: list[bool]       # moving for the step t..t+1
    departures: dict[int, int]  # time -> fuel cost
    arrivals: dict[int, int]    # time -> cell


def compile_timeline(game: Game, grid: Grid, agent: Agent,
                     commands: list[Command]) -> Timeline:
    pos = agent.position
    t = 0
    positions = [pos]
    busy = []
    departures = {}
    arrivals = {}
    for action in commands:
        if action.kind == 'move':
            if action.to is None or action.to not in grid.neighbors[pos]:
                raise InvalidPlan(f'{agent.id}: illegal neighbor move {pos} -> {action.to}')
            duration = grid.times[pos]
            if t + duration > game.steps:
                raise InvalidPlan(f'{agent.id}: move extends past day at step {t}')
            departures[t] = grid.fuels[pos] if agent.role == 'patrol' else 0
            for _ in range(duration - 1):
                positions.append(pos)
                busy.append(True)
            t += duration
            pos = action.to
            positions.append(pos)
            busy.append(True)
            arrivals[t] = pos
        elif action.kind == 'wait':
            if not isinstance(action.steps, int) or action.steps <= 0:
                raise InvalidPlan(f'{agent.id}: wait steps must be positive integer')
            if t + action.steps > game.steps:
                raise InvalidPlan(f'{agent.id}: wait extends past day')
            for _ in range(action.steps):
                positions.append(pos)
                busy.append(False)
            t += action.steps
        else:
            raise InvalidPlan(f'{agent.id}: unsupported action: {action.kind}')
    while t < game.steps:
        positions.append(pos)
        busy.append(False)
        t += 1
    if len(positions) != game.steps + 1 or len(busy) != game.steps:
        raise AssertionError('bug building action timeline')
    return Timeline(positions, busy, departures, arrivals)


def simulate(game: Game, actions: dict[str, list[Command]]) -> Result:
    if any(a.role == 'unknown' for a in game.agents):
        raise InvalidPlan('agent roles must be selected first')
    grid = Grid(game)
    if set(actions) - {a.id for a in game.agents}:
        raise InvalidPlan('commands refer to unknown agent IDs')
    timelines = {a.id: compile_timeline(game, grid, a, actions.get(a.id, []))
                 for a in game.agents}
    fuels = {a.id: a.fuel if a.role == 'patrol' else -1 for a in game.agents}
    stock = {s.cell: s.stock for s in game.spots}
    spot_map = game.spot_by_cell
    visited = {a.id: set() for a in game.agents}
    collected = defaultdict(int)
    day_types = set(game.collected_day_types)
    global_types = set(game.seen_global)
    refuels = []
    for t in range(game.steps + 1):
        # Agents arrive at this integer time, collecting at most one per spot/day/agent.
        for a in game.agents:
            if a.role != 'patrol':
                continue
            cell = timelines[a.id].arrivals.get(t)
            if cell is None or cell not in spot_map or cell in visited[a.id]:
                continue
            visited[a.id].add(cell)
            if stock[cell] > 0:
                stock[cell] -= 1
                collected[a.id] += 1
                chain = spot_map[cell].chain
                global_types.add(chain)
                day_types.add(chain)
        if t == game.steps:
            break
        # A move's fuel is charged at the start of the move, from the origin cell.
        for a in game.agents:
            cost = timelines[a.id].departures.get(t, 0)
            if cost:
                if fuels[a.id] < cost:
                    raise InvalidPlan(f'{a.id}: insufficient fuel at step {t}: '
                                      f'{fuels[a.id]} < {cost}')
                fuels[a.id] -= cost
        # Conservative refuel trigger: sharing a cell for a full nonmoving step.
        trucks = [a for a in game.agents if a.role == 'refuel'
                  and not timelines[a.id].busy[t]]
        for a in game.agents:
            if a.role != 'patrol' or timelines[a.id].busy[t]:
                continue
            here = timelines[a.id].positions[t]
            for truck in trucks:
                if timelines[truck.id].positions[t] == here:
                    if fuels[a.id] < game.fuel_capacity:
                        fuels[a.id] = game.fuel_capacity
                        refuels.append((t + 1, a.id, truck.id, here))
                    break
    end_agents = [Agent(a.id, timelines[a.id].positions[-1],
                        fuels[a.id], a.role) for a in game.agents]
    return Result(end_agents, global_types, day_types, sum(collected.values()),
                  dict(collected), visited, stock, refuels)


def commands_to_dict(game: Game, actions: dict[str, list[Command]]) -> list[dict]:
    """Neutral output; **not** asserted to match the organizer's POST schema."""
    grid = Grid(game)
    output = []
    for a in game.agents:
        commands = actions.get(a.id, [])
        timeline = compile_timeline(game, grid, a, commands)
        output.append({'id': a.id, 'role': a.role,
                       'commands': [c.as_dict() for c in commands],
                       'positions_by_step': timeline.positions})
    return output

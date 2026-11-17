"""HEXUDON's published JSON format: numeric enums, zero-based days, directions.

Sources: live /openapi.json and the Formats PDF linked by the technical slides.
Agent order is preserved throughout; IDs in the offline model are array indices.
"""
from __future__ import annotations

from .api import APIContractError
from .grid import Grid
from .model import Agent, Command, Game, Spot
from .simulator import simulate

TERRAINS = {0: 'plain', 1: 'road', 2: 'mountain', 3: 'pond'}
ROLES = {0: 'patrol', 1: 'refuel'}
TRAFFICS = {0: 'smooth', 1: 'congested', 2: 'jam'}
# Clockwise from upper-left. The even rows are shifted right.
EVEN_DIRECTIONS = ((-1, 0), (-1, 1), (0, 1), (1, 1), (1, 0), (0, -1))
ODD_DIRECTIONS = ((-1, -1), (-1, 0), (0, 1), (1, 0), (1, -1), (0, -1))


def _int(value, name: str, minimum: int = 0) -> int:
    if type(value) is not int or value < minimum:
        raise APIContractError(f'{name} must be an integer >= {minimum}')
    return value


def _enum(value, table: dict, name: str):
    _int(value, name)
    if value not in table:
        raise APIContractError(f'Unknown {name}: {value}')
    return table[value]


def team_snapshot(state: dict, team_id: str | None) -> dict:
    teams = state.get('teams')
    if not isinstance(teams, dict):
        raise APIContractError('GET /state must contain a teams object')
    if team_id is None:
        raise APIContractError('Set HEXUDON_TEAM_ID; it could not be read from the team JWT')
    team = teams.get(str(team_id))
    if not isinstance(team, dict):
        raise APIContractError(f'Your team {team_id} is absent from the server state')
    return team


def confirmed_types(state: dict, team_id: str | None) -> set[str]:
    types = team_snapshot(state, team_id).get('distinct_types')
    if not isinstance(types, list):
        raise APIContractError('Server team state is missing distinct_types history')
    return set(map(str, types))


def normalize_official(config: dict, day_data: dict | None = None,
                       *, seen_global: set[str] | None = None) -> Game:
    try:
        board = config.get('map')
        if config.get('board_withheld') or not isinstance(board, dict) or 'cells' not in board:
            raise APIContractError('The server has not published the board yet')
        width, height = _int(board['width'], 'width', 8), _int(board['height'], 'height', 8)
        rows = board['cells']
        if not isinstance(rows, list) or len(rows) != height or any(
                not isinstance(row, list) or len(row) != width for row in rows):
            raise APIContractError('map.cells must be a height x width matrix')
        terrain = [_enum(cell, TERRAINS, 'terrain') for row in rows for cell in row]
        schedule = config['daySteps']
        if not isinstance(schedule, list) or not schedule:
            raise APIContractError('daySteps must be a nonempty list')
        for step in schedule:
            _int(step, 'daySteps entry', 1)
        wire_day = _int(day_data['day'], 'day') if day_data is not None else 0
        if wire_day >= len(schedule):
            raise APIContractError('API day is outside daySteps (days are zero-based)')
        if wire_day > 0 and seen_global is None:
            raise APIContractError('Day 2+ requires server-confirmed distinct_types history')
        capacity = _int(config['fuelLimits'], 'fuelLimits', 1)
        starts = config['agents']
        if not isinstance(starts, list) or not 3 <= len(starts) <= 8:
            raise APIContractError('config.agents must contain 3..8 initial positions')
        spots = [Spot(_int(s['pos'], 'spot.pos'), str(_int(s['brand'], 'spot.brand')),
                      _int(s['stocks'], 'spot.stocks', 1)) for s in config['spots']]
        if day_data is None:
            agents = [Agent(str(i), _int(pos, 'agent start'), capacity, 'unknown')
                      for i, pos in enumerate(starts)]
            roads = {}
        else:
            items = day_data['agents']
            if not isinstance(items, list) or len(items) != len(starts):
                raise APIContractError('Day agent count does not match config agent order')
            agents = []
            for i, item in enumerate(items):
                role = _enum(item['kind'], ROLES, 'agent.kind')
                agents.append(Agent(str(i), _int(item['pos'], 'agent.pos'),
                                    _int(item['fuel'], 'agent.fuel') if role == 'patrol' else -1, role))
            roads = {}
            for item in day_data.get('traffics', []):
                cell = _int(item['pos'], 'traffic.pos')
                if cell in roads:
                    raise APIContractError('Duplicate traffic cell')
                roads[cell] = _enum(item['status'], TRAFFICS, 'traffic.status')
        game = Game(width, height, terrain, spots, agents, capacity, schedule[wire_day],
                    day=wire_day + 1, days=len(schedule), road_conditions=roads,
                    seen_global=set(seen_global or ()))
        Grid(game)  # In particular, every road must have a status on day 2+.
        return game
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, APIContractError):
            raise
        raise APIContractError(f'Invalid official game data: {exc}') from exc


def direction_destination(game: Game, cell: int, direction: int) -> int:
    if type(direction) is not int or not 0 <= direction <= 5:
        raise APIContractError('Move directions must be integers 0..5')
    row, col = divmod(cell, game.width)
    dr, dc = (EVEN_DIRECTIONS if row % 2 == 0 else ODD_DIRECTIONS)[direction]
    row, col = row + dr, col + dc
    if not 0 <= row < game.height or not 0 <= col < game.width:
        raise APIContractError('Direction moves outside the map')
    return row * game.width + col


def encode_actions(game: Game, actions: dict[str, list[Command]]) -> list[list[int]]:
    simulate(game, actions)
    grid = Grid(game)
    encoded = []
    for agent in game.agents:
        cell, elapsed = agent.position, 0
        commands = []
        for command in actions.get(agent.id, []):
            if command.kind == 'wait':
                if commands and commands[-1] < 0:
                    commands[-1] -= command.steps
                else:
                    commands.append(-command.steps)
                elapsed += command.steps
            else:
                for direction in range(6):
                    try:
                        target = direction_destination(game, cell, direction)
                    except APIContractError:
                        continue
                    if target == command.to:
                        commands.append(direction)
                        break
                else:
                    raise APIContractError(f'Cannot encode move {cell} -> {command.to}')
                elapsed += grid.times[cell]
                cell = command.to
        if elapsed < game.steps:
            wait = elapsed - game.steps
            if commands and commands[-1] < 0:
                commands[-1] += wait
            else:
                commands.append(wait)
        encoded.append(commands)
    return encoded


def decode_actions(game: Game, matrix: list[list[int]]) -> dict[str, list[Command]]:
    if not isinstance(matrix, list) or len(matrix) != len(game.agents):
        raise APIContractError('actions must have one command array per agent')
    grid = Grid(game)
    actions = {}
    for agent, row in zip(game.agents, matrix):
        if not isinstance(row, list):
            raise APIContractError('Each actions row must be an array')
        cell, elapsed, commands = agent.position, 0, []
        for value in row:
            if type(value) is not int:
                raise APIContractError('Commands must be integers')
            if value < 0:
                commands.append(Command('wait', steps=-value))
                elapsed -= value
            else:
                destination = direction_destination(game, cell, value)
                commands.append(Command('move', to=destination))
                elapsed += grid.times[cell]
                cell = destination
        if elapsed != game.steps:
            raise APIContractError(f'{agent.id}: actions must use exactly {game.steps} steps')
        actions[agent.id] = commands
    simulate(game, actions)
    return actions


def official_plan(game: Game, actions: dict, game_id: str) -> dict:
    return {'game_id': game_id, 'day': game.day - 1, 'actions': encode_actions(game, actions)}


def official_roles(game: Game, game_id: str) -> dict:
    if any(a.role not in ('patrol', 'refuel') for a in game.agents):
        raise APIContractError('Select roles before serializing agent types')
    return {'game_id': game_id, 'types': [0 if a.role == 'patrol' else 1 for a in game.agents]}

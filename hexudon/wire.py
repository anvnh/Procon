"""Adapters for HEXUDON's published HTTP JSON contract.

This module deliberately contains no game model or movement rules. It converts
server fields to plain JSON for the native solver and wraps native output for
POST requests. C++ owns validation, simulation, planning and action encoding.
"""
from __future__ import annotations

from .api import APIContractError

TERRAINS = {0: 'plain', 1: 'road', 2: 'mountain', 3: 'pond'}
ROLES = {0: 'patrol', 1: 'refuel'}
TRAFFICS = {0: 'smooth', 1: 'congested', 2: 'jam'}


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
                       *, seen_global: set[str] | None = None) -> dict:
    """Translate organizer fields into plain native-solver JSON."""
    try:
        board = config.get('map')
        if config.get('board_withheld') or not isinstance(board, dict) or 'cells' not in board:
            raise APIContractError('The server has not published the board yet')
        width = _int(board['width'], 'width', 8)
        height = _int(board['height'], 'height', 8)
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
        raw_spots = config['spots']
        if not isinstance(raw_spots, list):
            raise APIContractError('config.spots must be an array')
        spots = [
            {'cell': _int(item['pos'], 'spot.pos'),
             'chain': str(_int(item['brand'], 'spot.brand')),
             'stock': _int(item['stocks'], 'spot.stocks', 1)}
            for item in raw_spots
        ]
        if day_data is None:
            agents = [
                {'id': str(i), 'position': _int(pos, 'agent start'),
                 'fuel': capacity, 'role': 'unknown'}
                for i, pos in enumerate(starts)
            ]
            roads = {}
        else:
            items = day_data['agents']
            if not isinstance(items, list) or len(items) != len(starts):
                raise APIContractError('Day agent count does not match config agent order')
            agents = []
            for i, item in enumerate(items):
                role = _enum(item['kind'], ROLES, 'agent.kind')
                agents.append({
                    'id': str(i), 'position': _int(item['pos'], 'agent.pos'),
                    'fuel': _int(item['fuel'], 'agent.fuel') if role == 'patrol' else -1,
                    'role': role,
                })
            roads = {}
            traffics = day_data.get('traffics', [])
            if not isinstance(traffics, list):
                raise APIContractError('day.traffics must be an array')
            for item in traffics:
                cell = _int(item['pos'], 'traffic.pos')
                key = str(cell)
                if key in roads:
                    raise APIContractError('Duplicate traffic cell')
                roads[key] = _enum(item['status'], TRAFFICS, 'traffic.status')
        return {
            'width': width, 'height': height, 'terrain': terrain, 'spots': spots,
            'agents': agents, 'fuel_capacity': capacity, 'steps': schedule[wire_day],
            'day': wire_day + 1, 'days': len(schedule), 'road_conditions': roads,
            'seen_global': sorted(seen_global or ()), 'collected_day_types': [],
        }
    except (KeyError, TypeError, ValueError) as exc:
        if isinstance(exc, APIContractError):
            raise
        raise APIContractError(f'Invalid official game data: {exc}') from exc


def official_plan(game: dict, plan: dict, game_id: str) -> dict:
    day = game.get('day')
    matrix = plan.get('official_actions')
    if type(day) is not int or day < 1 or not isinstance(matrix, list):
        raise APIContractError('Native plan is missing day or official_actions')
    return {'game_id': game_id, 'day': day - 1, 'actions': matrix}


def official_roles(types: list[int], game_id: str) -> dict:
    if not isinstance(types, list) or any(type(kind) is not int or kind not in (0, 1)
                                          for kind in types):
        raise APIContractError('Native role selection returned invalid agent types')
    return {'game_id': game_id, 'types': types}


def commands_to_dict(game: dict, commands: dict) -> list[dict]:
    """Format native neutral commands for human-readable offline output."""
    output = []
    agents = game.get('agents', [])
    if not isinstance(agents, list) or not isinstance(commands, dict):
        raise APIContractError('Invalid native game/command output')
    for agent in agents:
        if not isinstance(agent, dict) or not isinstance(agent.get('id'), str):
            raise APIContractError('Invalid agent in normalized native input')
        agent_id = agent['id']
        row = commands.get(agent_id)
        if not isinstance(row, list):
            raise APIContractError(f'Native commands missing agent {agent_id}')
        output.append({'id': agent_id, 'role': agent.get('role'),
                       'commands': row, 'positions_by_step': []})
    return output

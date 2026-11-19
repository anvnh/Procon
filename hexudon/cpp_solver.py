"""JSON subprocess bridge; all game-domain objects live in C++."""
from __future__ import annotations

from copy import deepcopy
import json
import math
from pathlib import Path
import subprocess
import time

from .api import APIContractError

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BINARY = ROOT / 'build' / 'hexudon_solver'


def binary_path(binary: str | Path | None = None) -> Path:
    path = Path(binary).expanduser() if binary else DEFAULT_BINARY
    if not path.is_absolute():
        path = ROOT / path
    if not path.is_file():
        raise APIContractError(
            f'C++ solver not found: {path}. Build it with: sh cpp/build.sh')
    return path.resolve()


def game_to_wire(game: dict) -> dict:
    """Prepare plain JSON transport; native parse_game owns model validation."""
    if not isinstance(game, dict):
        raise APIContractError('Native game input must be a JSON object')
    data = deepcopy(game)
    data.setdefault('road_conditions', {})
    data.setdefault('seen_global', [])
    data.setdefault('collected_day_types', [])
    return data


def request_native(request: dict, *, binary=None, timeout: float) -> dict:
    path = binary_path(binary)
    try:
        result = subprocess.run(
            [str(path)], input=json.dumps(request, ensure_ascii=True),
            capture_output=True, text=True, encoding='utf-8', timeout=timeout,
            check=False)
    except subprocess.TimeoutExpired as exc:
        raise APIContractError(
            f'C++ solver exceeded its {timeout:g}s process timeout; no plan accepted') from exc
    except OSError as exc:
        raise APIContractError(f'Cannot execute C++ solver {path}: {exc}') from exc
    if result.returncode:
        raise APIContractError(
            f'C++ solver failed ({result.returncode}): {result.stderr[:1000]}')
    try:
        data = json.loads(result.stdout)
    except (ValueError, TypeError) as exc:
        raise APIContractError('C++ solver returned invalid JSON') from exc
    if not isinstance(data, dict):
        raise APIContractError('C++ solver response must be an object')
    return data


def _budget(trials: int, seconds: float) -> None:
    if type(trials) is not int or not 1 <= trials <= 100000:
        raise ValueError('C++ trials must be between 1 and 100000')
    if not math.isfinite(seconds) or not 0 < seconds <= 86400:
        raise ValueError('C++ seconds must be positive and <= 86400')


def validate_game(game: dict, *, binary=None, timeout: float = 5.0) -> None:
    data = request_native({'operation': 'validate', 'game': game_to_wire(game)},
                          binary=binary, timeout=timeout)
    if data.get('valid') is not True:
        raise APIContractError('C++ rejected the normalized game model')


def fallback_roles(agent_count: int, *, binary=None) -> list[int]:
    data = request_native({'operation': 'fallback_roles', 'agent_count': agent_count},
                          binary=binary, timeout=5.0)
    types = data.get('types')
    if (not isinstance(types, list) or len(types) != agent_count or
            any(type(kind) is not int or kind not in (0, 1) for kind in types)):
        raise APIContractError('C++ returned invalid fallback agent types')
    return types


def collection_bounds(spots: list[dict], patrols: int | None, days: int,
                      *, binary=None) -> dict:
    native_spots = []
    for spot in spots:
        if not isinstance(spot, dict):
            raise APIContractError('Every config spot must be an object')
        brand, stock = spot.get('brand'), spot.get('stocks')
        if (isinstance(brand, bool) or not isinstance(brand, (int, str)) or
                type(stock) is not int or stock < 0):
            raise APIContractError('Every config spot must have a brand and nonnegative stocks')
        native_spots.append({'brand': str(brand), 'stock': stock})
    data = request_native({'operation': 'collection_bounds', 'spots': native_spots,
                           'patrols': -1 if patrols is None else patrols,
                           'days': days}, binary=binary, timeout=5.0)
    if (type(data.get('max_types')) is not int or
            type(data.get('spot_count')) is not int or
            (data.get('upper_bound') is not None and type(data['upper_bound']) is not int)):
        raise APIContractError('C++ returned invalid collection bounds')
    return data


def plan_day(game: dict, trials: int = 6, seed: int = 42,
             seconds: float = 5.0, *, binary=None) -> dict:
    """Return native commands, official matrix and report as one plain object."""
    _budget(trials, seconds)
    start = time.monotonic()
    data = request_native({
        'operation': 'plan', 'game': game_to_wire(game), 'trials': trials,
        'seed': seed % (2**31), 'seconds': seconds,
    }, binary=binary, timeout=seconds + .5)
    try:
        commands = data['actions']
        official = data['official_actions']
        report = data['report']
        agents = game.get('agents')
        ids = {agent['id'] for agent in agents}
        if (not isinstance(commands, dict) or set(commands) != ids or
                not all(isinstance(row, list) for row in commands.values())):
            raise ValueError('commands must contain exactly the game agent IDs')
        if not isinstance(official, list) or len(official) != len(ids) or not all(
                isinstance(row, list) and all(type(value) is int for value in row)
                for row in official):
            raise ValueError('official_actions must contain one integer row per agent')
        if not isinstance(report, dict) or not isinstance(report.get('score'), dict):
            raise ValueError('report.score must be an object')
        report.update(solver='cpp', valid_locally=True, validated_by='cpp',
                      bridge_seconds=round(time.monotonic() - start, 6))
    except (KeyError, TypeError, ValueError) as exc:
        raise APIContractError(f'Invalid C++ plan: {exc}') from exc
    return {'commands': commands, 'official_actions': official, 'report': report}


def rollout(game: dict, trials: int = 6, seed: int = 42,
            seconds: float = 5.0, *, binary=None) -> dict:
    _budget(trials, seconds)
    day, days = game.get('day'), game.get('days')
    if type(day) is not int or type(days) is not int or not 1 <= day <= days:
        raise APIContractError('Normalized game requires valid integer day and days')
    remaining_days = days - day + 1
    data = request_native({
        'operation': 'rollout', 'game': game_to_wire(game), 'trials': trials,
        'seed': seed % (2**31), 'seconds': seconds,
    }, binary=binary, timeout=seconds * remaining_days + .5)
    required = ('new_match_types', 'sum_daily_types', 'total_servings',
                'daily_reports', 'projected_road_conditions')
    if (any(key not in data for key in required) or
            any(type(data[key]) is not int for key in required[:3]) or
            not isinstance(data['daily_reports'], list) or
            not isinstance(data['projected_road_conditions'], dict)):
        raise APIContractError('C++ returned invalid rollout data')
    return data


def select_roles(game: dict, trials: int = 3, seed: int = 17,
                 seconds: float = 9.0, *, binary=None) -> tuple[list[int], dict]:
    """Return native role enum values; no Python Game object is constructed."""
    _budget(trials, seconds)
    agents = game.get('agents') if isinstance(game, dict) else None
    if not isinstance(agents, list):
        raise APIContractError('Native game input is missing agents')
    roles = [agent.get('role') if isinstance(agent, dict) else None for agent in agents]
    if all(role in ('patrol', 'refuel') for role in roles):
        validate_game(game, binary=binary, timeout=min(seconds + .5, 5.0))
        return [0 if role == 'patrol' else 1 for role in roles], {'roles_fixed': True}
    data = request_native({
        'operation': 'roles', 'game': game_to_wire(game), 'trials': trials,
        'seed': seed % (2**31), 'seconds': seconds,
    }, binary=binary, timeout=seconds + .5)
    try:
        types = data['types']
        if (not isinstance(types, list) or len(types) != len(agents) or
                any(type(kind) is not int or kind not in (0, 1) for kind in types)):
            raise ValueError('invalid native agent types')
        report = data['report']
        if not isinstance(report, dict):
            raise ValueError('invalid native role report')
    except (KeyError, TypeError, ValueError) as exc:
        raise APIContractError(f'Invalid C++ roles: {exc}') from exc
    return types, report


def simulate_official(game: dict, matrix: list[list[int]], *, binary=None,
                      timeout: float = 5.0) -> dict:
    return request_native({'operation': 'simulate_official',
                           'game': game_to_wire(game),
                           'official_actions': matrix},
                          binary=binary, timeout=timeout)

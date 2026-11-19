"""Optional legacy server-profile field mapping.

The official organizer contract belongs in wire.py. This module isolates custom
profile templates from the HTTP client in api.py.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from .api import APIContractError


def pointer(obj: Any, path: str) -> Any:
    """Simple explicit dot path access, e.g. map.cells or teams.0.agents."""
    if path in ('', '$', '.'):
        return obj
    current = obj
    for part in path.removeprefix('$.').split('.'):
        if isinstance(current, list):
            current = current[int(part)]
        elif isinstance(current, dict) and part in current:
            current = current[part]
        else:
            raise APIContractError(f'JSON pointer {path!r}: missing segment {part!r}')
    return current


def substitute(template: Any, variables: dict[str, Any]) -> Any:
    """Replace $variable placeholders while preserving JSON value types."""
    if isinstance(template, str) and template.startswith('$'):
        key = template[1:]
        if key not in variables:
            raise APIContractError(f'unknown API template placeholder ${key}')
        return variables[key]
    if isinstance(template, list):
        return [substitute(item, variables) for item in template]
    if isinstance(template, dict):
        return {key: substitute(value, variables) for key, value in template.items()}
    return template


def normalize_wire(config: dict, day_data: dict, profile: dict,
                   seen_global: list[str] | None = None) -> dict:
    fields = profile.get('normalized_fields')
    if not isinstance(fields, dict):
        raise APIContractError('API profile missing normalized_fields mapping')
    combined = {'config': config, 'day': day_data}
    required = ['width', 'height', 'terrain', 'spots', 'agents',
                'fuel_capacity', 'steps', 'day', 'days']
    for key in required:
        if key not in fields:
            raise APIContractError('normalized_fields missing required mapping: ' + key)
    normalized = {
        name: pointer(combined, path) if isinstance(path, str) else path
        for name, path in fields.items()
    }
    for collection, field_paths in profile.get('item_field_paths', {}).items():
        if collection not in ('agents', 'spots'):
            raise APIContractError('item_field_paths permits only agents/spots')
        if not isinstance(normalized.get(collection), list):
            raise APIContractError(collection + ' is not a list')
        normalized[collection] = [
            {destination: pointer(item, source) if isinstance(source, str) else source
             for destination, source in field_paths.items()}
            for item in normalized[collection]
        ]
    enum_maps = profile.get('enum_mappings', {})
    if 'terrain' in enum_maps:
        table = enum_maps['terrain']
        normalized['terrain'] = [table.get(str(value), value)
                                 for value in normalized['terrain']]
    for name, table in (('agents', enum_maps.get('roles', {})),
                        ('spots', enum_maps.get('chains', {}))):
        value_key = 'role' if name == 'agents' else 'chain'
        if table:
            for item in normalized[name]:
                if value_key in item:
                    item[value_key] = table.get(str(item[value_key]), item[value_key])
    roads = normalized.get('road_conditions')
    if isinstance(roads, list):
        if len(roads) == len(normalized['terrain']):
            roads = {index: value for index, value in enumerate(roads)
                     if normalized['terrain'][index] == 'road'}
        elif all(isinstance(item, dict) for item in roads):
            fields = profile.get('road_item_fields',
                                 {'cell':'cell', 'condition':'condition'})
            roads = {int(pointer(item, fields['cell'])):
                     pointer(item, fields['condition']) for item in roads}
        else:
            raise APIContractError('road_conditions list must align with terrain '
                                   'or contain objects with configured cell/condition')
    if roads is not None:
        enum_roads = enum_maps.get('road_states', {})
        normalized['road_conditions'] = {
            int(key): enum_roads.get(str(value), value) for key, value in roads.items()}
    if seen_global is not None:
        normalized['seen_global'] = list(seen_global)
    normalized.setdefault('road_conditions', {})
    normalized.setdefault('seen_global', [])
    normalized.setdefault('collected_day_types', [])
    return normalized


def serialize_plan(game: dict, plan: dict, game_id: str,
                   team_id: str | None, profile: dict):
    from .wire import commands_to_dict
    commands = plan.get('commands')
    report = plan.get('report')
    if not isinstance(commands, dict):
        raise APIContractError('Native plan is missing its commands object')
    if not isinstance(report, dict):
        raise APIContractError('Native plan is missing its report object')
    plans = commands_to_dict(game, commands)
    agents = game.get('agents', [])
    values = {
        'game_id': game_id, 'team_id': team_id, 'day': game.get('day'),
        'agent_roles': [agent.get('role') for agent in agents],
        'roles_by_id': {agent.get('id'):agent.get('role') for agent in agents},
        'roles_with_ids': [{'id':agent.get('id'), 'type':agent.get('role')}
                           for agent in agents],
        'plans': plans,
        'commands_by_id': {agent['id']:agent['commands'] for agent in plans},
        'positions_by_id': {agent['id']:agent['positions_by_step'] for agent in plans},
        'move_destinations_by_id': {
            agent['id']:[command['to'] for command in agent['commands']
                         if command['type'] == 'move'] for agent in plans},
        'report': report,
    }
    if 'actions_body' not in profile:
        raise APIContractError('API profile missing actions_body template')
    return substitute(profile['actions_body'], values)


def serialize_roles(game: dict, game_id: str, team_id: str | None, profile: dict):
    agents = game.get('agents', [])
    values = {
        'game_id': game_id, 'team_id': team_id,
        'agent_roles': [agent.get('role') for agent in agents],
        'roles_by_id': {agent.get('id'):agent.get('role') for agent in agents},
        'roles_with_ids': [{'id':agent.get('id'), 'type':agent.get('role')}
                           for agent in agents],
    }
    if 'roles_body' not in profile:
        raise APIContractError('API profile missing roles_body template')
    return substitute(profile['roles_body'], values)


def game_query(profile: dict, which: str, game_id: str, team_id: str | None,
               mode: str):
    composite = game_id if mode == 'active' else f'{game_id}:{team_id}'
    if mode == 'practice' and not team_id:
        raise APIContractError('practice requires --team-id for game_id:team_id')
    values = {'game_id':game_id, 'team_id':team_id, 'practice_game_id':composite}
    field = which + '_query'
    if field not in profile:
        raise APIContractError(f'API profile requires {field} mapping')
    return substitute(profile[field], values)


def load_profile(path: str | Path) -> dict:
    profile = json.loads(Path(path).read_text(encoding='utf-8'))
    if profile.get('verified_against_openapi') is not True:
        raise APIContractError('API profile is UNVERIFIED. Check request/response '
                               'fields against live Swagger, then set '
                               'verified_against_openapi=true.')
    return profile

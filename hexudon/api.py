"""HTTP client, live OpenAPI validation and optional legacy custom adapters.

The built-in official JSON codec is in wire.py; match orchestration is in runner.py.
"""
from __future__ import annotations
import json
from email.utils import parsedate_to_datetime
from pathlib import Path
import time
from typing import Any

BASE_URL = 'https://hexudon.hairbui76.id.vn'
CONFIG = '/api/game/config'
DAY = '/api/game/day'
ROLES = '/api/game/agent-types'
ACTIVE_ACTIONS = '/api/game/actions'
PRACTICE_ACTIONS = '/api/game/practice/actions'
PRACTICE_RESET = '/api/game/practice/reset'
PRACTICE_PEER = '/api/game/practice/peer'
PRACTICE_COPY = '/api/game/practice/copy'
STATE = '/api/game/state'
RESULT = '/api/game/result'
REPLAY = '/api/game/replay'
ACTIONS_HISTORY = '/api/game/actions'


class APIContractError(RuntimeError):
    pass


class APIHTTPError(APIContractError):
    def __init__(self, message, *, status_code, method, retry_after=None):
        super().__init__(message)
        self.status_code = status_code
        self.method = method
        self.retry_after = retry_after


class APITransportError(APIContractError):
    def __init__(self, message, *, method):
        super().__init__(message)
        self.method = method


def _json_dumps(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, indent=2)


class Client:
    def __init__(self, base_url: str = BASE_URL, token: str | None = None,
                 timeout: float = 15, auth_header: str = 'Authorization',
                 auth_scheme: str = 'Bearer'):
        import requests
        self.session = requests.Session()
        self.base_url = base_url.rstrip('/')
        self.timeout = timeout
        self._token = token
        self.clock_offset = 0.0
        self.session.headers['Accept'] = 'application/json'
        if token:
            self.session.headers[auth_header] = (
                (auth_scheme + ' ' if auth_scheme else '') + token)

    def request(self, method: str, endpoint: str, *, params=None, body=None):
        if method not in ('GET', 'POST'):
            raise ValueError('API client supports only GET/POST')
        import requests
        try:
            # POST is deliberately never retried after an uncertain network result.
            response = self.session.request(method, self.base_url + endpoint,
                                            params=params, json=body,
                                            timeout=self.timeout)
        except requests.RequestException as exc:
            raise APITransportError(f'{method} {endpoint}: network error ({type(exc).__name__})',
                                    method=method) from exc
        if response.headers.get('Date'):
            try:
                self.clock_offset = parsedate_to_datetime(response.headers['Date']).timestamp() - time.time()
            except (ValueError, TypeError, OverflowError):
                pass
        try:
            payload = response.json()
        except ValueError:
            payload = {'text': response.text[:2000]}
        if not response.ok:
            detail = _json_dumps(payload)
            if self._token:
                detail = detail.replace(self._token, '[REDACTED]')
            try:
                retry_after = float(response.headers.get('Retry-After', '0'))
            except ValueError:
                retry_after = None
            raise APIHTTPError(f'{method} {endpoint} returned HTTP {response.status_code}: {detail[:1200]}',
                               status_code=response.status_code, method=method,
                               retry_after=retry_after)
        if not isinstance(payload, dict):
            raise APIContractError(f'{method} {endpoint} must return a JSON object')
        if 'text' in payload and response.headers.get('Content-Type', '').split(';')[0] != 'application/json':
            raise APIContractError(f'{method} {endpoint} returned non-JSON content')
        return payload

    def server_now(self):
        return time.time() + self.clock_offset

    def openapi(self):
        return self.request('GET', '/openapi.json')


def schema_endpoint_details(openapi: dict, wanted: list[str] | None = None) -> dict:
    """Inspect OpenAPI without making a game-changing API call."""
    if wanted is None:
        wanted = [CONFIG, DAY, ROLES, ACTIVE_ACTIONS, PRACTICE_ACTIONS]
    endpoints = {}
    for endpoint in wanted:
        for method, meta in openapi.get('paths', {}).get(endpoint, {}).items():
            if method.lower() not in ('get', 'post'):
                continue
            endpoints[f'{method.upper()} {endpoint}'] = {
                'summary': meta.get('summary'),
                'parameters': meta.get('parameters', []),
                'requestBody': meta.get('requestBody'),
                'responses': meta.get('responses'),
            }
    return {'api_title': openapi.get('info', {}).get('title'),
            'endpoints': endpoints,
            'note': 'Resolve any $ref references using components.schemas in full OpenAPI JSON.'}


def pointer(obj: Any, path: str) -> Any:
    """Simple, explicit dot path access. e.g. map.cells or teams.0.agents."""
    if path in ('', '$', '.'):
        return obj
    cur = obj
    for part in path.removeprefix('$.').split('.'):
        if isinstance(cur, list):
            cur = cur[int(part)]
        elif isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            raise APIContractError(f'JSON pointer {path!r}: missing segment {part!r}')
    return cur


def substitute(template: Any, variables: dict[str, Any]) -> Any:
    """Replace $variable placeholders, preserving actual JSON types."""
    if isinstance(template, str) and template.startswith('$'):
        key = template[1:]
        if key not in variables:
            raise APIContractError(f'unknown API template placeholder ${key}')
        return variables[key]
    if isinstance(template, list):
        return [substitute(x, variables) for x in template]
    if isinstance(template, dict):
        return {k: substitute(v, variables) for k, v in template.items()}
    return template


def normalize_wire(config: dict, day_data: dict, profile: dict,
                   seen_global: list[str] | None = None):
    """Map official JSON to *our* model, using explicitly provided paths.

    Fail closed if source fields cannot be found, rather than defaulting to a
    fabricated board or guessing the meaning of an API key.
    """
    fields = profile.get('normalized_fields')
    if not isinstance(fields, dict):
        raise APIContractError('API profile missing normalized_fields mapping')
    combined = {'config': config, 'day': day_data}
    required = ['width', 'height', 'terrain', 'spots', 'agents',
                'fuel_capacity', 'steps', 'day', 'days']
    for k in required:
        if k not in fields:
            raise APIContractError('normalized_fields missing required mapping: ' + k)
    normalized = {}
    for name, path in fields.items():
        if not isinstance(path, str):
            normalized[name] = path
        else:
            normalized[name] = pointer(combined, path)
    # Optional, explicit conversions for the actual Swagger enum and item schema.
    for collection, field_paths in profile.get('item_field_paths', {}).items():
        if collection not in ('agents', 'spots'):
            raise APIContractError('item_field_paths permits only agents/spots')
        if not isinstance(normalized.get(collection), list):
            raise APIContractError(collection + ' is not a list')
        normalized[collection] = [
            {dst: pointer(item, src) if isinstance(src, str) else src
             for dst, src in field_paths.items()}
            for item in normalized[collection]
        ]
    enum_maps = profile.get('enum_mappings', {})
    if 'terrain' in enum_maps:
        table = enum_maps['terrain']
        normalized['terrain'] = [table.get(str(val), val)
                                 for val in normalized['terrain']]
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
            roads = {i: val for i, val in enumerate(roads)
                     if normalized['terrain'][i] == 'road'}
        elif all(isinstance(x, dict) for x in roads):
            road_key = profile.get('road_item_fields', {'cell':'cell','condition':'condition'})
            roads = {int(pointer(x,road_key['cell'])):
                     pointer(x,road_key['condition']) for x in roads}
        else:
            raise APIContractError('road_conditions list must align with terrain '
                                   'or contain objects with configured cell/condition')
    if roads is not None:
        enum_roads = enum_maps.get('road_states', {})
        normalized['road_conditions'] = {int(k):enum_roads.get(str(v),v)
                                         for k,v in roads.items()}
    if seen_global is not None:
        normalized['seen_global'] = list(seen_global)
    from .model import normalize
    return normalize(normalized)


def serialize_plan(game, actions: dict, report: dict, game_id: str,
                   team_id: str | None, profile: dict):
    """Adapt the neutral planner commands to exactly the profile-specified API.

    The profile MUST be verified against the live OpenAPI contract before POST.
    """
    from .simulator import commands_to_dict
    plans = commands_to_dict(game, actions)
    values = {
        'game_id': game_id,
        'team_id': team_id,
        'day': game.day,
        'agent_roles': [a.role for a in game.agents],
        'roles_by_id': {a.id: a.role for a in game.agents},
        'roles_with_ids': [{'id': a.id, 'type': a.role} for a in game.agents],
        'plans': plans,
        'commands_by_id': {a['id']: a['commands'] for a in plans},
        'positions_by_id': {a['id']: a['positions_by_step'] for a in plans},
        'move_destinations_by_id': {
            a['id']: [c['to'] for c in a['commands'] if c['type'] == 'move']
            for a in plans},
        'report': report,
    }
    if 'actions_body' not in profile:
        raise APIContractError('API profile missing actions_body template')
    return substitute(profile['actions_body'], values)


def serialize_roles(game, game_id: str, team_id: str | None, profile: dict):
    values = {
        'game_id': game_id, 'team_id': team_id,
        'agent_roles': [a.role for a in game.agents],
        'roles_by_id': {a.id: a.role for a in game.agents},
        'roles_with_ids': [{'id': a.id, 'type': a.role} for a in game.agents],
    }
    if 'roles_body' not in profile:
        raise APIContractError('API profile missing roles_body template')
    return substitute(profile['roles_body'], values)


def game_query(profile: dict, which: str, game_id: str, team_id: str | None,
               mode: str):
    composite = game_id if mode == 'active' else f'{game_id}:{team_id}'
    if mode == 'practice' and not team_id:
        raise APIContractError('practice requires --team-id for game_id:team_id')
    values = {'game_id': game_id, 'team_id': team_id,
              'practice_game_id': composite}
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


def validate_post_body(spec: dict, endpoint: str, body: Any) -> None:
    """Fail-closed POST JSON schema validation using actual OpenAPI 3.x.

    This checks format, enum, required fields and type constraints captured in
    OpenAPI. The remote server remains authoritative for game-rule validity.
    """
    try:
        import jsonschema
        from referencing import Registry, Resource
        from referencing.jsonschema import DRAFT202012
        from referencing.exceptions import Unresolvable
    except ImportError as exc:
        raise APIContractError('pip install -r requirements.txt to enable '
                               'OpenAPI JSON schema validation') from exc
    operation = spec.get('paths', {}).get(endpoint, {}).get('post')
    if operation is None:
        raise APIContractError(f'endpoint POST {endpoint} not found in OpenAPI')
    request_body = operation.get('requestBody')
    if not request_body:
        if body not in ({}, None):
            raise APIContractError('OpenAPI specifies no requestBody for ' + endpoint)
        return
    uri = 'urn:hexudon:openapi'
    registry = Registry().with_resource(uri, Resource.from_contents(spec, default_specification=DRAFT202012))
    if '$ref' in request_body:
        try:
            request_body = registry.resolver(uri).lookup(request_body['$ref']).contents
        except Unresolvable as exc:
            raise APIContractError('Cannot resolve OpenAPI requestBody schema') from exc
    content = request_body.get('content', {})
    item = content.get('application/json') or content.get('application/json; charset=utf-8')
    if not item or 'schema' not in item:
        raise APIContractError('OpenAPI has no supported JSON requestBody schema ' + endpoint)
    schema = item['schema']
    # Resolve fragment references against the entire OpenAPI document. Registering
    # this local resource also avoids fetching arbitrary remote $refs over HTTP.
    document = dict(spec)
    document['x-hexudon-request-schema'] = schema
    registry = Registry().with_resource(uri, Resource.from_contents(document, default_specification=DRAFT202012))
    try:
        jsonschema.Draft202012Validator(
            {'$ref': uri + '#/x-hexudon-request-schema'}, registry=registry).validate(body)
    except jsonschema.ValidationError as exc:
        path = '.'.join(map(str, exc.absolute_path)) or '<root>'
        raise APIContractError(f'POST body fails OpenAPI schema at {path}: '
                               f'{exc.message}') from exc
    except (Unresolvable, jsonschema.exceptions.SchemaError) as exc:
        raise APIContractError('Cannot resolve or validate the OpenAPI request schema') from exc

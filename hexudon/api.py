"""HTTP client, transport errors and live OpenAPI validation.

The official JSON adapter lives in wire.py. The API workflow lives in runner.py.
"""
from __future__ import annotations
import json
from email.utils import parsedate_to_datetime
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
                 timeout: float = 15):
        import requests
        self.session = requests.Session()
        self.base_url = base_url.rstrip('/')
        self.timeout = timeout
        self._token = token
        self.server_timestamp = None
        self.server_observed_at = None
        self.session.headers['Accept'] = 'application/json'
        if token:
            self.session.headers['Authorization'] = f'Bearer {token}'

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
                self.server_timestamp = parsedate_to_datetime(response.headers['Date']).timestamp()
                self.server_observed_at = time.monotonic()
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

    def clock_samples(self):
        """Raw clock observations; C++ computes offsets and deadlines."""
        return {'server_timestamp': self.server_timestamp,
                'observed_at': self.server_observed_at, 'wall_time': time.time()}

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

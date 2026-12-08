"""HTTP client, transport errors and live OpenAPI validation.

The official JSON adapter lives in wire.py. The API workflow lives in runner.py.
"""

from __future__ import annotations

import http.client
import json as _json
import math
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from email.utils import parsedate_to_datetime
from typing import Any

BASE_URL = "https://hexudon.hairbui76.id.vn"
CONFIG = "/api/game/config"
DAY = "/api/game/day"
ROLES = "/api/game/agent-types"
ACTIVE_ACTIONS = "/api/game/actions"
PRACTICE_ACTIONS = "/api/game/practice/actions"
PRACTICE_RESET = "/api/game/practice/reset"
PRACTICE_PEER = "/api/game/practice/peer"
PRACTICE_COPY = "/api/game/practice/copy"
STATE = "/api/game/state"
RESULT = "/api/game/result"
REPLAY = "/api/game/replay"
ACTIONS_HISTORY = "/api/game/actions"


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
    return _json.dumps(data, ensure_ascii=False, indent=2)


def _header(
    headers: dict[str, str], name: str, default: str | None = None
) -> str | None:
    target = name.lower()
    for key, value in headers.items():
        if key.lower() == target:
            return value
    return default


class Response:
    def __init__(
        self,
        status_code: int = 200,
        headers: dict[str, str] | None = None,
        content: bytes = b"",
    ):
        self.status_code = status_code
        self.headers: dict[str, str] = headers if headers is not None else {}
        self._content = content

    @property
    def ok(self) -> bool:
        return 200 <= self.status_code < 300

    @property
    def text(self) -> str:
        return self._content.decode("utf-8", errors="replace")

    def json(self) -> Any:
        return _json.loads(self._content.decode("utf-8"))


class _Session:
    def __init__(self):
        self.headers: dict[str, str] = {}

    def request(
        self,
        method: str,
        url: str,
        *,
        params=None,
        json=None,
        timeout: float | None = None,
    ) -> Response:
        if params:
            query = urllib.parse.urlencode(params)
            separator = "&" if "?" in url else "?"
            url = f"{url}{separator}{query}"
        headers = dict(self.headers)
        data = None
        if json is not None:
            data = _json.dumps(json).encode("utf-8")
            headers.setdefault("Content-Type", "application/json")
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return Response(
                    status_code=resp.status,
                    headers=dict(resp.headers.items()),
                    content=resp.read(),
                )
        except urllib.error.HTTPError as err:
            return Response(
                status_code=err.code,
                headers=dict(err.headers.items()) if err.headers else {},
                content=err.read(),
            )


class Client:
    def __init__(
        self, base_url: str = BASE_URL, token: str | None = None, timeout: float = 15
    ):
        self.session = _Session()
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        self._token = token
        self.server_timestamp = None
        self.server_observed_at = None
        self.session.headers["Accept"] = "application/json"
        self.session.headers["User-Agent"] = "HEXUDON-Solver"
        if token:
            self.session.headers["Authorization"] = f"Bearer {token}"

    def request(
        self, method: str, endpoint: str, *, params=None, body=None, timeout=None
    ) -> dict[str, Any]:
        if method not in ("GET", "POST"):
            raise ValueError("API client supports only GET/POST")
        try:
            # POST is deliberately never retried after an uncertain network result.
            started = time.monotonic()
            response = self.session.request(
                method,
                self.base_url + endpoint,
                params=params,
                json=body,
                timeout=self.timeout if timeout is None else min(self.timeout, timeout),
            )
        except (OSError, urllib.error.URLError, http.client.HTTPException) as exc:
            raise APITransportError(
                f"{method} {endpoint}: network error ({type(exc).__name__})",
                method=method,
            ) from exc
        date_header = _header(response.headers, "Date")
        if date_header:
            try:
                self.server_timestamp = parsedate_to_datetime(date_header).timestamp()
                # Include transit time when estimating how much of a window remains.
                self.server_observed_at = started
            except (ValueError, TypeError, OverflowError):
                pass
        try:
            payload = response.json()
        except ValueError as exc:
            if response.ok:
                raise APIContractError(f"{method} {endpoint} returned invalid JSON") from exc
            payload = {"text": response.text[:2000]}
        if not response.ok:
            detail = _json_dumps(payload)
            if self._token:
                detail = detail.replace(self._token, "[REDACTED]")
            try:
                retry_after = float(
                    _header(response.headers, "Retry-After", "0") or "0"
                )
            except ValueError:
                retry_after = None
            if retry_after is not None and not math.isfinite(retry_after):
                retry_after = None
            raise APIHTTPError(
                f"{method} {endpoint} returned HTTP {response.status_code}: {detail[:1200]}",
                status_code=response.status_code,
                method=method,
                retry_after=retry_after,
            )
        if not isinstance(payload, dict):
            raise APIContractError(f"{method} {endpoint} must return a JSON object")
        return payload

    def clock_samples(self):
        """Raw clock observations; C++ computes offsets and deadlines."""
        return {
            "server_timestamp": self.server_timestamp,
            "observed_at": self.server_observed_at,
            "wall_time": time.time(),
        }

    def openapi(self) -> dict[str, Any]:
        return self.request("GET", "/openapi.json")


def schema_endpoint_details(openapi: dict, wanted: list[str] | None = None) -> dict:
    """Inspect OpenAPI without making a game-changing API call."""
    if wanted is None:
        wanted = [CONFIG, DAY, ROLES, ACTIVE_ACTIONS, PRACTICE_ACTIONS]
    endpoints = {}
    for endpoint in wanted:
        for method, meta in openapi.get("paths", {}).get(endpoint, {}).items():
            if method.lower() not in ("get", "post"):
                continue
            endpoints[f"{method.upper()} {endpoint}"] = {
                "summary": meta.get("summary"),
                "parameters": meta.get("parameters", []),
                "requestBody": meta.get("requestBody"),
                "responses": meta.get("responses"),
            }
    return {
        "api_title": openapi.get("info", {}).get("title"),
        "endpoints": endpoints,
        "note": "Resolve any $ref references using components.schemas in full OpenAPI JSON.",
    }


class _SchemaError(Exception):
    pass


class _SchemaValidationError(Exception):
    def __init__(self, path: tuple[str | int, ...], message: str):
        super().__init__(message)
        self.path = path
        self.message = message


def _resolve_json_pointer(root: dict, ref: str) -> Any:
    if not isinstance(ref, str) or (ref != "#" and not ref.startswith("#/")):
        raise _SchemaError(f"Unsupported $ref: {ref!r}")
    if ref == "#":
        return root
    current: Any = root
    for raw_part in ref[2:].split("/"):
        part = urllib.parse.unquote(raw_part).replace("~1", "/").replace("~0", "~")
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list):
            try:
                index = int(part)
            except ValueError as exc:
                raise _SchemaError(f"Invalid array index in $ref {ref!r}") from exc
            if index < 0 or index >= len(current):
                raise _SchemaError(f"Out-of-range array index in $ref {ref!r}")
            current = current[index]
        else:
            raise _SchemaError(f"Unresolvable $ref {ref!r}")
    return current


def _json_equal(a: Any, b: Any) -> bool:
    if type(a) is bool or type(b) is bool:
        return type(a) is type(b) and a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return a == b
    if type(a) is not type(b):
        return False
    if isinstance(a, list):
        return len(a) == len(b) and all(_json_equal(x, y) for x, y in zip(a, b))
    if isinstance(a, dict):
        return a.keys() == b.keys() and all(_json_equal(a[k], b[k]) for k in a)
    return a == b


def _matches_type(value: Any, expected: str) -> bool:
    if expected == "null":
        return value is None
    if expected == "boolean":
        return type(value) is bool
    if expected == "integer":
        return (type(value) is int) or (
            isinstance(value, float) and math.isfinite(value) and value.is_integer()
        )
    if expected == "number":
        return (
            isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value)
        )
    if expected == "string":
        return isinstance(value, str)
    if expected == "array":
        return isinstance(value, list)
    if expected == "object":
        return isinstance(value, dict)
    raise _SchemaError(f"Unknown JSON Schema type {expected!r}")


def _validate_schema(
    spec: dict,
    schema: Any,
    value: Any,
    path: tuple[str | int, ...],
    seen: set[tuple[int, tuple[str | int, ...]]],
) -> None:
    if isinstance(schema, bool):
        if not schema:
            raise _SchemaValidationError(path, "value disallowed by false schema")
        return
    if not isinstance(schema, dict):
        raise _SchemaError("Schema node must be an object or boolean")

    key = (id(schema), path)
    if key in seen:
        raise _SchemaError("Cyclic JSON Schema $ref")
    seen.add(key)
    try:
        if "$ref" in schema:
            target = _resolve_json_pointer(spec, schema["$ref"])
            _validate_schema(spec, target, value, path, seen)

        if "allOf" in schema:
            if not isinstance(schema["allOf"], list):
                raise _SchemaError("allOf must be a list")
            for sub in schema["allOf"]:
                _validate_schema(spec, sub, value, path, seen)

        if "anyOf" in schema:
            if not isinstance(schema["anyOf"], list):
                raise _SchemaError("anyOf must be a list")
            matched = False
            for sub in schema["anyOf"]:
                try:
                    _validate_schema(spec, sub, value, path, set(seen))
                    matched = True
                    break
                except _SchemaValidationError:
                    pass
            if not matched:
                raise _SchemaValidationError(path, "does not match anyOf schemas")

        if "oneOf" in schema:
            if not isinstance(schema["oneOf"], list):
                raise _SchemaError("oneOf must be a list")
            matches = 0
            for sub in schema["oneOf"]:
                try:
                    _validate_schema(spec, sub, value, path, set(seen))
                    matches += 1
                except _SchemaValidationError:
                    pass
            if matches != 1:
                raise _SchemaValidationError(
                    path, f"expected 1 matching oneOf schema, got {matches}"
                )

        if "not" in schema:
            try:
                _validate_schema(spec, schema["not"], value, path, set(seen))
            except _SchemaValidationError:
                pass
            else:
                raise _SchemaValidationError(path, "must not match excluded schema")

        if "const" in schema and not _json_equal(value, schema["const"]):
            raise _SchemaValidationError(path, f"expected constant {schema['const']!r}")

        if "enum" in schema:
            if not isinstance(schema["enum"], list):
                raise _SchemaError("enum must be a list")
            if not any(_json_equal(value, item) for item in schema["enum"]):
                raise _SchemaValidationError(
                    path, f"{value!r} is not one of {schema['enum']!r}"
                )

        if "type" in schema:
            raw_types = schema["type"]
            types = [raw_types] if isinstance(raw_types, str) else raw_types
            if not isinstance(types, list) or not all(
                isinstance(t, str) for t in types
            ):
                raise _SchemaError("type must be a string or list of strings")
            if schema.get("nullable") is True and value is None:
                pass
            elif not any(_matches_type(value, t) for t in types):
                raise _SchemaValidationError(
                    path, f"{value!r} is not of type {raw_types!r}"
                )

        if isinstance(value, (int, float)) and not isinstance(value, bool):
            if "minimum" in schema and value < schema["minimum"]:
                raise _SchemaValidationError(
                    path, f"{value} is less than minimum {schema['minimum']}"
                )
            if "exclusiveMinimum" in schema:
                exc_min = schema["exclusiveMinimum"]
                if (
                    exc_min is True
                    and "minimum" in schema
                    and value <= schema["minimum"]
                ):
                    raise _SchemaValidationError(
                        path, f"{value} is <= {schema['minimum']}"
                    )
                if not isinstance(exc_min, bool) and value <= exc_min:
                    raise _SchemaValidationError(
                        path, f"{value} is <= exclusiveMinimum {exc_min}"
                    )
            if "maximum" in schema and value > schema["maximum"]:
                raise _SchemaValidationError(
                    path, f"{value} is greater than maximum {schema['maximum']}"
                )
            if "exclusiveMaximum" in schema:
                exc_max = schema["exclusiveMaximum"]
                if (
                    exc_max is True
                    and "maximum" in schema
                    and value >= schema["maximum"]
                ):
                    raise _SchemaValidationError(
                        path, f"{value} is >= {schema['maximum']}"
                    )
                if not isinstance(exc_max, bool) and value >= exc_max:
                    raise _SchemaValidationError(
                        path, f"{value} is >= exclusiveMaximum {exc_max}"
                    )
            if "multipleOf" in schema:
                step = schema["multipleOf"]
                if (
                    not isinstance(step, (int, float))
                    or isinstance(step, bool)
                    or step <= 0
                ):
                    raise _SchemaError("multipleOf must be a positive number")
                quotient = value / step
                if not math.isclose(
                    quotient, round(quotient), rel_tol=0.0, abs_tol=1e-9
                ):
                    raise _SchemaValidationError(
                        path, f"{value} is not a multiple of {step}"
                    )

        if isinstance(value, str):
            if "minLength" in schema and len(value) < schema["minLength"]:
                raise _SchemaValidationError(
                    path, f"string length < {schema['minLength']}"
                )
            if "maxLength" in schema and len(value) > schema["maxLength"]:
                raise _SchemaValidationError(
                    path, f"string length > {schema['maxLength']}"
                )
            if "pattern" in schema:
                try:
                    matched = re.search(schema["pattern"], value)
                except re.error as exc:
                    raise _SchemaError("Invalid regex in pattern") from exc
                if matched is None:
                    raise _SchemaValidationError(
                        path, f"{value!r} does not match {schema['pattern']!r}"
                    )

        if isinstance(value, list):
            if "minItems" in schema and len(value) < schema["minItems"]:
                raise _SchemaValidationError(
                    path, f"array length < {schema['minItems']}"
                )
            if "maxItems" in schema and len(value) > schema["maxItems"]:
                raise _SchemaValidationError(
                    path, f"array length > {schema['maxItems']}"
                )
            if schema.get("uniqueItems"):
                for idx, item in enumerate(value):
                    if any(_json_equal(item, other) for other in value[idx + 1 :]):
                        raise _SchemaValidationError(path, "array items are not unique")
            prefix = schema.get("prefixItems")
            start_idx = 0
            if prefix is not None:
                if not isinstance(prefix, list):
                    raise _SchemaError("prefixItems must be a list")
                for idx, (sub, item) in enumerate(zip(prefix, value)):
                    _validate_schema(spec, sub, item, path + (idx,), seen)
                start_idx = len(prefix)
            if "items" in schema:
                items_schema = schema["items"]
                if isinstance(items_schema, list):
                    for idx, (sub, item) in enumerate(zip(items_schema, value)):
                        _validate_schema(spec, sub, item, path + (idx,), seen)
                else:
                    for idx in range(start_idx, len(value)):
                        _validate_schema(
                            spec, items_schema, value[idx], path + (idx,), seen
                        )

        if isinstance(value, dict):
            if "minProperties" in schema and len(value) < schema["minProperties"]:
                raise _SchemaValidationError(
                    path, f"object properties < {schema['minProperties']}"
                )
            if "maxProperties" in schema and len(value) > schema["maxProperties"]:
                raise _SchemaValidationError(
                    path, f"object properties > {schema['maxProperties']}"
                )
            required = schema.get("required", [])
            if not isinstance(required, list):
                raise _SchemaError("required must be a list")
            for prop in required:
                if prop not in value:
                    raise _SchemaValidationError(
                        path, f"{prop!r} is a required property"
                    )
            properties = schema.get("properties", {})
            if not isinstance(properties, dict):
                raise _SchemaError("properties must be an object")
            pattern_props = schema.get("patternProperties", {})
            if not isinstance(pattern_props, dict):
                raise _SchemaError("patternProperties must be an object")
            additional = schema.get("additionalProperties", True)
            for prop, prop_val in value.items():
                matched_prop = False
                if prop in properties:
                    matched_prop = True
                    _validate_schema(
                        spec, properties[prop], prop_val, path + (prop,), seen
                    )
                for pat, sub in pattern_props.items():
                    try:
                        if re.search(pat, prop) is not None:
                            matched_prop = True
                            _validate_schema(spec, sub, prop_val, path + (prop,), seen)
                    except re.error as exc:
                        raise _SchemaError(
                            "Invalid regex in patternProperties"
                        ) from exc
                if not matched_prop:
                    if additional is False:
                        raise _SchemaValidationError(
                            path,
                            f"Additional properties are not allowed ({prop!r} was unexpected)",
                        )
                    if isinstance(additional, dict):
                        _validate_schema(
                            spec, additional, prop_val, path + (prop,), seen
                        )
    finally:
        seen.discard(key)


def validate_post_body(spec: dict, endpoint: str, body: Any) -> None:
    """Fail-closed POST JSON schema validation using actual OpenAPI 3.x.

    This checks structural, enum, required fields and type constraints captured in
    OpenAPI. The remote server remains authoritative for game-rule validity.
    """
    operation = spec.get("paths", {}).get(endpoint, {}).get("post")
    if operation is None:
        raise APIContractError(f"endpoint POST {endpoint} not found in OpenAPI")
    request_body = operation.get("requestBody")
    if not request_body:
        if body not in ({}, None):
            raise APIContractError("OpenAPI specifies no requestBody for " + endpoint)
        return
    visited_refs: set[str] = set()
    while isinstance(request_body, dict) and "$ref" in request_body:
        ref = request_body["$ref"]
        if ref in visited_refs:
            raise APIContractError("Cannot resolve OpenAPI requestBody schema")
        visited_refs.add(ref)
        try:
            request_body = _resolve_json_pointer(spec, ref)
        except _SchemaError as exc:
            raise APIContractError("Cannot resolve OpenAPI requestBody schema") from exc
    if not isinstance(request_body, dict):
        raise APIContractError("Cannot resolve OpenAPI requestBody schema")
    content = request_body.get("content", {})
    item = content.get("application/json") or content.get(
        "application/json; charset=utf-8"
    )
    if not item or "schema" not in item:
        raise APIContractError(
            "OpenAPI has no supported JSON requestBody schema " + endpoint
        )
    try:
        _validate_schema(spec, item["schema"], body, (), set())
    except _SchemaValidationError as exc:
        path = ".".join(map(str, exc.path)) or "<root>"
        raise APIContractError(
            f"POST body fails OpenAPI schema at {path}: {exc.message}"
        ) from exc
    except _SchemaError as exc:
        raise APIContractError(
            "Cannot resolve or validate the OpenAPI request schema"
        ) from exc

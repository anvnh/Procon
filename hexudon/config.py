"""Configuration shared by the CLI and the API match runner."""

from __future__ import annotations

import base64
import json
import math
import os
from dataclasses import dataclass, field
from pathlib import Path

from .api import BASE_URL, APIContractError

DEFAULT_ENV_FILE = Path(__file__).resolve().parent.parent / ".env"
DEFAULT_LOOKAHEAD = 2
TERMINAL_HEURISTICS = ("none", "reserve", "coverage")
DEFAULT_ALNS_ITERATIONS = 400
DEFAULT_ALNS_WORKERS = 4
TRAFFIC_PROFILES = ("stage2", "recovery", "traffic")
DEFAULT_TRAFFIC_PROFILE = "recovery"
SOLVER_POLICIES = ("recovery", "ase", "predictive", "hybrid", "auto")


def _unquote_env_value(raw: str) -> str:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ('"', "'"):
        quote = value[0]
        inner = value[1:-1]
        if quote == '"':
            escapes = {"n": "\n", "r": "\r", "t": "\t", "\\": "\\", '"': '"'}
            out = []
            i = 0
            while i < len(inner):
                if inner[i] == "\\" and i + 1 < len(inner) and inner[i + 1] in escapes:
                    out.append(escapes[inner[i + 1]])
                    i += 2
                else:
                    out.append(inner[i])
                    i += 1
            return "".join(out)
        return inner
    if value.startswith("#"):
        return ""
    comment = value.find(" #")
    if comment != -1:
        value = value[:comment].rstrip()
    return value


def load_environment(path: str | Path | None = None) -> None:
    env_file = Path(path) if path is not None else DEFAULT_ENV_FILE
    if not env_file.is_file():
        if path is not None:
            raise APIContractError(f"Environment file does not exist: {env_file}")
        return
    # Shell variables intentionally take precedence over values in the file.
    for raw_line in env_file.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export") and len(line) > 6 and line[6].isspace():
            line = line[6:].lstrip()
        if "=" not in line:
            continue
        key, raw_value = line.split("=", 1)
        key = key.strip()
        if not key:
            continue
        os.environ.setdefault(key, _unquote_env_value(raw_value))


def _number(name: str, default: float, *, minimum: float = 0.01) -> float:
    try:
        value = float(os.environ.get(name, str(default)))
    except ValueError as exc:
        raise APIContractError(f"{name} must be a number") from exc
    if not math.isfinite(value) or value < minimum:
        raise APIContractError(f"{name} must be >= {minimum}")
    return value


def parse_agent_types(value: str | None) -> tuple[int, ...] | None:
    if not value or not value.strip():
        return None
    try:
        types = (
            json.loads(value)
            if value.strip().startswith("[")
            else [int(x.strip()) for x in value.split(",")]
        )
    except (ValueError, TypeError) as exc:
        raise APIContractError("HEXUDON_AGENT_TYPES must look like 0,0,0,1") from exc
    if (
        not isinstance(types, list)
        or not types
        or any(type(x) is not int or x not in (0, 1) for x in types)
    ):
        raise APIContractError(
            "Agent types must be a list containing only 0 (patrol) and 1 (refuel)"
        )
    return tuple(types)


def token_team_id(token: str | None) -> str | None:
    """Read an identity hint only; JWT authentication is performed by the server."""
    if not token:
        return None
    try:
        part = token.removeprefix("Bearer ").strip().split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
        value = claims.get("team_id", claims.get("id"))
        return (
            str(value)
            if isinstance(value, (int, str)) and not isinstance(value, bool)
            else None
        )
    except (ValueError, IndexError, TypeError, AttributeError):
        return None


@dataclass(frozen=True)
class Settings:
    base_url: str = BASE_URL
    token: str | None = field(default=None, repr=False)
    game_id: str | None = None
    team_id: str | None = None
    mode: str = "practice"
    seconds: float = 5.0
    trials: int = 6
    seed: int = 42
    timeout: float = 15.0
    poll_seconds: float = 3.0
    deadline_margin: float = 2.0
    runtime_dir: str = "runtime"
    agent_types: tuple[int, ...] | None = None
    solver: str = "cpp"
    cpp_binary: str | None = None
    lookahead: int = DEFAULT_LOOKAHEAD
    terminal_heuristic: str = "coverage"
    alns_iterations: int = DEFAULT_ALNS_ITERATIONS
    alns_workers: int = DEFAULT_ALNS_WORKERS
    traffic_profile: str = DEFAULT_TRAFFIC_PROFILE
    solver_policy: str = "recovery"

    @classmethod
    def from_env(cls) -> Settings:
        mode = os.environ.get("HEXUDON_MODE", "practice").strip().lower()
        if mode not in ("practice", "active"):
            raise APIContractError("HEXUDON_MODE must be practice or active")
        solver = os.environ.get("HEXUDON_SOLVER", "cpp").strip().lower()
        if solver != "cpp":
            raise APIContractError(
                "Only the C++ solver is supported; remove HEXUDON_SOLVER or set it to cpp"
            )
        token = (
            os.environ.get("HEXUDON_TOKEN") or os.environ.get("HEXUDON_API_KEY") or ""
        ).strip() or None
        if token and token.lower().startswith("bearer "):
            token = token[7:].strip()
        try:
            trials = int(os.environ.get("HEXUDON_TRIALS", "6"))
            seed = int(os.environ.get("HEXUDON_SEED", "42"))
        except ValueError as exc:
            raise APIContractError(
                "HEXUDON_TRIALS and HEXUDON_SEED must be integers"
            ) from exc
        if trials < 1:
            raise APIContractError("HEXUDON_TRIALS must be positive")
        depth = os.environ.get("HEXUDON_LOOKAHEAD", str(DEFAULT_LOOKAHEAD)).strip()
        if depth not in ("1", "2", "3", "4"):
            raise APIContractError("HEXUDON_LOOKAHEAD must be between 1 and 4")
        heuristic = os.environ.get("HEXUDON_TERMINAL_HEURISTIC", "coverage").strip()
        if heuristic not in TERMINAL_HEURISTICS:
            raise APIContractError(
                "HEXUDON_TERMINAL_HEURISTIC must be none, reserve, or coverage"
            )
        try:
            alns_iterations = int(
                os.environ.get("HEXUDON_ALNS_ITERATIONS", str(DEFAULT_ALNS_ITERATIONS))
            )
            alns_workers = int(
                os.environ.get("HEXUDON_ALNS_WORKERS", str(DEFAULT_ALNS_WORKERS))
            )
        except ValueError as exc:
            raise APIContractError(
                "HEXUDON_ALNS_ITERATIONS and HEXUDON_ALNS_WORKERS must be integers"
            ) from exc
        if not 0 <= alns_iterations <= 100_000 or not 1 <= alns_workers <= 8:
            raise APIContractError(
                "ALNS iterations must be 0..100000 and workers must be 1..8"
            )
        traffic = os.environ.get(
            "HEXUDON_TRAFFIC_PROFILE", DEFAULT_TRAFFIC_PROFILE
        ).strip()
        if traffic not in TRAFFIC_PROFILES:
            raise APIContractError(
                "HEXUDON_TRAFFIC_PROFILE must be stage2, recovery, or traffic"
            )
        policy = os.environ.get("HEXUDON_SOLVER_POLICY", "recovery").strip()
        if policy not in SOLVER_POLICIES:
            raise APIContractError(
                f"HEXUDON_SOLVER_POLICY must be one of {', '.join(SOLVER_POLICIES)}"
            )
        return cls(
            base_url=os.environ.get("HEXUDON_BASE_URL", BASE_URL).strip().rstrip("/"),
            token=token,
            game_id=os.environ.get("HEXUDON_GAME_ID", "").strip() or None,
            team_id=os.environ.get("HEXUDON_TEAM_ID", "").strip()
            or token_team_id(token),
            mode=mode,
            seconds=_number("HEXUDON_SECONDS", 5),
            trials=trials,
            seed=seed,
            timeout=_number("HEXUDON_TIMEOUT", 15),
            poll_seconds=_number("HEXUDON_POLL_SECONDS", 3),
            deadline_margin=_number("HEXUDON_DEADLINE_MARGIN", 2, minimum=0),
            runtime_dir=os.environ.get("HEXUDON_RUNTIME_DIR", "runtime").strip()
            or "runtime",
            agent_types=parse_agent_types(os.environ.get("HEXUDON_AGENT_TYPES")),
            solver=solver,
            cpp_binary=os.environ.get("HEXUDON_CPP_BINARY", "").strip() or None,
            lookahead=int(depth),
            terminal_heuristic=heuristic,
            alns_iterations=alns_iterations,
            alns_workers=alns_workers,
            traffic_profile=traffic,
            solver_policy=policy,
        )


def effective_game_id(game_id: str | None, team_id: str | None, mode: str) -> str:
    if not game_id:
        raise APIContractError("Set HEXUDON_GAME_ID in .env or pass --game-id")
    if mode == "practice" and team_id:
        if ":" in game_id:
            if game_id.rsplit(":", 1)[1] != str(team_id):
                raise APIContractError("Practice game_id suffix does not match team_id")
            return game_id
        return f"{game_id}:{team_id}"
    # The current server also resolves bare practice IDs using the team JWT.
    return game_id

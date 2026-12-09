"""JSON subprocess bridge; all game-domain objects live in C++."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

from .api import APIContractError

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_BINARY = ROOT / "build" / "hexudon_solver"


def binary_path(binary: str | Path | None = None) -> Path:
    path = Path(binary).expanduser() if binary else DEFAULT_BINARY
    if not path.is_absolute():
        path = ROOT / path
    if not path.is_file():
        raise APIContractError(
            f"C++ solver not found: {path}. Build it with: sh cpp/build.sh"
        )
    return path.resolve()


def request_native(request: dict, *, binary=None, timeout: float | None = None) -> dict:
    path = binary_path(binary)
    try:
        result = subprocess.run(
            [str(path)],
            input=json.dumps(request, ensure_ascii=True),
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise APIContractError(
            f"C++ solver exceeded its {timeout:g}s process timeout; no plan accepted"
        ) from exc
    except OSError as exc:
        raise APIContractError(f"Cannot execute C++ solver {path}: {exc}") from exc
    except UnicodeError as exc:
        raise APIContractError("C++ solver returned invalid UTF-8") from exc
    if result.returncode:
        raise APIContractError(
            f"C++ solver failed ({result.returncode}): {result.stderr[:1000]}"
        )
    try:
        data = json.loads(result.stdout)
    except (ValueError, TypeError) as exc:
        raise APIContractError("C++ solver returned invalid JSON") from exc
    if not isinstance(data, dict):
        raise APIContractError("C++ solver response must be an object")
    return data


def validate_game(game: dict, *, binary=None, timeout=5.0) -> None:
    request_native(
        {"operation": "validate", "game": game}, binary=binary, timeout=timeout
    )


def plan_day(
    game: dict,
    trials=6,
    seed=42,
    seconds=5.0,
    *,
    binary=None,
    seed_offset=0,
    lookahead=1,
    terminal_heuristic="coverage",
    alns_iterations=0,
    alns_workers=1,
    traffic_profile="stage2",
    solver_policy="recovery",
    timeout=None,
) -> dict:
    data = request_native(
        {
            "operation": "plan",
            "game": game,
            "trials": trials,
            "seed": seed,
            "seconds": seconds,
            "seed_offset": seed_offset,
            "lookahead": lookahead,
            "terminal_heuristic": terminal_heuristic,
            "alns": {"iterations": alns_iterations, "workers": alns_workers},
            "traffic": {"profile": traffic_profile},
            "solver_policy": solver_policy,
        },
        binary=binary,
        timeout=timeout,
    )
    if (not isinstance(data.get("actions"), dict)
        or not isinstance(data.get("official_actions"), list)
        or not isinstance(data.get("report"), dict)
        or not isinstance(data["report"].get("score"), dict)):
        raise APIContractError("C++ solver returned an incomplete plan")
    report = data["report"]
    decision = report.get("solver_policy")
    if decision is None and solver_policy == "recovery":
        # A frozen binary still supports the unchanged Recovery request.
        report["solver_policy"] = {
            "requested": "recovery", "selected": "recovery", "effective": "recovery",
            "reason": "legacy_native_binary", "plan_source": "recovery_search",
            "fallback_reason": None,
        }
    elif not isinstance(decision, dict) or decision.get("requested") != solver_policy:
        raise APIContractError("C++ solver did not confirm the requested policy. Rebuild with sh cpp/build.sh")
    return {
        "commands": data["actions"],
        "official_actions": data["official_actions"],
        "report": report,
    }


def rollout(
    game: dict,
    trials=6,
    seed=42,
    seconds=5.0,
    *,
    binary=None,
    lookahead=1,
    terminal_heuristic="coverage",
    alns_iterations=0,
    alns_workers=1,
    traffic_profile="stage2",
) -> dict:
    return request_native(
        {
            "operation": "rollout",
            "game": game,
            "trials": trials,
            "seed": seed,
            "seconds": seconds,
            "lookahead": lookahead,
            "terminal_heuristic": terminal_heuristic,
            "alns": {"iterations": alns_iterations, "workers": alns_workers},
            "traffic": {"profile": traffic_profile},
        },
        binary=binary,
    )


def select_roles(game: dict, trials=3, seed=17, seconds=9.0, *, binary=None):
    data = request_native(
        {
            "operation": "roles",
            "game": game,
            "trials": trials,
            "seed": seed,
            "seconds": seconds,
        },
        binary=binary,
    )
    return data["types"], data["report"]


def simulate_official(
    game: dict, matrix: list[list[int]], *, binary=None, timeout=5.0
) -> dict:
    return request_native(
        {"operation": "simulate_official", "game": game, "official_actions": matrix},
        binary=binary,
        timeout=timeout,
    )


def prepare_game(game: dict, trials=3, seed=17, seconds=9.0, *, binary=None):
    data = request_native(
        {
            "operation": "prepare_game",
            "game": game,
            "trials": trials,
            "seed": seed,
            "seconds": seconds,
        },
        binary=binary,
    )
    return data["game"], data["role_selection"]


def choose_official_roles(
    config: dict,
    *,
    types=None,
    trials=3,
    seed=17,
    seconds=9.0,
    role_input=None,
    binary=None,
    timeout=None,
) -> dict:
    data = request_native(
        {
            "operation": "choose_roles",
            "config": config,
            "types": types,
            "trials": trials,
            "seed": seed,
            "seconds": seconds,
            "role_input": role_input,
        },
        binary=binary,
        timeout=timeout,
    )
    selected = data.get("types")
    if (not isinstance(selected, list) or len(selected) != len(config["agents"])
        or any(type(kind) is not int or kind not in (0, 1) for kind in selected)
        or not isinstance(data.get("reason"), str)):
        raise APIContractError("C++ solver returned an invalid role assignment")
    return data

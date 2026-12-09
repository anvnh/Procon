"""Adapters for HEXUDON's published HTTP JSON contract.

This module deliberately contains no game model or movement rules. It converts
server fields to plain JSON for the native solver and wraps native output for
POST requests. C++ owns validation, simulation, planning and action encoding.
"""

from __future__ import annotations

from .api import APIContractError


def team_snapshot(state: dict, team_id: str | None) -> dict:
    teams = state.get("teams")
    if not isinstance(teams, dict):
        raise APIContractError("GET /state must contain a teams object")
    if team_id is None:
        raise APIContractError(
            "Set HEXUDON_TEAM_ID; it could not be read from the team JWT"
        )
    team = teams.get(str(team_id))
    if not isinstance(team, dict):
        raise APIContractError(f"Your team {team_id} is absent from the server state")
    return team


def confirmed_types(state: dict, team_id: str | None) -> list:
    types = team_snapshot(state, team_id).get("distinct_types")
    if not isinstance(types, list):
        raise APIContractError("Server team state is missing distinct_types history")
    return types


def normalize_official(
    config: dict, day_data: dict | None = None, *, seen_global=None, binary=None,
    previous_day: dict | None = None,
) -> dict:
    """Forward official JSON to C++; no game rules are applied here."""
    from .native_bridge import request_native

    request = {
        "operation": "normalize_official",
        "config": config,
        "day_data": day_data,
        "seen_global": list(seen_global) if seen_global is not None else None,
    }
    if previous_day is not None:
        request["previous_day"] = previous_day
    return request_native(request, binary=binary, timeout=5.0)


def official_plan(game: dict, plan: dict, game_id: str, *, binary=None, timeout=5.0) -> dict:
    from .native_bridge import request_native

    return request_native(
        {"operation": "official_plan", "game": game,
         "plan": {"official_actions": plan["official_actions"]}, "game_id": game_id},
        binary=binary,
        timeout=timeout,
    )["result"]


def official_roles(types: list[int], game_id: str) -> dict:
    return {"game_id": game_id, "types": types}


def commands_to_dict(game: dict, commands: dict, *, binary=None) -> list[dict]:
    from .native_bridge import request_native

    return request_native(
        {"operation": "neutral_agents", "game": game, "commands": commands},
        binary=binary,
    )["result"]

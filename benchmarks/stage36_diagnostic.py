"""Report field shapes and request timings from authorized, read-only team API calls."""

import argparse
import json
from collections import Counter
from pathlib import Path
from time import perf_counter, time

from hexudon.api import CONFIG, DAY, STATE, APIContractError, APIHTTPError, Client
from hexudon.config import Settings, effective_game_id, load_environment


def field_shape(rows):
    fields = Counter(tuple(sorted(row)) for row in rows if isinstance(row, dict))
    return [
        {"keys": list(keys), "count": count} for keys, count in sorted(fields.items())
    ]


def summarize_day(day):
    others = day.get("others")
    traffic = day.get("traffics")
    agents = (
        [
            agent
            for team in others
            if isinstance(team, dict) and isinstance(team.get("agents"), list)
            for agent in team["agents"]
        ]
        if isinstance(others, list)
        else []
    )
    return {
        "keys": sorted(day),
        "day": day.get("day"),
        "endsAt": day.get("endsAt"),
        "own_agent_shapes": field_shape(day["agents"])
        if isinstance(day.get("agents"), list)
        else [],
        "others_present": "others" in day,
        "others_type": type(others).__name__,
        "opponent_count": len(others) if isinstance(others, list) else None,
        "opponent_team_shapes": field_shape(others) if isinstance(others, list) else [],
        "opponent_agent_shapes": field_shape(agents),
        "traffic_count": len(traffic) if isinstance(traffic, list) else None,
        "road_status_counts": dict(
            Counter(
                row["status"]
                for row in traffic
                if isinstance(row, dict) and type(row.get("status")) is int
            )
        )
        if isinstance(traffic, list)
        else None,
    }


def summarize_config(config):
    board = config.get("map")
    if not isinstance(board, dict):
        board = {}
    cells = board.get("cells")
    road_count = (
        sum(cell == 1 for row in cells if isinstance(row, list) for cell in row)
        if isinstance(cells, list)
        else None
    )
    spots = config.get("spots")
    types = (
        {
            row["brand"]
            for row in spots
            if isinstance(row, dict) and type(row.get("brand")) is int
        }
        if isinstance(spots, list)
        else None
    )
    return {
        **{
            k: config.get(k)
            for k in (
                "players",
                "busyThreshold",
                "jammedThreshold",
                "fuelLimits",
                "daySeconds",
                "daySteps",
                "agent_selection_time_limit",
                "is_practice",
                "no_reset",
                "board_withheld",
            )
        },
        "width": board.get("width"),
        "height": board.get("height"),
        "road_count": road_count,
        "spot_count": len(spots) if isinstance(spots, list) else None,
        "brand_count": len(types) if types is not None else None,
        "agent_count": len(config["agents"])
        if isinstance(config.get("agents"), list)
        else None,
    }


def summarize_state(state, team_id):
    teams = state.get("teams")
    own = teams.get(str(team_id)) if isinstance(teams, dict) else None
    others = (
        [team for key, team in teams.items() if key != str(team_id)]
        if isinstance(teams, dict)
        else []
    )
    return {
        **{
            k: state.get(k)
            for k in (
                "status",
                "day",
                "steps_today",
                "selection_opens_in",
                "selection_deadline_in",
                "day_deadline_in",
            )
        },
        "team_count": len(teams) if isinstance(teams, dict) else None,
        "own_team_present": isinstance(own, dict),
        "own_team_fields": sorted(own) if isinstance(own, dict) else [],
        "types_selected": own.get("types_selected") if isinstance(own, dict) else None,
        "other_team_shapes": field_shape(others),
    }


def inspect(settings, client):
    game_id = effective_game_id(settings.game_id, settings.team_id, settings.mode)
    observations = {}
    for endpoint, summarize in (
        (CONFIG, summarize_config),
        (STATE, lambda state: summarize_state(state, settings.team_id)),
        (DAY, summarize_day),
    ):
        started = perf_counter()
        try:
            response = client.request("GET", endpoint, params={"game_id": game_id})
        except APIHTTPError as exc:
            observation = {"http_status": exc.status_code}
        except APIContractError as exc:
            observation = {"error": type(exc).__name__}
        else:
            observation = {"http_status": 200, "summary": summarize(response)}
        observations[endpoint] = {
            **observation,
            "round_trip_seconds": perf_counter() - started,
        }
    clock = client.clock_samples()
    stamp = clock["server_timestamp"]
    return {
        "mode": settings.mode,
        "observations": observations,
        "local_epoch_minus_last_http_date_seconds": None
        if stamp is None
        else time() - stamp,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path)
    args = parser.parse_args()
    try:
        load_environment(args.env_file)
        settings = Settings.from_env()
        if not settings.token:
            parser.error("Set HEXUDON_TOKEN using the authorized team account")
        if not settings.team_id:
            parser.error("Set HEXUDON_TEAM_ID if it is absent from the team token")
        if not settings.base_url:
            parser.error("Set HEXUDON_BASE_URL to the organizer-provided address")
        result = inspect(
            settings, Client(settings.base_url, settings.token, settings.timeout)
        )
    except APIContractError as exc:
        parser.error(str(exc))
    print(json.dumps(result, indent=2, allow_nan=False))


if __name__ == "__main__":
    main()

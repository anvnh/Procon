"""Run as: python -m hexudon <command> --help"""

from __future__ import annotations

import argparse
import io
import json
import shutil
import sys
from dataclasses import replace
from pathlib import Path

from .api import (
    ROLES,
    APIContractError,
    Client,
    schema_endpoint_details,
    validate_post_body,
)
from .config import (
    TERMINAL_HEURISTICS,
    TRAFFIC_PROFILES,
    Settings,
    effective_game_id,
    load_environment,
    parse_agent_types,
)
from .native_bridge import plan_day, prepare_game, rollout, select_roles, validate_game
from .runner import MatchRunner, choose_roles
from .wire import commands_to_dict, normalize_official, official_roles


def load_json(p):
    return json.loads(Path(p).read_text(encoding="utf-8"))


def save_json(p, value):
    path = Path(p)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )


def solve(game: dict, args, output_path: str):
    game, role_info = prepare_game(
        game,
        trials=args.trials,
        seconds=args.seconds,
        seed=args.seed,
        binary=getattr(args, "cpp_binary", None),
    )
    plan = plan_day(
        game,
        trials=args.trials,
        seed=args.seed,
        seconds=args.seconds,
        binary=args.cpp_binary,
        lookahead=args.lookahead,
        terminal_heuristic=args.terminal_heuristic,
        alns_iterations=args.alns_iterations,
        alns_workers=args.alns_workers,
        traffic_profile=args.traffic_profile,
        solver_policy=getattr(args, "settings", Settings()).solver_policy,
    )
    report = plan["report"]
    output = {
        "format": "HEXUDON-NEUTRAL-PLAN-v1",
        "warning": "Neutral JSON, not necessarily the organizer POST schema",
        "agents": commands_to_dict(game, plan["commands"], binary=args.cpp_binary),
        "official_actions": plan["official_actions"],
        "report": report,
        "role_selection": role_info,
        "score_checked": report.get("score"),
    }
    save_json(output_path, output)
    return game, plan


def make_parser(settings: Settings | None = None):
    settings = settings or Settings()
    p = argparse.ArgumentParser(
        prog="python -m hexudon",
        description="HEXUDON offline optimizer and official API match runner (.env supported)",
    )
    p.add_argument("--env-file", help="dotenv file (default: .env in the project root)")
    sub = p.add_subparsers(dest="cmd", required=True)

    def optimizer_options(q, *, lookahead=True):
        q.add_argument("--solver", choices=["cpp"], default=settings.solver)
        q.add_argument(
            "--cpp-binary",
            default=settings.cpp_binary,
            help="native executable (relative to project root)",
        )
        q.add_argument(
            "--trials", type=int, default=settings.trials, help="hub candidate layouts"
        )
        q.add_argument(
            "--seconds",
            type=float,
            default=settings.seconds,
            help="approx. search budget",
        )
        q.add_argument("--seed", type=int, default=settings.seed)
        if lookahead:
            q.add_argument(
                "--lookahead",
                type=int,
                choices=range(1, 5),
                default=settings.lookahead,
                help="days in the initial lookahead, including today",
            )
            q.add_argument(
                "--terminal-heuristic",
                choices=TERMINAL_HEURISTICS,
                default=settings.terminal_heuristic,
            )
            q.add_argument(
                "--alns-iterations",
                type=int,
                default=settings.alns_iterations,
                help="base iterations per ALNS worker (0 uses only lookahead)",
            )
            q.add_argument(
                "--alns-workers",
                type=int,
                choices=range(1, 9),
                default=settings.alns_workers,
            )
            q.add_argument(
                "--traffic-profile",
                choices=TRAFFIC_PROFILES,
                default=settings.traffic_profile,
            )

    def connection_options(q):
        q.add_argument("--base-url", default=settings.base_url)
        q.add_argument("--game-id", default=settings.game_id)
        q.add_argument("--team-id", default=settings.team_id)
        q.add_argument("--mode", choices=["practice", "active"], default=settings.mode)

    s = sub.add_parser("solve", help="solve one normalized day; no HTTP")
    s.add_argument("--input", required=True)
    s.add_argument("--output", default="plan.json")
    optimizer_options(s)

    r = sub.add_parser("roles", help="select agent roles from normalized config")
    r.add_argument("--input", required=True)
    r.add_argument("--output", default="roles_selected.json")
    optimizer_options(r, lookahead=False)

    c = sub.add_parser("rollout", help="simulate remaining days offline")
    c.add_argument("--input", required=True)
    c.add_argument("--output", default="rollout.json")
    optimizer_options(c)

    a = sub.add_parser(
        "inspect-api", help="download and summarize live /openapi.json (GET only)"
    )
    a.add_argument("--base-url", default=settings.base_url)
    a.add_argument("--output", default="openapi.json")

    f = sub.add_parser("fetch", help="fetch raw official config/day (GET only)")
    connection_options(f)
    f.add_argument(
        "--endpoint",
        choices=["config", "day", "state", "board", "result"],
        default="config",
    )
    f.add_argument("--query-field", default="game_id")
    f.add_argument("--output", default="raw_api.json")

    x = sub.add_parser(
        "normalize-api", help="convert captured official JSON to the offline model"
    )
    x.add_argument("--config", required=True)
    x.add_argument("--day", required=True)
    x.add_argument(
        "--history", help="JSON with server-confirmed seen_global for day 2+"
    )
    x.add_argument("--output", default="normalized.json")

    v = sub.add_parser(
        "play-api",
        help="prepare/submit one API cycle; .env supplies connection settings",
    )
    connection_options(v)
    v.add_argument(
        "--output", default=None, help="optional extra copy of the official payload"
    )
    v.add_argument(
        "--submit",
        action="store_true",
        help="ACTUALLY send POST request; omitted by default",
    )
    v.add_argument(
        "--openapi-file",
        default=None,
        help="local OpenAPI file to validate POST; otherwise fetch live schema",
    )
    v.add_argument(
        "--confirm-active",
        action="store_true",
        help="mandatory guard when POSTing an Active match",
    )
    optimizer_options(v)

    live = sub.add_parser(
        "run-api", help="select roles and play successive days using .env settings"
    )
    connection_options(live)
    live.add_argument(
        "--submit", action="store_true", help="send roles/actions (otherwise dry run)"
    )
    live.add_argument(
        "--once", action="store_true", help="process one state update and exit"
    )
    live.add_argument(
        "--confirm-active",
        action="store_true",
        help="allow submissions to an Active match",
    )
    live.add_argument(
        "--openapi-file", help="use a captured OpenAPI schema instead of downloading it"
    )
    live.add_argument("--poll-seconds", type=float, default=settings.poll_seconds)
    live.add_argument("--runtime-dir", default=settings.runtime_dir)
    live.add_argument("--agent-types", help="override agent types, e.g. 0,0,0,1")
    optimizer_options(live)

    ar = sub.add_parser("roles-api", help="build role JSON and optionally POST to API")
    ar.add_argument(
        "--input", help="optional normalized pre-match JSON; otherwise fetch config"
    )
    connection_options(ar)
    ar.add_argument("--agent-types", help="override agent types, e.g. 0,0,0,1")
    ar.add_argument("--output", default="official_roles_dry_run.json")
    ar.add_argument("--submit", action="store_true")
    ar.add_argument("--confirm-active", action="store_true")
    ar.add_argument("--openapi-file", default=None)
    optimizer_options(ar, lookahead=False)
    return p


def api_client(args):
    settings = getattr(args, "settings", None) or Settings.from_env()
    token = settings.token
    if not token:
        raise APIContractError("Set HEXUDON_TOKEN (or HEXUDON_API_KEY) in .env")
    return Client(args.base_url, token, timeout=settings.timeout)


def live_settings(args):
    settings = getattr(args, "settings", None) or Settings.from_env()
    return replace(
        settings,
        base_url=args.base_url,
        game_id=args.game_id,
        team_id=args.team_id,
        mode=args.mode,
        seconds=args.seconds,
        trials=args.trials,
        seed=args.seed,
        solver=getattr(args, "solver", settings.solver),
        cpp_binary=getattr(args, "cpp_binary", settings.cpp_binary),
        lookahead=getattr(args, "lookahead", settings.lookahead),
        terminal_heuristic=getattr(
            args, "terminal_heuristic", settings.terminal_heuristic
        ),
        alns_iterations=getattr(args, "alns_iterations", settings.alns_iterations),
        alns_workers=getattr(args, "alns_workers", settings.alns_workers),
        traffic_profile=getattr(args, "traffic_profile", settings.traffic_profile),
        poll_seconds=getattr(args, "poll_seconds", settings.poll_seconds),
        runtime_dir=getattr(args, "runtime_dir", settings.runtime_dir),
        agent_types=(
            parse_agent_types(args.agent_types)
            if getattr(args, "agent_types", None) is not None
            else settings.agent_types
        ),
    )


def run(args):
    if args.cmd in ("run-api", "play-api"):
        runner = MatchRunner(
            live_settings(args),
            api_client(args),
            submit=args.submit,
            once=args.cmd == "play-api" or getattr(args, "once", False),
            confirm_active=args.confirm_active,
            openapi_file=args.openapi_file,
        )
        runner.run()
        if getattr(args, "output", None) and runner.payload_path is not None:
            copy_payload(runner.payload_path, args.output)
        return
    if args.cmd == "solve":
        game = load_json(args.input)
        _, plan = solve(game, args, args.output)
        report = plan["report"]
        print("Validated neutral plan:", args.output)
        print("Score:", report["score"])
        return
    if args.cmd == "roles":
        game = load_json(args.input)
        selected, report = prepare_game(
            game,
            trials=args.trials,
            seed=args.seed,
            seconds=args.seconds,
            binary=args.cpp_binary,
        )
        save_json(args.output, selected)
        print("Selected roles:", report)
        print("Saved:", args.output)
        return
    if args.cmd == "rollout":
        game = load_json(args.input)
        game, _ = prepare_game(
            game, trials=2, seconds=args.seconds, seed=args.seed, binary=args.cpp_binary
        )
        out = rollout(
            game,
            trials=args.trials,
            seconds=args.seconds,
            seed=args.seed,
            binary=args.cpp_binary,
            lookahead=args.lookahead,
            terminal_heuristic=args.terminal_heuristic,
            alns_iterations=args.alns_iterations,
            alns_workers=args.alns_workers,
            traffic_profile=args.traffic_profile,
        )
        save_json(args.output, out)
        print(
            "Offline multi-day projection:",
            {
                k: out[k]
                for k in ("new_match_types", "sum_daily_types", "total_servings")
            },
        )
        return
    if args.cmd == "inspect-api":
        settings = getattr(args, "settings", None) or Settings.from_env()
        c = Client(args.base_url, settings.token, timeout=settings.timeout)
        spec = c.openapi()
        save_json(args.output, spec)
        details = schema_endpoint_details(spec)
        print(json.dumps(details, ensure_ascii=False, indent=2)[:9000])
        print("Full OpenAPI saved:", args.output)
        return
    if args.cmd == "fetch":
        from .api import CONFIG, DAY, RESULT, STATE

        client = api_client(args)
        gid = effective_game_id(args.game_id, args.team_id, args.mode)
        endpoints = {
            "config": CONFIG,
            "day": DAY,
            "state": STATE,
            "board": "/api/game/board",
            "result": RESULT,
        }
        result = client.request(
            "GET", endpoints[args.endpoint], params={args.query_field: gid}
        )
        save_json(args.output, result)
        print("Saved raw API response to", args.output)
        return
    if args.cmd == "normalize-api":
        settings = getattr(args, "settings", None) or Settings()
        binary = settings.cpp_binary
        seen = load_json(args.history)["seen_global"] if args.history else None
        game = normalize_official(
            load_json(args.config), load_json(args.day), seen_global=seen, binary=binary
        )
        validate_game(game, binary=binary)
        save_json(args.output, game)
        print("Normalized organizer response:", args.output)
        return
    if args.cmd == "roles-api":
        settings = live_settings(args)
        client = api_client(args)
        if args.submit:
            role_input = load_json(args.input) if args.input else None
            runner = MatchRunner(
                settings,
                client,
                submit=True,
                once=True,
                roles_only=True,
                role_input=role_input,
                confirm_active=args.confirm_active,
                openapi_file=args.openapi_file,
            )
            runner.run()
            if runner.payload_path is not None:
                copy_payload(runner.payload_path, args.output)
            return
        gid = effective_game_id(args.game_id, args.team_id, args.mode)
        if args.input:
            game = load_json(args.input)
            if settings.agent_types is not None:
                types = list(settings.agent_types)
            else:
                types, _ = select_roles(
                    game,
                    trials=args.trials,
                    seconds=args.seconds,
                    seed=args.seed,
                    binary=args.cpp_binary,
                )
            body = official_roles(types, gid)
        else:
            from .api import CONFIG

            config = client.request("GET", CONFIG, params={"game_id": gid})
            types, reason = choose_roles(config, settings)
            body = {"game_id": gid, "types": types}
            print("Role selection:", reason)
        spec = load_json(args.openapi_file) if args.openapi_file else client.openapi()
        validate_post_body(spec, ROLES, body)
        save_json(args.output, body)
        print("Prepared official roles payload:", args.output)
        print("DRY RUN: nothing was POSTed.")
        return
    raise ValueError("unsupported subcommand")


def copy_payload(source: Path, output: str) -> None:
    destination = Path(output)
    if source.resolve() == destination.resolve():
        return
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, destination)


def main(argv=None):
    # Keep Vietnamese report labels readable in Windows terminals and redirected logs.
    for stream in (sys.stdout, sys.stderr):
        if isinstance(stream, io.TextIOWrapper):
            stream.reconfigure(encoding="utf-8")
    try:
        bootstrap = argparse.ArgumentParser(add_help=False)
        bootstrap.add_argument("--env-file")
        early, remaining = bootstrap.parse_known_args(argv)
        load_environment(early.env_file)
        settings = Settings.from_env()
        parser = make_parser(settings)
        args = parser.parse_args(remaining)
        args.settings = settings
        run(args)
    except (ValueError, APIContractError, OSError, KeyError) as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("Stopped. Runtime state was preserved.", file=sys.stderr)
        return 130
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

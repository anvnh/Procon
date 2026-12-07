"""Daily API workflow with confirmed history, deadlines and resumable submissions."""

from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path

from .api import (
    ACTIONS_HISTORY,
    ACTIVE_ACTIONS,
    CONFIG,
    DAY,
    PRACTICE_ACTIONS,
    REPLAY,
    RESULT,
    ROLES,
    STATE,
    APIContractError,
    APIHTTPError,
    APITransportError,
    Client,
    validate_post_body,
)
from .config import Settings, effective_game_id
from .native_bridge import binary_path, choose_official_roles, plan_day, request_native
from .wire import confirmed_types, normalize_official, official_plan, team_snapshot


def write_json(path: str | Path, value) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    temporary.replace(path)


def check_acknowledgement(response: dict) -> None:
    if not isinstance(response, dict):
        raise APIContractError("Submission response must be a JSON object")
    rejected = any(
        response.get(key) is False for key in ("valid", "ok", "accepted", "success")
    )
    rejected |= str(response.get("status", "")).lower() in (
        "invalid",
        "rejected",
        "error",
    )
    rejected |= bool(response.get("error") or response.get("errors"))
    if rejected:
        raise APIContractError(
            "Server rejected the submission; see the saved response JSON"
        )


def load_checkpoint(path: Path) -> dict:
    """Load resumable state without allowing corrupt data to drive a POST."""
    if not path.exists():
        return {"submitted_days": [], "pending": None}
    try:
        checkpoint = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise APIContractError(
            f"Invalid runtime checkpoint {path}; inspect or move it before restarting"
        ) from exc
    if not isinstance(checkpoint, dict):
        raise APIContractError(
            f"Invalid runtime checkpoint {path}: expected a JSON object"
        )
    days = checkpoint.get("submitted_days")
    if not isinstance(days, list) or any(
        type(day) is not int or day < 0 for day in days
    ):
        raise APIContractError(
            f"Invalid runtime checkpoint {path}: submitted_days must contain nonnegative integers"
        )
    # Old versions could append the same acknowledged day more than once.
    checkpoint["submitted_days"] = list(dict.fromkeys(days))
    pending = checkpoint.get("pending")
    if pending is not None:
        if (
            not isinstance(pending, dict)
            or pending.get("kind") not in ("roles", "actions")
            or not isinstance(pending.get("body"), dict)
        ):
            raise APIContractError(
                f"Invalid runtime checkpoint {path}: malformed pending POST record"
            )
        if pending["kind"] == "actions":
            day = pending["body"].get("day")
            if type(day) is not int or day < 0:
                raise APIContractError(
                    f"Invalid runtime checkpoint {path}: pending action has no valid day"
                )
    return checkpoint


def choose_roles(
    config: dict,
    settings: Settings,
    *,
    seconds: float | None = None,
    role_input: dict | None = None,
):
    result = choose_official_roles(
        config,
        types=settings.agent_types,
        trials=settings.trials,
        seed=settings.seed,
        seconds=seconds if seconds is not None else settings.seconds,
        role_input=role_input,
        binary=settings.cpp_binary,
    )
    return result["types"], result["reason"]


class MatchRunner:
    def __init__(
        self,
        settings: Settings,
        client: Client,
        *,
        submit: bool = False,
        once: bool = False,
        confirm_active: bool = False,
        openapi_file: str | None = None,
        roles_only: bool = False,
        role_input: dict | None = None,
        log=print,
    ):
        if submit and settings.mode == "active" and not confirm_active:
            raise APIContractError("Active submissions require --confirm-active")
        self.settings, self.client = settings, client
        # Resolve the native executable before any game request/submission.
        binary_path(settings.cpp_binary)
        self._native(
            "validate_runtime",
            trials=settings.trials,
            seed=settings.seed,
            seconds=settings.seconds,
            poll_seconds=settings.poll_seconds,
            margin=settings.deadline_margin,
        )
        self.submit, self.once, self.log = submit, once, log
        self.roles_only, self.role_input = roles_only, role_input
        self.payload_path: Path | None = None
        self.game_id = effective_game_id(
            settings.game_id, settings.team_id, settings.mode
        )
        identity = (
            f"{settings.base_url}|{self.game_id}|{settings.team_id}|{settings.mode}"
        )
        self.directory = (
            Path(settings.runtime_dir)
            / hashlib.sha256(identity.encode()).hexdigest()[:16]
        )
        self.directory.mkdir(parents=True, exist_ok=True)
        self.checkpoint_path = self.directory / "checkpoint.json"
        self.checkpoint = load_checkpoint(self.checkpoint_path)
        self.config: dict | None = None
        self.spec = (
            json.loads(Path(openapi_file).read_text(encoding="utf-8"))
            if openapi_file
            else client.openapi()
        )
        self._message = None
        self._dispatch_overheads = []

    def _save(self):
        write_json(self.checkpoint_path, self.checkpoint)

    def _mark_submitted(self, wire_day):
        if wire_day not in self.checkpoint["submitted_days"]:
            self.checkpoint["submitted_days"].append(wire_day)

    def _get(self, endpoint):
        return self.client.request("GET", endpoint, params={"game_id": self.game_id})

    def _native(self, operation, **values):
        return request_native(
            {"operation": operation, **values}, binary=self.settings.cpp_binary
        )["result"]

    def _timing(self, state, field, observed_at, day_data=None, *, margin=None):
        return self._native(
            "timing",
            state=state,
            field=field,
            observed_at=observed_at,
            now=time.monotonic(),
            ends_at=(day_data or {}).get("endsAt"),
            clock=self.client.clock_samples(),
            seconds=self.settings.seconds,
            margin=self.settings.deadline_margin if margin is None else margin,
        )

    def _wait(self, message):
        if message != self._message:
            self.log(message)
            self._message = message
        return "waiting"

    def _road_history(self, wire_day, agents):
        history = []
        for day in range(wire_day - 1, max(-1, wire_day - 3), -1):
            occupancy = None
            if day in self.checkpoint["submitted_days"]:
                path = self.directory / f"day-{day:03d}.report.json"
                try:
                    report = json.loads(path.read_text(encoding="utf-8"))
                    if day != wire_day - 1 or report.get("end_agents") == agents:
                        occupancy = report.get("road_stay")
                except (OSError, ValueError, AttributeError):
                    pass
            history.append(occupancy if isinstance(occupancy, dict) else None)
        return history

    def _config(self) -> dict:
        config = self.config
        board = config.get("map") if isinstance(config, dict) else None
        if config is None or not isinstance(board, dict) or not board.get("cells"):
            config = self._get(CONFIG)
            self.config = config
            if isinstance(config.get("is_practice"), bool) and (
                config["is_practice"] != (self.settings.mode == "practice")
            ):
                raise APIContractError(
                    "HEXUDON_MODE does not match the server match type"
                )
            if self.settings.mode == "practice" and config.get("no_reset"):
                raise APIContractError(
                    "This is competitive practice; the runner supports Active and ordinary Practice"
                )
            write_json(self.directory / "config.json", config)
            previous = self.checkpoint.get("startsAt")
            current = config.get("startsAt")
            # An omitted startsAt is not evidence that a new match has begun.
            if previous is not None and current is not None and previous != current:
                self.checkpoint = {"submitted_days": [], "pending": None}
            if current is not None:
                self.checkpoint["startsAt"] = current
            self._save()
        return config

    def _reconcile(self, state, team):
        pending = self.checkpoint.get("pending")
        if not pending:
            return
        if pending["kind"] == "roles" and team.get("types_selected"):
            self.checkpoint["roles_sent"] = True
        elif pending["kind"] == "actions" and self._server_submitted(
            team, pending["body"]["day"], current_day=state.get("day")
        ):
            # A day transition alone does not prove that the uncertain POST was
            # accepted: the server may simply have closed the day without it.
            self._mark_submitted(pending["body"]["day"])
        else:
            raise APIContractError(
                "A previous POST has an uncertain result. Check server state and "
                f"{self.checkpoint_path} before clearing its pending entry; no POST was retried."
            )
        self.checkpoint["pending"] = None
        self._save()

    def _server_submitted(self, team, wire_day, *, current_day):
        # Query history even when the state counter is zero: state and history
        # can be observed on opposite sides of a server update.
        try:
            history = self._get(ACTIONS_HISTORY)
        except APIHTTPError as exc:
            if exc.status_code not in (403, 404, 409):
                raise
            if wire_day != current_day:
                return False
            count = team.get("submit_count")
            if count is None:
                raise APIContractError(
                    "Cannot determine whether this day was submitted: action history and "
                    "submit_count are both unavailable"
                ) from exc
            if type(count) is not int or count < 0:
                raise APIContractError(
                    "Team submit_count must be a nonnegative integer"
                )
            # submit_count is the only current-day evidence available here.
            # days_submitted is a cumulative submission total and must not be
            # compared with a zero-based day index.
            return count > 0
        rows = history.get("actions")
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise APIContractError("Submission history is missing its actions list")
        return any(
            str(row.get("team_id")) == str(self.settings.team_id)
            and row.get("day") == wire_day
            and row.get("valid") is not False
            for row in rows
        )

    def _refresh_practice_checkpoint(self, team, wire_day):
        """A reset can finish selection before this process observes it.

        startsAt is not a practice-session ID. Require explicit server evidence
        of an empty submission history, and never discard an uncertain POST.
        """
        if (
            self.settings.mode != "practice"
            or self.checkpoint.get("pending")
            or wire_day not in self.checkpoint["submitted_days"]
        ):
            return
        if not all(
            type(team.get(key)) is int and team[key] == 0
            for key in ("submit_count", "days_submitted", "total_servings")
        ):
            return
        if team.get("distinct_types") != []:
            return
        self.checkpoint["submitted_days"] = [
            day for day in self.checkpoint["submitted_days"] if day < wire_day
        ]
        self._save()
        self.log(
            "Practice was reset/rewound: server has no submissions; cleared stale local day markers."
        )

    def _post(self, endpoint, body, kind):
        self.checkpoint["pending"] = {"kind": kind, "body": body}
        self._save()
        try:
            response = self.client.request("POST", endpoint, body=body)
        except APIHTTPError as exc:
            # 5xx/408 can happen after the server has already committed the POST.
            if 400 <= exc.status_code < 500 and exc.status_code != 408:
                self.checkpoint["pending"] = None
                self._save()
            raise
        write_json(
            self.directory
            / (
                "roles.response.json"
                if kind == "roles"
                else f"day-{body['day']:03d}.response.json"
            ),
            response,
        )
        try:
            check_acknowledgement(response)
        except APIContractError:
            self.checkpoint["pending"] = None
            self._save()
            raise
        self.checkpoint["pending"] = None
        if kind == "roles":
            self.checkpoint["roles_sent"] = True
        else:
            self._mark_submitted(body["day"])
        self._save()
        return response

    def _print_collection_totals(self, state, result):
        try:
            replay = self._get(REPLAY)
        except APIHTTPError as exc:
            if exc.status_code not in (403, 404, 409):
                raise
            replay = None
        summary = self._native(
            "collection_summary",
            config=self._config(),
            team=team_snapshot(state, self.settings.team_id),
            result=result,
            replay=replay,
            team_id=self.settings.team_id,
        )
        bounds = summary["bounds"]
        daily = summary["replay"]
        if daily["daily_results"] is not None:
            write_json(self.directory / "daily-results.json", daily["daily_results"])
        self.log(f"Loại (đã thu thập/tổng): {summary['types']}/{bounds['max_types']}")
        daily_text = (
            daily["maximum"]
            if daily["maximum"] is not None
            else "chưa có đủ dữ liệu server"
        )
        self.log(f"Tổng số loại tối đa đã thu thập 1 ngày: {daily_text}")
        self.log(f"Tổng thu thập: {summary['servings']} suất")
        if bounds["upper_bound"] is not None:
            self.log(
                f"Tổng số quán: {bounds['spot_count']} -> tổng tối đa: {bounds['upper_bound']}"
            )
        else:
            self.log(
                f"Tổng số quán: {bounds['spot_count']} -> tổng tối đa: chưa xác định (thiếu vai trò xe)"
            )

    def tick(self):
        started = time.monotonic()
        self.payload_path = None
        state = self._get(STATE)
        state_at = time.monotonic()
        write_json(self.directory / "state.json", state)
        status = state.get("status")
        if status == "finished":
            if self.roles_only:
                return self._wait("The match has finished.")
            result = self._get(RESULT)
            write_json(self.directory / "result.json", result)
            self.log(f"Match finished. Results: {self.directory}")
            self._print_collection_totals(state, result)
            return "finished"
        if status not in ("selecting_agents", "in_progress"):
            raise APIContractError(f"Unknown match status: {status!r}")
        team = team_snapshot(state, self.settings.team_id)
        config = self._config()
        # A reset re-opens selection and removes the old team's choice/history.
        if (
            status == "selecting_agents"
            and team.get("types_selected") is False
            and not self.checkpoint.get("pending")
            and (self.checkpoint["submitted_days"] or self.checkpoint.get("roles_sent"))
        ):
            self.checkpoint = {
                "startsAt": config.get("startsAt"),
                "submitted_days": [],
                "pending": None,
            }
            self._save()
        self._reconcile(state, team)
        if self.roles_only and status != "selecting_agents":
            return self._wait("The match is outside the agent selection phase.")
        if status == "selecting_agents":
            if (state.get("selection_opens_in") or 0) > 0:
                return self._wait("Waiting for the agent selection window to open...")
            if team.get("types_selected") or (
                "types_selected" not in team and self.checkpoint.get("roles_sent")
            ):
                return self._wait("Agent types selected. Waiting for day 1...")
            seconds = self.settings.seconds
            if self.settings.mode == "active":
                timing = self._timing(state, "selection_deadline_in", state_at)
                remaining = timing["remaining"]
                if remaining is None:
                    raise APIContractError(
                        "Active game is missing its agent selection deadline"
                    )
                seconds = timing["seconds"]
                if not timing["open"]:
                    return self._wait(
                        "Agent selection window is closing; waiting for server state..."
                    )
            types, reason = choose_roles(
                config, self.settings, seconds=seconds, role_input=self.role_input
            )
            body = {"game_id": self.game_id, "types": types}
            validate_post_body(self.spec, ROLES, body)
            payload_path = self.directory / "roles.payload.json"
            write_json(payload_path, body)
            self.log(f"Agent types: {types} ({reason})")
            if self.submit:
                fresh = self._get(STATE)
                fresh_at = time.monotonic()
                if (
                    fresh.get("status") != "selecting_agents"
                    or (fresh.get("selection_opens_in") or 0) > 0
                ):
                    return self._wait("Selection state changed; refreshing...")
                if team_snapshot(fresh, self.settings.team_id).get("types_selected"):
                    return self._wait("Selection state changed; refreshing...")
                if self.settings.mode == "active":
                    timing = self._timing(fresh, "selection_deadline_in", fresh_at)
                    if not timing["open"]:
                        return self._wait("No time remains to submit agent types.")
                self._post(ROLES, body, "roles")
                self.log("Agent types accepted by the server.")
            else:
                self.log(f"DRY RUN: {self.directory / 'roles.payload.json'}")
            self.payload_path = payload_path
            return "roles"

        try:
            day_data = self._get(DAY)
        except APIHTTPError as exc:
            if exc.status_code != 409:
                raise
            fresh = self._get(STATE)
            if fresh.get("status") == status and fresh.get("day") == state.get("day"):
                raise
            return self._wait("Day changed while fetching data; refreshing...")
        wire_day = day_data.get("day")
        if type(wire_day) is not int or wire_day < 0:
            raise APIContractError("GET /day must contain a zero-based integer day")
        if state.get("day") != wire_day:
            return self._wait("Day changed while fetching data; refreshing...")
        self._refresh_practice_checkpoint(team, wire_day)
        if wire_day in self.checkpoint["submitted_days"] or self._server_submitted(
            team, wire_day, current_day=state.get("day")
        ):
            return self._wait(
                f"API day {wire_day} already submitted. Waiting for the next day..."
            )
        received = time.monotonic()
        game = normalize_official(
            config,
            day_data,
            seen_global=confirmed_types(state, self.settings.team_id),
            binary=self.settings.cpp_binary,
        )
        if (
            self.settings.lookahead > 1
            or self.settings.alns_iterations
            or self.settings.traffic_profile != "stage2"
        ):
            game["road_history"] = self._road_history(wire_day, game["agents"])
        seconds = self.settings.seconds
        margin = self.settings.deadline_margin
        if self._dispatch_overheads:
            margin = max(margin, max(self._dispatch_overheads) + 0.25)
        if self.settings.mode == "active":
            timing = self._timing(
                state, "day_deadline_in", state_at, day_data, margin=margin
            )
            remaining = timing["remaining"]
            if remaining is None:
                raise APIContractError("Active game is missing its day deadline")
            seconds = timing["seconds"]
            if not timing["open"]:
                return self._wait(
                    "Day deadline is too close; waiting for the next day..."
                )
        planning = time.monotonic()
        plan = plan_day(
            game,
            binary=self.settings.cpp_binary,
            trials=self.settings.trials,
            seed=self.settings.seed,
            seed_offset=wire_day,
            seconds=seconds,
            lookahead=self.settings.lookahead,
            terminal_heuristic=self.settings.terminal_heuristic,
            alns_iterations=self.settings.alns_iterations,
            alns_workers=self.settings.alns_workers,
            traffic_profile=self.settings.traffic_profile,
        )
        report = plan["report"]
        serializing = time.monotonic()
        body = official_plan(game, plan, self.game_id, binary=self.settings.cpp_binary)
        endpoint = (
            PRACTICE_ACTIONS if self.settings.mode == "practice" else ACTIVE_ACTIONS
        )
        validate_post_body(self.spec, endpoint, body)
        report["timing"] = {
            "state_retrieval_seconds": received - started,
            "state_preparation_seconds": planning - received,
            "solver_wall_seconds": serializing - planning,
            "validation_and_serialization_seconds": time.monotonic() - serializing,
            "solver_budget_seconds": seconds,
            "deadline_margin_seconds": margin,
        }
        write_json(self.directory / f"day-{wire_day:03d}.input.json", day_data)
        payload_path = self.directory / f"day-{wire_day:03d}.payload.json"
        write_json(payload_path, body)
        report_path = self.directory / f"day-{wire_day:03d}.report.json"
        write_json(report_path, report)
        self.log(
            f"Day {game['day']}: {report['score']}; payload: {self.directory / f'day-{wire_day:03d}.payload.json'}"
        )
        if not self.submit:
            self.log("DRY RUN: no game requests were POSTed.")
            self.payload_path = payload_path
            return "planned"
        rechecking = time.monotonic()
        fresh = self._get(STATE)
        fresh_at = time.monotonic()
        if fresh.get("status") != "in_progress" or fresh.get("day") != wire_day:
            return self._wait(
                "Day closed during planning; discarding the stale payload..."
            )
        fresh_team = team_snapshot(fresh, self.settings.team_id)
        if self._server_submitted(fresh_team, wire_day, current_day=fresh.get("day")):
            return self._wait("The server already has a submission for this day.")
        if self.settings.mode == "active":
            timing = self._timing(fresh, "day_deadline_in", fresh_at, day_data)
            remaining = timing["remaining"]
            if remaining is None:
                return self._wait(
                    "Cannot confirm the current day deadline; not submitting."
                )
            if not timing["open"]:
                return self._wait("No time remains to submit this plan.")
        posting = time.monotonic()
        self._post(endpoint, body, "actions")
        acknowledged = time.monotonic()
        dispatch_overhead = acknowledged - serializing
        self._dispatch_overheads = [*self._dispatch_overheads[-3:], dispatch_overhead]
        report["timing"].update(
            pre_submission_check_seconds=posting - rechecking,
            submission_round_trip_seconds=acknowledged - posting,
            total_to_acknowledgement_seconds=acknowledged - started,
            overhead_after_solver_seconds=dispatch_overhead,
        )
        write_json(report_path, report)
        self.payload_path = payload_path
        # History always comes from subsequent GET /state, never from this prediction.
        predicted_servings = report.get("score", {}).get("servings", "?")
        self.log(
            f"Day {game['day']}: submission acknowledged; predicted servings {predicted_servings}."
        )
        return "submitted"

    def run(self):
        failures = 0
        while True:
            try:
                phase = self.tick()
                failures = 0
            except (APIHTTPError, APITransportError) as exc:
                retryable = exc.method == "GET" and (
                    isinstance(exc, APITransportError)
                    or exc.status_code in (429, 500, 502, 503, 504)
                )
                if not retryable or self.once or failures >= 4:
                    raise
                retry = self._native(
                    "retry_policy",
                    failures=failures,
                    poll_seconds=self.settings.poll_seconds,
                    retry_after=getattr(exc, "retry_after", None),
                )
                failures, delay = retry["failures"], retry["delay"]
                self.log(
                    f"Temporary GET failure; retrying in {delay:g}s ({failures}/4)."
                )
                time.sleep(delay)
                continue
            if (
                phase == "finished"
                or self.once
                or not self.submit
                and phase in ("roles", "planned")
            ):
                return phase
            time.sleep(self.settings.poll_seconds)

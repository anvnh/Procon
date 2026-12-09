"""Daily API workflow with confirmed history, deadlines and resumable submissions."""

from __future__ import annotations

import hashlib
import json
import math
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
from .native_bridge import (
    binary_path, choose_official_roles, plan_day, request_native, simulate_official,
)
from .wire import confirmed_types, normalize_official, official_plan, team_snapshot


def write_json(path: str | Path, value) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(
        json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    temporary.replace(path)


class SubmissionRejected(APIContractError):
    pass


def check_acknowledgement(response: dict, expected_day: int | None) -> None:
    if not isinstance(response, dict):
        raise APIContractError("Submission response must be a JSON object")
    if expected_day is not None and "day" in response and (
        type(response["day"]) is not int or response["day"] != expected_day
    ):
        raise APIContractError("Submission acknowledgement refers to a different day")
    flags = [response.get(key) for key in ("valid", "ok", "accepted", "success")]
    status = str(response.get("status", "")).strip().lower()
    rejected = any(flag is False for flag in flags) or status in ("invalid", "rejected", "error")
    rejected |= bool(response.get("error") or response.get("errors"))
    if rejected:
        raise SubmissionRejected(
            "Server rejected the submission; see the saved response JSON"
        )
    if not any(flag is True for flag in flags) and status not in ("ok", "accepted", "valid", "success"):
        raise APIContractError("Submission response did not confirm acceptance; pending POST retained")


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
    unverified = checkpoint.get("unverified_road_days", [])
    if not isinstance(unverified, list) or any(type(day) is not int or day < 0 for day in unverified):
        raise APIContractError(f"Invalid runtime checkpoint {path}: invalid road history markers")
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
    timeout: float | None = None,
):
    result = choose_official_roles(
        config,
        types=settings.agent_types,
        trials=settings.trials,
        seed=settings.seed,
        seconds=seconds if seconds is not None else settings.seconds,
        role_input=role_input,
        binary=settings.cpp_binary,
        timeout=timeout,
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
        capabilities = self._native(
            "validate_runtime",
            trials=settings.trials,
            seed=settings.seed,
            seconds=settings.seconds,
            poll_seconds=settings.poll_seconds,
            margin=settings.deadline_margin,
            solver_policy=settings.solver_policy,
        )
        if settings.solver_policy != "recovery" and capabilities.get("solver_policy") != settings.solver_policy:
            raise APIContractError("C++ solver does not support the configured policy. Rebuild with sh cpp/build.sh")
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

    def _mark_submitted(self, wire_day, *, road_verified=True):
        if wire_day not in self.checkpoint["submitted_days"]:
            self.checkpoint["submitted_days"].append(wire_day)
        unverified = self.checkpoint.setdefault("unverified_road_days", [])
        if not road_verified and wire_day not in unverified:
            unverified.append(wire_day)
        elif road_verified and wire_day in unverified:
            unverified.remove(wire_day)

    @staticmethod
    def _window_timeout(deadline, maximum):
        if deadline is None:
            return maximum
        return max(0.001, min(maximum, deadline - time.monotonic()))

    def _get(self, endpoint, *, deadline=None):
        return self.client.request(
            "GET", endpoint, params={"game_id": self.game_id},
            timeout=self._window_timeout(deadline, self.settings.timeout),
        )

    def _native(self, operation, **values):
        return request_native(
            {"operation": operation, **values}, binary=self.settings.cpp_binary, timeout=5.0,
        )["result"]

    def _timing(self, state, field, observed_at, day_data=None, *, margin=None):
        now = time.monotonic()
        timing = self._native(
            "timing",
            state=state,
            field=field,
            observed_at=observed_at,
            now=now,
            ends_at=(day_data or {}).get("endsAt"),
            clock=self.client.clock_samples(),
            seconds=self.settings.seconds,
            margin=self.settings.deadline_margin if margin is None else margin,
        )
        remaining = timing["remaining"]
        timing["deadline"] = None if remaining is None else now + remaining
        return timing

    @staticmethod
    def _selection_has_opened(state):
        opens_in = state.get("selection_opens_in")
        if opens_in is None:
            return True
        if type(opens_in) not in (float, int) or (isinstance(opens_in, float) and not math.isfinite(opens_in)):
            raise APIContractError("selection_opens_in must be numeric or null")
        return opens_in <= 0

    @staticmethod
    def _types_selected(team):
        selected = team.get("types_selected")
        if "types_selected" in team and type(selected) is not bool:
            raise APIContractError("Team types_selected must be a boolean")
        return selected

    def _wait(self, message):
        if message != self._message:
            self.log(message)
            self._message = message
        return "waiting"

    def _road_history(self, wire_day, agents):
        history = []
        for day in range(wire_day - 1, max(-1, wire_day - 3), -1):
            occupancy = None
            if day in self.checkpoint["submitted_days"] and day not in self.checkpoint.get("unverified_road_days", ()):
                path = self.directory / f"day-{day:03d}.report.json"
                try:
                    report = json.loads(path.read_text(encoding="utf-8"))
                    if day != wire_day - 1 or report.get("end_agents") == agents:
                        occupancy = report.get("road_stay")
                except (OSError, ValueError, AttributeError):
                    pass
            history.append(occupancy if isinstance(occupancy, dict) else None)
        return history

    def _previous_observation(self, wire_day):
        previous = wire_day - 1
        if previous not in self.checkpoint["submitted_days"]:
            return None
        try:
            data = json.loads((self.directory / f"day-{previous:03d}.input.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if isinstance(data, dict) and type(data.get("day")) is int and data["day"] == previous:
            return {key: data[key] for key in ("day", "traffics", "others") if key in data}
        return None

    def _config(self) -> dict:
        config = self.config
        board = config.get("map") if isinstance(config, dict) else None
        if config is None or config.get("board_withheld") or not isinstance(board, dict) or not board.get("cells"):
            config = self._get(CONFIG)
            if "is_practice" in config and type(config["is_practice"]) is not bool:
                raise APIContractError("Config is_practice must be a boolean")
            if "is_practice" in config and (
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
            self.config = config
        return config

    def _reconcile(self, state, team):
        pending = self.checkpoint.get("pending")
        if not pending:
            return
        body = pending["body"]
        if pending["kind"] == "roles":
            confirmed = self._types_selected(team) is True
            if confirmed:
                self.checkpoint["roles_sent"] = True
        else:
            confirmed, actions = self._submission_evidence(team, body["day"], current_day=state.get("day"))
            # An accepted action from another process can resolve duplicate
            # prevention without confirming the occupancy in this report.
            if confirmed:
                self._mark_submitted(body["day"], road_verified=actions is not None and actions == body.get("actions"))
        if not confirmed:
            raise APIContractError(
                "A previous POST has an uncertain result. Check server state and "
                f"{self.checkpoint_path} before clearing its pending entry; no POST was retried."
            )
        self.checkpoint["pending"] = None
        self._save()

    def _server_submitted(self, team, wire_day, *, current_day, deadline=None):
        return self._submission_evidence(team, wire_day, current_day=current_day, deadline=deadline)[0]

    def _submission_evidence(self, team, wire_day, *, current_day, deadline=None):
        # Query history even when the state counter is zero: state and history
        # can be observed on opposite sides of a server update.
        try:
            history = self._get(ACTIONS_HISTORY, deadline=deadline)
        except APIHTTPError as exc:
            if exc.status_code not in (403, 404, 409):
                raise
            if wire_day != current_day:
                return False, None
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
            return count > 0, None
        rows = history.get("actions")
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise APIContractError("Submission history is missing its actions list")
        matching = [row for row in rows
                    if str(row.get("team_id")) == str(self.settings.team_id)
                    and type(row.get("day")) is int and row["day"] == wire_day
                    and row.get("valid") is not False]
        if not matching:
            return False, None
        actions = matching[0].get("actions")
        if not isinstance(actions, list) or any(row.get("actions") != actions for row in matching):
            actions = None
        return True, actions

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

    def _post(self, endpoint, body, kind, *, deadline=None):
        if deadline is not None and time.monotonic() >= deadline:
            return False
        self.checkpoint["pending"] = {"kind": kind, "body": body}
        self._save()
        if deadline is not None and time.monotonic() >= deadline:
            self.checkpoint["pending"] = None
            self._save()
            return False
        try:
            response = self.client.request(
                "POST", endpoint, body=body,
                timeout=self._window_timeout(deadline, self.settings.timeout),
            )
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
            check_acknowledgement(response, body.get("day"))
        except SubmissionRejected:
            self.checkpoint["pending"] = None
            self._save()
            raise
        self.checkpoint["pending"] = None
        if kind == "roles":
            self.checkpoint["roles_sent"] = True
        else:
            self._mark_submitted(body["day"])
        self._save()
        return True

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
        self.log(f"Global types collected / available: {summary['types']}/{bounds['max_types']}")
        daily_text = (
            daily["maximum"]
            if daily["maximum"] is not None
            else "server history incomplete"
        )
        self.log(f"Highest daily distinct count: {daily_text}")
        self.log(f"Total servings: {summary['servings']}")
        upper = bounds["upper_bound"] if bounds["upper_bound"] is not None else "unknown agent roles"
        self.log(f"Spots: {bounds['spot_count']}. Serving upper bound: {upper}")

    def _plan_payload(self, game, wire_day, seconds, deadline):
        requested = self.settings.solver_policy
        search_until = time.monotonic() + seconds
        failed_phase = "search"

        def validated_plan(policy, allowance):
            nonlocal failed_phase
            failed_phase = "search"
            # Allow a short exit interval for serialization after the native search cutoff.
            timeout = None if deadline is None else self._window_timeout(deadline, allowance + 0.25)
            plan = plan_day(
                game,
                binary=self.settings.cpp_binary,
                trials=self.settings.trials,
                seed=self.settings.seed,
                seed_offset=wire_day,
                seconds=allowance,
                lookahead=self.settings.lookahead,
                terminal_heuristic=self.settings.terminal_heuristic,
                alns_iterations=self.settings.alns_iterations,
                alns_workers=self.settings.alns_workers,
                traffic_profile=self.settings.traffic_profile,
                solver_policy=policy,
                timeout=timeout,
            )
            serializing = time.monotonic()
            failed_phase = "validation"
            body = official_plan(
                game, plan, self.game_id, binary=self.settings.cpp_binary,
                timeout=self._window_timeout(deadline, 5.0),
            )
            if body != {"game_id": self.game_id, "day": wire_day, "actions": plan["official_actions"]}:
                raise APIContractError("C++ validation returned a different action payload")
            return plan["report"], body, serializing

        try:
            return validated_plan(requested, seconds)
        except APIContractError:
            reason = f"native_{failed_phase}_failed"
            cutoff = min(search_until, deadline) if deadline is not None else search_until
            allowance = cutoff - time.monotonic() - 0.025
            if requested != "recovery" and allowance >= 0.05:
                self.log(f"Native {failed_phase} failed. Trying Recovery within the remaining solver budget.")
                try:
                    report, body, serializing = validated_plan("recovery", allowance)
                except APIContractError:
                    pass
                else:
                    report["solver_policy"].update(requested=requested, selected=None, reason="native_failure",
                                                   fallback_reason=reason)
                    report["fallback"] = reason
                    return report, body, serializing
            if deadline is not None and time.monotonic() >= deadline:
                return None
            self.log(f"Native {failed_phase} failed. Validating a full-day wait using the current state.")
            serializing = time.monotonic()
            actions = [[-game["steps"]] for _ in game["agents"]]
            report = simulate_official(
                game, actions, binary=self.settings.cpp_binary,
                timeout=self._window_timeout(deadline, 5.0),
            )
            if report.get("official_actions") != actions or report.get("valid_locally") is not True:
                raise APIContractError("C++ did not validate the full-day wait")
            report["fallback"] = reason
            report["solver_policy"] = {
                "requested": requested, "selected": None, "effective": "wait",
                "reason": "native_failure", "plan_source": "full_day_wait", "fallback_reason": reason,
            }
            return report, {"game_id": self.game_id, "day": wire_day, "actions": actions}, serializing

    def tick(self):
        started = time.monotonic()
        self.payload_path = None
        state = self._get(STATE)
        # The advertised remaining time is sampled somewhere during this GET.
        state_at = started
        write_json(self.directory / "state.json", state)
        status = state.get("status")
        if status == "finished":
            if self.roles_only:
                return self._wait("The match has finished.")
            if self.checkpoint.get("pending"):
                try:
                    self._reconcile(state, team_snapshot(state, self.settings.team_id))
                except APIContractError:
                    self.log(f"The match finished with a pending POST. Review {self.checkpoint_path}.")
            result = self._get(RESULT)
            write_json(self.directory / "result.json", result)
            self.log(f"Match finished. Results: {self.directory}")
            self._print_collection_totals(state, result)
            return "finished"
        if status not in ("selecting_agents", "in_progress"):
            raise APIContractError(f"Unknown match status: {status!r}")
        team = team_snapshot(state, self.settings.team_id)
        config = self._config()
        selected = self._types_selected(team)
        # A reset re-opens selection and removes the old team's choice/history.
        if (
            status == "selecting_agents"
            and selected is False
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
            if not self._selection_has_opened(state):
                return self._wait("Waiting for the agent selection window to open...")
            if selected or (selected is None and self.checkpoint.get("roles_sent")):
                return self._wait("Agent types selected. Waiting for day 1...")
            seconds = self.settings.seconds
            deadline = None
            if self.settings.mode == "active":
                timing = self._timing(state, "selection_deadline_in", state_at)
                remaining = timing["remaining"]
                if remaining is None:
                    raise APIContractError(
                        "Active game is missing its agent selection deadline"
                    )
                seconds = timing["seconds"]
                deadline = timing["deadline"]
                if not timing["open"]:
                    return self._wait(
                        "Agent selection window is closing; waiting for server state..."
                    )
            selection_started = time.monotonic()
            types, reason = choose_roles(config, self.settings, seconds=seconds,
                role_input=self.role_input, timeout=None if deadline is None else
                self._window_timeout(deadline, seconds + 0.25))
            selection_done = time.monotonic()
            role_timing = {
                "state_preparation_seconds": selection_started - started,
                "solver_wall_seconds": selection_done - selection_started,
                "solver_budget_seconds": seconds,
                "deadline_margin_seconds": self.settings.deadline_margin,
            }
            role_timing_path = self.directory / "roles.timing.json"
            write_json(role_timing_path, role_timing)
            body = {"game_id": self.game_id, "types": types}
            validate_post_body(self.spec, ROLES, body)
            payload_path = self.directory / "roles.payload.json"
            write_json(payload_path, body)
            self.log(f"Agent types: {types} ({reason})")
            if self.submit:
                fresh_at = time.monotonic()
                if deadline is not None and fresh_at >= deadline:
                    return self._wait("Selection closed during planning.")
                fresh = self._get(STATE, deadline=deadline)
                if (
                    fresh.get("status") != "selecting_agents"
                    or not self._selection_has_opened(fresh)
                ):
                    return self._wait("Selection state changed; refreshing...")
                if self._types_selected(team_snapshot(fresh, self.settings.team_id)):
                    return self._wait("Selection state changed; refreshing...")
                if self.settings.mode == "active":
                    timing = self._timing(fresh, "selection_deadline_in", fresh_at)
                    if not timing["open"]:
                        return self._wait("No time remains to submit agent types.")
                    deadline = min(deadline, timing["deadline"])
                posting = time.monotonic()
                if not self._post(ROLES, body, "roles", deadline=deadline):
                    return self._wait("No time remains to submit agent types.")
                acknowledged = time.monotonic()
                role_timing.update(
                    pre_submission_check_seconds=posting - selection_done,
                    submission_round_trip_seconds=acknowledged - posting,
                    total_to_acknowledgement_seconds=acknowledged - started,
                )
                write_json(role_timing_path, role_timing)
                self.log("Agent types accepted by the server.")
            else:
                self.log(f"DRY RUN: {self.directory / 'roles.payload.json'}")
            self.payload_path = payload_path
            return "roles"

        if type(state.get("day")) is not int or state["day"] < 0:
            raise APIContractError("In-progress GET /state must contain a zero-based integer day")
        try:
            day_data = self._get(DAY)
        except APIHTTPError as exc:
            if exc.status_code != 409:
                raise
            fresh = self._get(STATE)
            if fresh.get("status") == status and fresh.get("day") == state.get("day"):
                if self.settings.mode == "active":
                    return self._wait("The active server has no playable day yet; polling...")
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
            previous_day=self._previous_observation(wire_day)
            if self.settings.solver_policy in ("predictive", "hybrid", "auto") else None,
        )
        if "steps_today" in state and (
            type(state["steps_today"]) is not int or state["steps_today"] != game["steps"]
        ):
            raise APIContractError("State step budget does not match the config schedule")
        if (
            self.settings.lookahead > 1
            or self.settings.alns_iterations
            or self.settings.traffic_profile != "stage2"
            or self.settings.solver_policy != "recovery"
        ):
            game["road_history"] = self._road_history(wire_day, game["agents"])
        seconds = self.settings.seconds
        deadline = None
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
            deadline = timing["deadline"]
            if not timing["open"]:
                return self._wait(
                    "Day deadline is too close; waiting for the next day..."
                )
        planning = time.monotonic()
        result = self._plan_payload(game, wire_day, seconds, deadline)
        if result is None:
            return self._wait("Day closed during planning; waiting for the next day...")
        report, body, serializing = result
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
            "remaining_before_planning_seconds": None if deadline is None else deadline - planning,
        }
        write_json(self.directory / f"day-{wire_day:03d}.input.json", day_data)
        payload_path = self.directory / f"day-{wire_day:03d}.payload.json"
        write_json(payload_path, body)
        report_path = self.directory / f"day-{wire_day:03d}.report.json"
        write_json(report_path, report)
        policy = report["solver_policy"]
        self.log(f"Day {game['day']} used {policy['effective']} (requested {policy['requested']}). "
                 f"Score {report['score']}. Payload at {payload_path}.")
        if not self.submit:
            self.log("DRY RUN: no game requests were POSTed.")
            self.payload_path = payload_path
            return "planned"
        rechecking = time.monotonic()
        if deadline is not None and rechecking >= deadline:
            return self._wait("Day closed during planning; discarding the stale payload...")
        fresh = self._get(STATE, deadline=deadline)
        if (fresh.get("status") != "in_progress" or type(fresh.get("day")) is not int
            or fresh["day"] != wire_day or fresh.get("steps_today", game["steps"]) != game["steps"]):
            return self._wait(
                "Day closed during planning; discarding the stale payload..."
            )
        fresh_team = team_snapshot(fresh, self.settings.team_id)
        if self._server_submitted(fresh_team, wire_day, current_day=wire_day, deadline=deadline):
            return self._wait("The server already has a submission for this day.")
        if self.settings.mode == "active":
            timing = self._timing(fresh, "day_deadline_in", rechecking, day_data)
            remaining = timing["remaining"]
            if remaining is None:
                return self._wait(
                    "Cannot confirm the current day deadline; not submitting."
                )
            if not timing["open"]:
                return self._wait("No time remains to submit this plan.")
            deadline = min(deadline, timing["deadline"])
        posting = time.monotonic()
        if not self._post(endpoint, body, "actions", deadline=deadline):
            return self._wait("No time remains to submit this plan.")
        acknowledged = time.monotonic()
        dispatch_overhead = acknowledged - serializing
        self._dispatch_overheads = [*self._dispatch_overheads[-3:], dispatch_overhead]
        report["timing"].update(
            pre_submission_check_seconds=posting - rechecking,
            submission_round_trip_seconds=acknowledged - posting,
            total_to_acknowledgement_seconds=acknowledged - started,
            overhead_after_solver_seconds=dispatch_overhead,
            remaining_before_post_seconds=None if deadline is None else deadline - posting,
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
        import fcntl

        # Keep one writer for this match and reload the checkpoint under the lock.
        with (self.directory / "runner.lock").open("a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise APIContractError("Another runner is using this match checkpoint") from exc
            if self.checkpoint_path.exists():
                self.checkpoint = load_checkpoint(self.checkpoint_path)
            return self._run_loop()

    def _run_loop(self):
        failures = 0
        while True:
            try:
                phase = self.tick()
                failures = 0
            except (APIHTTPError, APITransportError) as exc:
                retryable = exc.method == "GET" and (
                    isinstance(exc, APITransportError)
                    or exc.status_code in (408, 429, 500, 502, 503, 504)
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

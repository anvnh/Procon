"""Daily API workflow with confirmed history, deadlines and resumable submissions."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import time

from .api import (Client, APIContractError, APIHTTPError, APITransportError,
                  CONFIG, DAY, ROLES, STATE, RESULT, REPLAY, ACTIVE_ACTIONS,
                  PRACTICE_ACTIONS, ACTIONS_HISTORY, validate_post_body)
from .config import Settings, effective_game_id
from .cpp_solver import (binary_path, collection_bounds, fallback_roles,
                         plan_day, select_roles)
from .wire import (normalize_official, confirmed_types, team_snapshot,
                   official_plan)


def write_json(path: str | Path, value) -> None:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    temporary.replace(path)


def check_acknowledgement(response: dict) -> None:
    if not isinstance(response, dict):
        raise APIContractError('Submission response must be a JSON object')
    rejected = any(response.get(key) is False for key in ('valid', 'ok', 'accepted', 'success'))
    rejected |= str(response.get('status', '')).lower() in ('invalid', 'rejected', 'error')
    rejected |= bool(response.get('error') or response.get('errors'))
    if rejected:
        raise APIContractError('Server rejected the submission; see the saved response JSON')


def load_checkpoint(path: Path) -> dict:
    """Load resumable state without allowing corrupt data to drive a POST."""
    if not path.exists():
        return {'submitted_days': [], 'pending': None}
    try:
        checkpoint = json.loads(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise APIContractError(
            f'Invalid runtime checkpoint {path}; inspect or move it before restarting'
        ) from exc
    if not isinstance(checkpoint, dict):
        raise APIContractError(f'Invalid runtime checkpoint {path}: expected a JSON object')
    days = checkpoint.get('submitted_days')
    if (not isinstance(days, list) or
            any(type(day) is not int or day < 0 for day in days)):
        raise APIContractError(
            f'Invalid runtime checkpoint {path}: submitted_days must contain nonnegative integers'
        )
    # Old versions could append the same acknowledged day more than once.
    checkpoint['submitted_days'] = list(dict.fromkeys(days))
    pending = checkpoint.get('pending')
    if pending is not None:
        if (not isinstance(pending, dict) or pending.get('kind') not in ('roles', 'actions') or
                not isinstance(pending.get('body'), dict)):
            raise APIContractError(
                f'Invalid runtime checkpoint {path}: malformed pending POST record'
            )
        if pending['kind'] == 'actions':
            day = pending['body'].get('day')
            if type(day) is not int or day < 0:
                raise APIContractError(
                    f'Invalid runtime checkpoint {path}: pending action has no valid day'
                )
    return checkpoint


def choose_roles(config: dict, settings: Settings, *, seconds: float | None = None):
    starts = config.get('agents')
    if not isinstance(starts, list) or not 3 <= len(starts) <= 8:
        raise APIContractError('Config must contain 3..8 initial agent positions')
    if settings.agent_types is not None:
        if len(settings.agent_types) != len(starts):
            raise APIContractError('HEXUDON_AGENT_TYPES count must equal the number of agents')
        return list(settings.agent_types), 'configured in .env/CLI'
    board = config.get('map')
    if config.get('board_withheld') or not isinstance(board, dict) or not board.get('cells'):
        return fallback_roles(len(starts), binary=settings.cpp_binary), \
            'board withheld: C++ fallback uses one refuel car (last agent)'
    game = normalize_official(config)
    types, _ = select_roles(game, trials=min(3, settings.trials), seed=settings.seed,
                            seconds=seconds if seconds is not None else settings.seconds,
                            binary=settings.cpp_binary)
    return types, 'selected by the C++ role planner'


class MatchRunner:
    def __init__(self, settings: Settings, client: Client, *, submit: bool = False,
                 once: bool = False, confirm_active: bool = False,
                 openapi_file: str | None = None, log=print):
        if submit and settings.mode == 'active' and not confirm_active:
            raise APIContractError('Active submissions require --confirm-active')
        if (not math.isfinite(settings.seconds) or settings.seconds <= 0 or settings.trials < 1 or
                not math.isfinite(settings.poll_seconds) or settings.poll_seconds <= 0):
            raise APIContractError('seconds, trials and poll interval must be positive')
        self.settings, self.client = settings, client
        # Resolve the native executable before any game request/submission.
        binary_path(settings.cpp_binary)
        self.submit, self.once, self.log = submit, once, log
        self.game_id = effective_game_id(settings.game_id, settings.team_id, settings.mode)
        identity = f'{settings.base_url}|{self.game_id}|{settings.team_id}|{settings.mode}'
        self.directory = Path(settings.runtime_dir) / hashlib.sha256(identity.encode()).hexdigest()[:16]
        self.directory.mkdir(parents=True, exist_ok=True)
        self.checkpoint_path = self.directory / 'checkpoint.json'
        self.checkpoint = load_checkpoint(self.checkpoint_path)
        self.config: dict | None = None
        self.spec = (json.loads(Path(openapi_file).read_text(encoding='utf-8'))
                     if openapi_file else client.openapi())
        self._message = None

    def _save(self):
        write_json(self.checkpoint_path, self.checkpoint)

    def _mark_submitted(self, wire_day):
        if wire_day not in self.checkpoint['submitted_days']:
            self.checkpoint['submitted_days'].append(wire_day)

    def _get(self, endpoint):
        return self.client.request('GET', endpoint, params={'game_id': self.game_id})

    @staticmethod
    def _countdown(state, field, observed_at):
        value = state.get(field)
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise APIContractError(f'GET /state field {field} must be a finite number or null')
        return float(value) - (time.monotonic() - observed_at)

    def _active_day_remaining(self, state, day_data, observed_at):
        """Prefer the fresh state countdown; use the absolute day timestamp as fallback."""
        remaining = self._countdown(state, 'day_deadline_in', observed_at)
        if remaining is not None:
            return remaining
        ends_at = day_data.get('endsAt')
        if ends_at is None:
            return None
        if (isinstance(ends_at, bool) or not isinstance(ends_at, (int, float)) or
                not math.isfinite(ends_at)):
            raise APIContractError('GET /day field endsAt must be a finite Unix timestamp or null')
        return float(ends_at) - self.client.server_now()

    def _wait(self, message):
        if message != self._message:
            self.log(message)
            self._message = message
        return 'waiting'

    def _config(self) -> dict:
        config = self.config
        board = config.get('map') if isinstance(config, dict) else None
        if config is None or not isinstance(board, dict) or not board.get('cells'):
            config = self._get(CONFIG)
            self.config = config
            if isinstance(config.get('is_practice'), bool) and (
                    config['is_practice'] != (self.settings.mode == 'practice')):
                raise APIContractError('HEXUDON_MODE does not match the server match type')
            if self.settings.mode == 'practice' and config.get('no_reset'):
                raise APIContractError('This is competitive practice; the runner supports Active and ordinary Practice')
            write_json(self.directory / 'config.json', config)
            previous = self.checkpoint.get('startsAt')
            current = config.get('startsAt')
            # An omitted startsAt is not evidence that a new match has begun.
            if previous is not None and current is not None and previous != current:
                self.checkpoint = {'submitted_days': [], 'pending': None}
            if current is not None:
                self.checkpoint['startsAt'] = current
            self._save()
        return config

    def _reconcile(self, state, team):
        pending = self.checkpoint.get('pending')
        if not pending:
            return
        if pending['kind'] == 'roles' and team.get('types_selected'):
            self.checkpoint['roles_sent'] = True
        elif pending['kind'] == 'actions' and self._server_submitted(
                team, pending['body']['day']):
            # A day transition alone does not prove that the uncertain POST was
            # accepted: the server may simply have closed the day without it.
            self._mark_submitted(pending['body']['day'])
        else:
            raise APIContractError('A previous POST has an uncertain result. Check server state and '
                                   f'{self.checkpoint_path} before clearing its pending entry; no POST was retried.')
        self.checkpoint['pending'] = None
        self._save()

    def _server_submitted(self, team, wire_day):
        count = team.get('submit_count')
        if count is not None and (type(count) is not int or count < 0):
            raise APIContractError('Team submit_count must be a nonnegative integer')
        # Query history even when the state counter is zero: state and history
        # can be observed on opposite sides of a server update.
        try:
            history = self._get(ACTIONS_HISTORY)
        except APIHTTPError as exc:
            if exc.status_code not in (403, 404, 409):
                raise
            if count is None:
                raise APIContractError(
                    'Cannot determine whether this day was submitted: action history and '
                    'submit_count are both unavailable'
                ) from exc
            # submit_count is the only current-day evidence available here.
            # days_submitted is a cumulative submission total and must not be
            # compared with a zero-based day index.
            return count > 0
        rows = history.get('actions')
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise APIContractError('Submission history is missing its actions list')
        return any(str(row.get('team_id')) == str(self.settings.team_id) and
                   row.get('day') == wire_day and row.get('valid') is not False for row in rows)

    def _refresh_practice_checkpoint(self, team, wire_day):
        """A reset can finish selection before this process observes it.

        startsAt is not a practice-session ID. Require explicit server evidence
        of an empty submission history, and never discard an uncertain POST.
        """
        if (self.settings.mode != 'practice' or self.checkpoint.get('pending') or
                wire_day not in self.checkpoint['submitted_days']):
            return
        if not all(type(team.get(key)) is int and team[key] == 0
                   for key in ('submit_count', 'days_submitted', 'total_servings')):
            return
        if team.get('distinct_types') != []:
            return
        self.checkpoint['submitted_days'] = [
            day for day in self.checkpoint['submitted_days'] if day < wire_day]
        self._save()
        self.log('Practice was reset/rewound: server has no submissions; cleared stale local day markers.')

    def _post(self, endpoint, body, kind):
        validate_post_body(self.spec, endpoint, body)
        self.checkpoint['pending'] = {'kind': kind, 'body': body}
        self._save()
        try:
            response = self.client.request('POST', endpoint, body=body)
        except APIHTTPError as exc:
            # 5xx/408 can happen after the server has already committed the POST.
            if 400 <= exc.status_code < 500 and exc.status_code != 408:
                self.checkpoint['pending'] = None
                self._save()
            raise
        write_json(self.directory / ('roles.response.json' if kind == 'roles'
                                     else f'day-{body["day"]:03d}.response.json'), response)
        try:
            check_acknowledgement(response)
        except APIContractError:
            self.checkpoint['pending'] = None
            self._save()
            raise
        self.checkpoint['pending'] = None
        if kind == 'roles':
            self.checkpoint['roles_sent'] = True
        else:
            self._mark_submitted(body['day'])
        self._save()
        return response

    def _max_collected_types_in_day(self, expected_days):
        """Use resolved server days, never predictions or cumulative type totals."""
        try:
            replay = self._get(REPLAY)
        except APIHTTPError as exc:
            if exc.status_code in (403, 404, 409):
                return None
            raise
        days = replay.get('days')
        if not isinstance(days, list):
            return None
        counts = {}
        for day in days:
            if not isinstance(day, dict) or type(day.get('day')) is not int:
                return None
            index = day['day']
            if index in counts or not 0 <= index < expected_days:
                return None
            teams = day.get('teams')
            if not isinstance(teams, list):
                return None
            own = next((team for team in teams if isinstance(team, dict) and
                        str(team.get('team_id')) == str(self.settings.team_id)), None)
            count = own.get('types') if own else None
            if isinstance(count, list):
                count = len(set(map(str, count)))
            if type(count) is not int or count < 0:
                return None
            counts[index] = count
        if set(counts) != set(range(expected_days)):
            return None
        write_json(self.directory / 'daily-results.json',
                   [{'day': day, 'types': counts[day]} for day in sorted(counts)])
        return max(counts.values(), default=0)

    def _print_collection_totals(self, state, result):
        config = self._config()
        team = team_snapshot(state, self.settings.team_id)
        detail = result.get('detail', {}).get(str(self.settings.team_id), {})
        types = detail.get('distinct_types', team.get('distinct_types'))
        if isinstance(types, list):
            types = len(set(map(str, types)))
        servings = detail.get('total_servings', team.get('total_servings'))
        if any(type(value) is not int or value < 0 for value in (types, servings)):
            raise APIContractError('Final team scores must contain nonnegative distinct_types and total_servings')

        # Spots/brands are fixed and stock resets daily. A patrol can collect
        # only once per spot/day; refuel cars cannot collect at all.
        raw_spots = config.get('spots')
        day_steps = config.get('daySteps')
        initial_agents = config.get('agents')
        if not isinstance(raw_spots, list) or not isinstance(day_steps, list):
            raise APIContractError('Config must contain spots and daySteps arrays')
        if not isinstance(initial_agents, list):
            raise APIContractError('Config must contain an agents array')
        days = len(day_steps)
        max_daily_types = self._max_collected_types_in_day(days)

        agents = team.get('agents')
        patrols = 0
        roles_known = False
        if isinstance(agents, list) and len(agents) == len(initial_agents):
            roles_known = True
            for agent in agents:
                role = agent.get('type', agent.get('kind')) if isinstance(agent, dict) else None
                if role == 'patrol' or type(role) is int and role == 0:
                    patrols += 1
                elif role != 'refuel' and not (type(role) is int and role == 1):
                    roles_known = False
                    break
        bounds = collection_bounds(raw_spots, patrols if roles_known else None, days,
                                   binary=self.settings.cpp_binary)
        self.log(f'Loại (đã thu thập/tổng): {types}/{bounds["max_types"]}')
        daily_text = str(max_daily_types) if max_daily_types is not None else 'chưa có đủ dữ liệu server'
        self.log(f'Tổng số loại tối đa đã thu thập 1 ngày: {daily_text}')
        self.log(f'Tổng thu thập: {servings} suất')
        if bounds['upper_bound'] is not None:
            self.log(f'Tổng số quán: {bounds["spot_count"]} -> tổng tối đa: {bounds["upper_bound"]}')
        else:
            self.log(f'Tổng số quán: {bounds["spot_count"]} -> tổng tối đa: chưa xác định (thiếu vai trò xe)')

    def tick(self):
        state = self._get(STATE)
        state_at = time.monotonic()
        write_json(self.directory / 'state.json', state)
        status = state.get('status')
        if status == 'finished':
            result = self._get(RESULT)
            write_json(self.directory / 'result.json', result)
            self.log(f'Match finished. Results: {self.directory}')
            self._print_collection_totals(state, result)
            return 'finished'
        if status not in ('selecting_agents', 'in_progress'):
            raise APIContractError(f'Unknown match status: {status!r}')
        team = team_snapshot(state, self.settings.team_id)
        config = self._config()
        # A reset re-opens selection and removes the old team's choice/history.
        if (status == 'selecting_agents' and team.get('types_selected') is False and
                (self.checkpoint['submitted_days'] or self.checkpoint.get('roles_sent'))):
            self.checkpoint = {'startsAt': config.get('startsAt'), 'submitted_days': [], 'pending': None}
            self._save()
        self._reconcile(state, team)
        if status == 'selecting_agents':
            if (state.get('selection_opens_in') or 0) > 0:
                return self._wait('Waiting for the agent selection window to open...')
            if team.get('types_selected') or ('types_selected' not in team and self.checkpoint.get('roles_sent')):
                return self._wait('Agent types selected. Waiting for day 1...')
            seconds = self.settings.seconds
            if self.settings.mode == 'active':
                remaining = self._countdown(state, 'selection_deadline_in', state_at)
                if remaining is None:
                    raise APIContractError('Active game is missing its agent selection deadline')
                seconds = min(seconds, remaining - self.settings.deadline_margin)
                if seconds <= 0:
                    return self._wait('Agent selection window is closing; waiting for server state...')
            types, reason = choose_roles(config, self.settings, seconds=seconds)
            body = {'game_id': self.game_id, 'types': types}
            validate_post_body(self.spec, ROLES, body)
            write_json(self.directory / 'roles.payload.json', body)
            self.log(f'Agent types: {types} ({reason})')
            if self.submit:
                fresh = self._get(STATE)
                fresh_at = time.monotonic()
                fresh_team = team_snapshot(fresh, self.settings.team_id)
                if fresh.get('status') != 'selecting_agents' or fresh_team.get('types_selected'):
                    return self._wait('Selection state changed; refreshing...')
                if self.settings.mode == 'active':
                    remaining = self._countdown(fresh, 'selection_deadline_in', fresh_at)
                    if remaining is None or remaining <= self.settings.deadline_margin:
                        return self._wait('No time remains to submit agent types.')
                self._post(ROLES, body, 'roles')
                self.log('Agent types accepted by the server.')
            else:
                self.log(f'DRY RUN: {self.directory / "roles.payload.json"}')
            return 'roles'

        day_data = self._get(DAY)
        wire_day = day_data.get('day')
        if type(wire_day) is not int or wire_day < 0:
            raise APIContractError('GET /day must contain a zero-based integer day')
        if state.get('day') != wire_day:
            return self._wait('Day changed while fetching data; refreshing...')
        self._refresh_practice_checkpoint(team, wire_day)
        if wire_day in self.checkpoint['submitted_days'] or self._server_submitted(team, wire_day):
            return self._wait(f'Day {wire_day + 1} already submitted. Waiting for the next day...')
        game = normalize_official(config, day_data, seen_global=confirmed_types(state, self.settings.team_id))
        seconds = self.settings.seconds
        if self.settings.mode == 'active':
            remaining = self._active_day_remaining(state, day_data, state_at)
            if remaining is None:
                raise APIContractError('Active game is missing its day deadline')
            seconds = min(seconds, remaining - self.settings.deadline_margin)
            if seconds <= 0:
                return self._wait('Day deadline is too close; waiting for the next day...')
        plan = plan_day(game, binary=self.settings.cpp_binary, trials=self.settings.trials,
                        seed=self.settings.seed + wire_day, seconds=seconds)
        report = plan['report']
        body = official_plan(game, plan, self.game_id)
        endpoint = PRACTICE_ACTIONS if self.settings.mode == 'practice' else ACTIVE_ACTIONS
        validate_post_body(self.spec, endpoint, body)
        write_json(self.directory / f'day-{wire_day:03d}.input.json', day_data)
        write_json(self.directory / f'day-{wire_day:03d}.payload.json', body)
        write_json(self.directory / f'day-{wire_day:03d}.report.json', report)
        self.log(f'Day {game["day"]}: {report["score"]}; payload: {self.directory / f"day-{wire_day:03d}.payload.json"}')
        if not self.submit:
            self.log('DRY RUN: no game requests were POSTed.')
            return 'planned'
        fresh = self._get(STATE)
        fresh_at = time.monotonic()
        fresh_team = team_snapshot(fresh, self.settings.team_id)
        if fresh.get('status') != 'in_progress' or fresh.get('day') != wire_day:
            return self._wait('Day closed during planning; discarding the stale payload...')
        if self._server_submitted(fresh_team, wire_day):
            return self._wait('The server already has a submission for this day.')
        if self.settings.mode == 'active':
            remaining = self._active_day_remaining(fresh, day_data, fresh_at)
            if remaining is None:
                return self._wait('Cannot confirm the current day deadline; not submitting.')
            if remaining <= self.settings.deadline_margin:
                return self._wait('No time remains to submit this plan.')
        self._post(endpoint, body, 'actions')
        # History always comes from subsequent GET /state, never from this prediction.
        predicted_servings = report.get('score', {}).get('servings', '?')
        self.log(f'Day {game["day"]}: submission acknowledged; predicted servings {predicted_servings}.')
        return 'submitted'

    def run(self):
        failures = 0
        while True:
            try:
                phase = self.tick()
                failures = 0
            except (APIHTTPError, APITransportError) as exc:
                retryable = exc.method == 'GET' and (isinstance(exc, APITransportError) or
                            exc.status_code in (429, 500, 502, 503, 504))
                if not retryable or self.once or failures >= 4:
                    raise
                failures += 1
                delay = min(30, max(self.settings.poll_seconds * 2 ** failures,
                                    getattr(exc, 'retry_after', None) or 0))
                self.log(f'Temporary GET failure; retrying in {delay:g}s ({failures}/4).')
                time.sleep(delay)
                continue
            if phase == 'finished' or self.once or not self.submit and phase in ('roles', 'planned'):
                return phase
            time.sleep(self.settings.poll_seconds)

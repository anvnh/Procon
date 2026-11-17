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
from .planner import plan_day, select_roles
from .simulator import simulate
from .wire import (normalize_official, confirmed_types, team_snapshot,
                   official_plan, official_roles)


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


def choose_roles(config: dict, settings: Settings, *, seconds: float | None = None):
    starts = config.get('agents')
    if not isinstance(starts, list) or not 3 <= len(starts) <= 8:
        raise APIContractError('Config must contain 3..8 initial agent positions')
    if settings.agent_types is not None:
        if len(settings.agent_types) != len(starts):
            raise APIContractError('HEXUDON_AGENT_TYPES count must equal the number of agents')
        return list(settings.agent_types), 'configured in .env/CLI'
    if config.get('board_withheld') or not config.get('map', {}).get('cells'):
        return [0] * (len(starts) - 1) + [1], 'board withheld: use one refuel car (last agent)'
    game = normalize_official(config)
    game, _ = select_roles(game, trials=min(3, settings.trials), seed=settings.seed,
                           seconds=seconds if seconds is not None else settings.seconds)
    return official_roles(game, '')['types'], 'selected by the offline planner'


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
        self.submit, self.once, self.log = submit, once, log
        self.game_id = effective_game_id(settings.game_id, settings.team_id, settings.mode)
        identity = f'{settings.base_url}|{self.game_id}|{settings.team_id}|{settings.mode}'
        self.directory = Path(settings.runtime_dir) / hashlib.sha256(identity.encode()).hexdigest()[:16]
        self.directory.mkdir(parents=True, exist_ok=True)
        self.checkpoint_path = self.directory / 'checkpoint.json'
        self.checkpoint = (json.loads(self.checkpoint_path.read_text(encoding='utf-8'))
                           if self.checkpoint_path.exists() else {'submitted_days': [], 'pending': None})
        if not isinstance(self.checkpoint, dict) or not isinstance(self.checkpoint.get('submitted_days'), list):
            raise APIContractError('Invalid runtime checkpoint; inspect it before running again')
        self.config = None
        self.spec = (json.loads(Path(openapi_file).read_text(encoding='utf-8'))
                     if openapi_file else client.openapi())
        self._message = None

    def _save(self):
        write_json(self.checkpoint_path, self.checkpoint)

    def _get(self, endpoint):
        return self.client.request('GET', endpoint, params={'game_id': self.game_id})

    def _wait(self, message):
        if message != self._message:
            self.log(message)
            self._message = message
        return 'waiting'

    def _config(self):
        if self.config is None or not self.config.get('map', {}).get('cells'):
            self.config = self._get(CONFIG)
            if isinstance(self.config.get('is_practice'), bool) and (
                    self.config['is_practice'] != (self.settings.mode == 'practice')):
                raise APIContractError('HEXUDON_MODE does not match the server match type')
            if self.settings.mode == 'practice' and self.config.get('no_reset'):
                raise APIContractError('This is competitive practice; the runner supports Active and ordinary Practice')
            write_json(self.directory / 'config.json', self.config)
            previous = self.checkpoint.get('startsAt')
            current = self.config.get('startsAt')
            if previous is not None and previous != current:
                self.checkpoint = {'submitted_days': [], 'pending': None}
            self.checkpoint['startsAt'] = current
        return self.config

    def _reconcile(self, state, team):
        pending = self.checkpoint.get('pending')
        if not pending:
            return
        if pending['kind'] == 'roles' and team.get('types_selected'):
            self.checkpoint['roles_sent'] = True
        elif pending['kind'] == 'actions' and (
                state.get('day', -1) > pending['body']['day'] or
                state.get('day') == pending['body']['day'] and
                self._server_submitted(team, pending['body']['day'])):
            self.checkpoint['submitted_days'].append(pending['body']['day'])
        else:
            raise APIContractError('A previous POST has an uncertain result. Check server state and '
                                   f'{self.checkpoint_path} before clearing its pending entry; no POST was retried.')
        self.checkpoint['pending'] = None
        self._save()

    def _server_submitted(self, team, wire_day):
        if not team.get('submit_count', 0):
            return False
        # Do not confuse a match-wide submission counter with today's answer.
        try:
            history = self._get(ACTIONS_HISTORY)
        except APIHTTPError as exc:
            if exc.status_code not in (403, 404, 409):
                raise
            count = team.get('days_submitted')
            return type(count) is int and count > wire_day
        rows = history.get('actions')
        if not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
            raise APIContractError('Submission history is missing its actions list')
        return any(str(row.get('team_id')) == str(self.settings.team_id) and
                   row.get('day') == wire_day and row.get('valid') is not False for row in rows)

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
            self.checkpoint['submitted_days'].append(body['day'])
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
        spots = config['spots']
        days = len(config['daySteps'])
        max_types = len({spot['brand'] for spot in spots})
        max_daily_types = self._max_collected_types_in_day(days)

        agents = team.get('agents')
        patrols = 0
        roles_known = isinstance(agents, list) and len(agents) == len(config['agents'])
        for agent in agents if roles_known else []:
            role = agent.get('type', agent.get('kind')) if isinstance(agent, dict) else None
            if role == 'patrol' or type(role) is int and role == 0:
                patrols += 1
            elif role != 'refuel' and not (type(role) is int and role == 1):
                roles_known = False
                break
        self.log(f'Loại (đã thu thập/tổng): {types}/{max_types}')
        daily_text = str(max_daily_types) if max_daily_types is not None else 'chưa có đủ dữ liệu server'
        self.log(f'Tổng số loại tối đa đã thu thập 1 ngày: {daily_text}')
        self.log(f'Tổng thu thập: {servings} suất')
        if roles_known:
            upper_bound = sum(min(spot['stocks'], patrols) for spot in spots) * days
            self.log(f'Tổng số quán: {len(spots)} -> tổng tối đa: {upper_bound}')
        else:
            self.log(f'Tổng số quán: {len(spots)} -> tổng tối đa: chưa xác định (thiếu vai trò xe)')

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
            remaining = state.get('selection_deadline_in')
            if self.settings.mode == 'active' and remaining is not None:
                seconds = min(seconds, remaining - (time.monotonic() - state_at) - self.settings.deadline_margin)
                if seconds <= 0:
                    return self._wait('Agent selection window is closing; waiting for server state...')
            types, reason = choose_roles(config, self.settings, seconds=seconds)
            body = {'game_id': self.game_id, 'types': types}
            validate_post_body(self.spec, ROLES, body)
            write_json(self.directory / 'roles.payload.json', body)
            self.log(f'Agent types: {types} ({reason})')
            if self.submit:
                fresh = self._get(STATE)
                fresh_team = team_snapshot(fresh, self.settings.team_id)
                if fresh.get('status') != 'selecting_agents' or fresh_team.get('types_selected'):
                    return self._wait('Selection state changed; refreshing...')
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
        if wire_day in self.checkpoint['submitted_days'] or self._server_submitted(team, wire_day):
            return self._wait(f'Day {wire_day + 1} already submitted. Waiting for the next day...')
        game = normalize_official(config, day_data, seen_global=confirmed_types(state, self.settings.team_id))
        seconds = self.settings.seconds
        if self.settings.mode == 'active':
            limits = []
            if state.get('day_deadline_in') is not None:
                limits.append(state['day_deadline_in'] - (time.monotonic() - state_at))
            if day_data.get('endsAt') is not None:
                limits.append(day_data['endsAt'] - self.client.server_now())
            if not limits:
                raise APIContractError('Active game is missing its day deadline')
            seconds = min(seconds, min(limits) - self.settings.deadline_margin)
            if seconds <= 0:
                return self._wait('Day deadline is too close; waiting for the next day...')
        commands, report = plan_day(game, trials=self.settings.trials,
                                    seed=self.settings.seed + wire_day, seconds=seconds)
        simulation = simulate(game, commands)
        body = official_plan(game, commands, self.game_id)
        endpoint = PRACTICE_ACTIONS if self.settings.mode == 'practice' else ACTIVE_ACTIONS
        validate_post_body(self.spec, endpoint, body)
        write_json(self.directory / f'day-{wire_day:03d}.input.json', day_data)
        write_json(self.directory / f'day-{wire_day:03d}.payload.json', body)
        write_json(self.directory / f'day-{wire_day:03d}.report.json', report)
        self.log(f'Day {game.day}: {report["score"]}; payload: {self.directory / f"day-{wire_day:03d}.payload.json"}')
        if not self.submit:
            self.log('DRY RUN: no game requests were POSTed.')
            return 'planned'
        fresh = self._get(STATE)
        fresh_team = team_snapshot(fresh, self.settings.team_id)
        if fresh.get('status') != 'in_progress' or fresh.get('day') != wire_day:
            return self._wait('Day closed during planning; discarding the stale payload...')
        if self._server_submitted(fresh_team, wire_day):
            return self._wait('The server already has a submission for this day.')
        if self.settings.mode == 'active':
            remaining = fresh.get('day_deadline_in')
            if remaining is not None and remaining <= self.settings.deadline_margin:
                return self._wait('No time remains to submit this plan.')
            if day_data.get('endsAt') is not None and day_data['endsAt'] - self.client.server_now() <= self.settings.deadline_margin:
                return self._wait('The plan deadline has passed.')
        self._post(endpoint, body, 'actions')
        # History always comes from subsequent GET /state, never from this prediction.
        self.log(f'Day {game.day}: submission acknowledged; predicted servings {simulation.servings}.')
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

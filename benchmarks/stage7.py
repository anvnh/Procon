"""Qualify Stage 3.10 search profiles with frozen observations and the offline arena."""

import argparse
from collections import Counter
from dataclasses import asdict, dataclass, replace
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory
from time import perf_counter
from unittest.mock import patch

from benchmarks.multiplayer import (
    ROOT, ArenaProcess, Match, Policy, build_arena, file_identity, invoke,
    observations_with_history, policies_for, run_match,
)
from benchmarks.stability import load, require_exact, signature
from benchmarks.stage36 import FIXTURES, OPENAPI
from benchmarks.stage37c import frozen_observations, replay_day
from benchmarks.stage37c_capture import FIXTURE
from benchmarks.stage38 import check_archive, frozen_submissions, setup_frozen
from benchmarks.stage39 import CHECKPOINTS, frozen_build, recorded_budgets
from benchmarks.stage310 import distribution, environment, save
from hexudon.api import ACTIVE_ACTIONS, BASE_URL, ROLES, validate_post_body
from hexudon.config import Settings, load_environment
from hexudon.native_bridge import binary_path, request_native
from hexudon.runner import choose_roles
from hexudon.wire import official_plan


BASE_COMMIT = 'a14a22f5fded952d9cd6963214c5f57432866418'
SEED = 42
MARGIN = 3
PROCESS_ALLOWANCE = 0.25  # Same allowance as the Active runner.
POLICIES = ('recovery', 'ase')
FOCUS_DAYS = (3, 5, 6)
FAMILIES = {
    # Agents, selection window, daily window, arena participants.
    'hard-v12': (5, 45, 45, 8),
    'hard-v3': (7, 120, 60, 10),
    'medium-v3': (5, 90, 60, 4),
    'very-hard-v12': (5, 45, 45, 10),
    'medium-v12': (4, 45, 45, 6),
    'easy-v12': (7, 30, 30, 4),
}


@dataclass(frozen=True)
class Profile:
    seconds: int
    trials: int
    lookahead: int
    alns_iterations: int
    alns_workers: int
    seed: int = SEED
    terminal_heuristic: str = 'coverage'
    traffic_profile: str = 'recovery'

    def planner(self, policy, binary, remaining):
        return Policy(f'{policy} at {self.seconds}s configured', binary, {
            'operation': 'plan', 'solver_policy': policy,
            'seconds': min(self.seconds, remaining - MARGIN), 'seed': self.seed,
            'trials': self.trials, 'lookahead': self.lookahead,
            'terminal_heuristic': self.terminal_heuristic,
            'alns': {'iterations': self.alns_iterations, 'workers': self.alns_workers},
            'traffic': {'profile': self.traffic_profile},
        }, BASE_COMMIT)


PROFILES = {
    'B0': Profile(5, 6, 2, 400, 4),
    'Light': Profile(15, 18, 3, 8_000, 4),
    'Balanced': Profile(60, 45, 4, 15_000, 8),
    'Maximum': Profile(60, 50, 4, 100_000, 8),
}
CONTROL = ('recovery', 'B0')


def provenance(binary):
    return {**environment(binary), 'implementation_commit': BASE_COMMIT,
            'deadline_margin_seconds': MARGIN, 'process_allowance_seconds': PROCESS_ALLOWANCE,
            'load_average_start': os.getloadavg(), 'profiles': {k: asdict(v) for k, v in PROFILES.items()}}


def state_trial(game, planner, remaining, spec, name):
    started = perf_counter()
    submitted, report, timing = invoke(game, planner, spec, ACTIVE_ACTIONS, name, remaining)
    if submitted['status'] != 'submitted' or timing['telemetry_error']:
        raise ValueError(f'{name} day {game["day"]} failed planning: {timing}')
    binary = planner.binary
    matrix = submitted['official_actions']
    body = official_plan(game, submitted, name, binary=binary)
    validate_post_body(spec, ACTIVE_ACTIONS, body)
    checked, independent, _ = replay_day(game, matrix, binary=binary)
    require_exact(game, checked, report)
    require_exact(game, checked, independent)
    elapsed = perf_counter() - started
    if body['actions'] != matrix or body['day'] != game['day'] - 1 or elapsed >= remaining:
        raise ValueError(f'{name} day {game["day"]} failed the offline payload or deadline check')
    check_plan_time(timing)
    return {'day': game['day'], 'score': checked['score'], 'day_types': checked['day_types'],
            'match_types': checked['match_types_after_day'], 'actions_sha256': signature(matrix),
            'remaining_at_start_seconds': remaining, 'total_validation_wall_seconds': elapsed,
            'validated_headroom_seconds': remaining - elapsed, 'timing': timing}


def check_plan_time(timing):
    budget = timing['effective_search_seconds']
    native = timing['native_seconds']
    if native is None or not 0 <= native <= budget + PROCESS_ALLOWANCE:
        raise ValueError(f'Native optimizer exceeded its request and process allowance: {timing}')
    if timing['subprocess_wall_seconds'] > timing['subprocess_timeout_seconds']:
        raise ValueError(f'Native subprocess exceeded its allowed wall time: {timing}')


def fixed(args, binary):
    fixture, spec = load(FIXTURE), load(OPENAPI)
    archive = load(ROOT / 'benchmarks' / 'stage37c-results.json')
    games = frozen_observations(fixture, binary=binary)
    budgets = recorded_budgets(fixture)
    evidence = {**provenance(binary), 'evaluation': 'technical_check_fixed_states',
                'fixture': file_identity(FIXTURE), 'archive': archive['replayed_score'],
                'archive_results': file_identity(ROOT / 'benchmarks' / 'stage37c-results.json'),
                'archive_missing_servings': archive['totals']['uncollected_servings_within_ceiling'],
                'focused_missing_servings': sum(archive['days'][day - 1]['metrics'][
                    'uncollected_servings_within_ceiling'] for day in FOCUS_DAYS),
                'focused_days': FOCUS_DAYS, 'candidates': []}

    def trial(policy, profile, day):
        game = games[day - 1]
        previous = {1: games[day - 2]} if day > 1 else {}
        _, observations = observations_with_history({'observations': [{'team_id': 1, 'game': game}]}, previous)
        recorded = archive['days'][day - 1]['replay']
        allowance = budgets[day - 1]
        planner = PROFILES[profile].planner(policy, binary, allowance + MARGIN)
        remaining = fixture['days'][day - 1]['search']['timing']['remaining_before_planning_seconds']
        row = state_trial(observations[1], planner, remaining, spec, 'stage7-technical')
        row.update(archived_solver_budget_seconds=allowance, observation_sha256=signature(game),
                   archived_matrix=row['actions_sha256'] == archive['days'][day - 1]['submitted_actions_sha256'],
                   archived_servings=recorded['score']['servings'],
                   serving_delta=row['score']['servings'] - recorded['score']['servings'],
                   missing_archived_brands=sorted(set(recorded['day_types']) - set(row['day_types'])))
        print('Technical', day, policy, profile, row['score']['servings'],
              f"{row['timing']['subprocess_wall_seconds']:.3f}s", flush=True)
        return row

    for profile in PROFILES:
        for policy in POLICIES:
            entry = {'policy': policy, 'profile': profile, 'rows': []}
            evidence['candidates'].append(entry)
            for day in FOCUS_DAYS:
                entry['rows'].append(trial(policy, profile, day))
                save(args.output, evidence)
            entry['focused_serving_delta'] = sum(row['serving_delta'] for row in entry['rows'])
            entry['focused_wall_seconds'] = sum(row['timing']['subprocess_wall_seconds'] for row in entry['rows'])

    reference = next(row for row in evidence['candidates']
                     if (row['policy'], row['profile']) == ('recovery', 'Maximum'))
    for entry in evidence['candidates']:
        rows = entry['rows']
        delta = entry['focused_serving_delta']
        full = all(not row['missing_archived_brands'] for row in rows)
        faster = entry['focused_wall_seconds'] <= 0.90 * reference['focused_wall_seconds']
        retained = all(row['serving_delta'] >= 0 for row in rows)
        entry['expansion_reason'] = ('serving_gain' if full and delta > 0 else
                                     'same_score_lower_runtime' if full and retained and faster else None)
        if entry['expansion_reason']:
            for day in (1, 2, 4):
                rows.append(trial(entry['policy'], entry['profile'], day))
                save(args.output, evidence)
            rows.sort(key=lambda row: row['day'])
            entry['six_start_score'] = [len(set().union(*(row['day_types'] for row in rows))),
                                        sum(row['score']['day_types'] for row in rows),
                                        sum(row['score']['servings'] for row in rows)]
            entry['six_start_serving_delta'] = sum(row['serving_delta'] for row in rows)
    evidence['load_average_end'] = os.getloadavg()
    save(args.output, evidence)


def league(family):
    agents, selection, daily, participants = FAMILIES[family]
    fixture = FIXTURES / f'{family}.json'
    config = load(fixture)['config']
    if (len(config['agents']) != agents or config['agent_selection_time_limit'] != selection
            or config['daySeconds'] != [daily] * len(config['daySteps'])):
        raise ValueError(f'{family} fixture disagrees with the published competition windows')
    return fixture, config, participants


def seat_metrics(match, seat):
    standing = next(row for row in match['rankings'] if row['team_id'] == seat)
    days = [day['teams'][seat - 1] for day in match['days']]
    timings = [day['planning'] for day in days]
    wall = distribution([row['subprocess_wall_seconds'] for row in timings])
    window = timings[0]['offline_reference_window_seconds']
    return {**{key: standing[key] for key in ('score', 'rank', 'start_positions', 'role_selection')},
            'seat': seat, 'solver_wall_seconds': wall,
            'native_seconds': distribution([row['native_seconds'] for row in timings]),
            'effective_budget_seconds': timings[0]['effective_search_seconds'],
            'pre_validation_headroom_seconds': {'at_p95': window - wall['p95'], 'minimum': window - wall['max']},
            'global_brands': days[-1]['match_types_after_day'],
            'days': [{'day': index, 'brands': row['day_types'], 'servings': row['score']['servings'],
                      'actions_sha256': row['actions_sha256'], 'wall_seconds': row['planning']['subprocess_wall_seconds'],
                      'native_seconds': row['planning']['native_seconds'],
                      'policy': row['planning'].get('solver_policy', {}).get('effective')}
                     for index, row in enumerate(days, 1)]}


def comparison(candidate, control):
    return {
        'score_delta': [a - b for a, b in zip(candidate['score'], control['score'], strict=True)],
        'missing_global_brands': sorted(set(control['global_brands']) - set(candidate['global_brands'])),
        'daily_count_regressions': [
            {'day': a['day'], 'delta': len(a['brands']) - len(b['brands'])}
            for a, b in zip(candidate['days'], control['days'], strict=True) if len(a['brands']) < len(b['brands'])],
        'missing_daily_brands': [
            {'day': b['day'], 'brands': sorted(set(b['brands']) - set(a['brands']))}
            for a, b in zip(candidate['days'], control['days'], strict=True) if set(b['brands']) - set(a['brands'])],
    }


def preserves_totals(row):
    return min(row['same_seat']['score_delta'][:2]) >= 0 and not row['same_seat']['missing_global_brands']


def better_than_control(row):
    return preserves_totals(row) and tuple(row['same_seat']['score_delta']) > (0, 0, 0)


def match_evidence(match):
    days = [team for day in match['days'] for team in day['teams']]
    statuses = Counter(row['status'] for row in days)
    for row in days:
        check_plan_time(row['planning'])
    failures = Counter(reason for row in days if (reason := row['planning'].get('solver_policy', {}).get('fallback_reason')))
    return {'match': match['match'], 'invocation_order': match['invocation_order'],
            'rankings': [{key: row[key] for key in ('team_id', 'policy', 'score', 'rank', 'start_positions')}
                         for row in match['rankings']],
            'valid': match['valid'], 'independently_replayed_team_days': match['independently_replayed_team_days'],
            'statuses': dict(statuses), 'invalid_actions': statuses['invalid_action'],
            'missed_offline_deadlines': statuses['missed_deadline'] + statuses['timeout'],
            'policy_fallback_reasons': dict(failures), 'arena_wall_seconds': match['runtime']['arena_wall_seconds']}


def frozen_states(match, traffic, solver, arena):
    previous = {}
    with ArenaProcess(arena) as evaluator:
        state = setup_frozen(evaluator, match, solver)
        for day, recorded_traffic in zip(match['days'], traffic['days'], strict=True):
            previous, observations = observations_with_history(state, previous)
            yield observations[1]
            resolved = evaluator.send({'operation': 'resolve', 'day': day['day'], 'submissions': frozen_submissions(day)})
            check_archive(resolved, recorded_traffic)
            state = resolved['next']


def candidate_key(row):
    return (row['candidate']['score'], -row['candidate']['solver_wall_seconds']['p95'])


def arena_case(family):
    fixture, config, participants = league(family)
    # Keep two strong Recovery leads and representative participant counts. The
    # supporting teams create variable traffic while keeping screening affordable.
    support = ('stage2', 'traffic') + ('greedy',) * (participants - 4)
    case = Match(family, fixture, ('control', 'control', *support), starts='spread',
                 visibility='positions', prediction_history=True)
    return case, config, participants


def challenger(case, planners, binary, arena, spec, output, policy, profile, baseline):
    seat = baseline['seat']
    label = f'{policy}-{profile}'
    name = f'{case.name}-{label}-seat{seat}'
    seats = list(case.policies)
    seats[seat - 1] = label
    daily = FAMILIES[case.name][2]
    match_planners = {**planners, label: PROFILES[profile].planner(policy, binary, daily)}
    match, traffic = run_match(replace(case, name=name, policies=tuple(seats)), match_planners,
                               binary, arena, spec, probe_successors=False)
    save(output / f'{name}.json', {'match': match, 'traffic': traffic})
    candidate = seat_metrics(match, seat)
    opponent = seat_metrics(match, 3 - seat)
    row = {**match_evidence(match), 'policy': policy, 'profile': profile, 'candidate': candidate,
           'frozen_recovery_opponent': opponent['score'],
           'head_to_head': (candidate['score'] > opponent['score']) - (candidate['score'] < opponent['score']),
           'same_seat': comparison(candidate, baseline)}
    print('Arena', name, candidate['score'], 'same-seat', row['same_seat']['score_delta'], flush=True)
    if not row['valid'] or row['policy_fallback_reasons']:
        raise ValueError(f'{name} failed exact or deadline validation')
    return row


def paired_selection(first, other):
    return {'policy': first['policy'], 'profile': first['profile'],
            'matched_runs': [first['match'], other['match']], 'reason': 'paired_same_seat_gain',
            'seats': [row['candidate'] for row in (first, other)],
            'same_seat': [row['same_seat'] for row in (first, other)]}


def qualify_family(family, binary, arena, opponents, spec, output, persist):
    case, config, participants = arena_case(family)
    window = config['daySeconds'][0]
    planners = {**opponents, 'control': PROFILES['B0'].planner('recovery', binary, window)}
    evidence = {'family': family, 'fixture': file_identity(case.fixture), 'participants': participants,
                'daily_window_seconds': window, 'selection_window_seconds': config['agent_selection_time_limit'],
                'supporting_policies': case.policies[2:], 'matches': [], 'scaled_fixed_state_screen': []}
    print('Arena', family, 'control', flush=True)
    control, traffic = run_match(case, planners, binary, arena, spec, probe_successors=False)
    save(output / f'{family}-control.json', {'match': control, 'traffic': traffic})
    baseline = [seat_metrics(control, seat) for seat in (1, 2)]
    evidence['control'] = {**match_evidence(control), 'seats': baseline}
    persist(evidence)
    if not control['valid']:
        raise ValueError(f'{family} Recovery control failed exact or deadline validation')

    def closed_loop(policy, profile, seat=1):
        row = challenger(case, planners, binary, arena, spec, output, policy, profile, baseline[seat - 1])
        evidence['matches'].append(row)
        persist(evidence)
        return row

    ase = closed_loop('ase', 'B0')
    closed_loop('recovery', 'Light')
    if family in ('hard-v12', 'hard-v3', 'medium-v3') or better_than_control(ase):
        closed_loop('ase', 'Light')

    states = list(frozen_states(control, traffic, binary, arena))
    if family in ('hard-v12', 'hard-v3'):
        # Compare longer profiles on a nonfinal start with the largest remaining
        # serving opportunity. Promote only a coverage-preserving immediate gain.
        game = min(states[:-1], key=lambda g: (baseline[0]['days'][g['day'] - 1]['servings'], -g['steps'], g['day']))
        gains = [row for row in evidence['matches'] if better_than_control(row)]
        leader = max(gains, key=candidate_key) if gains else {'policy': CONTROL[0], 'profile': CONTROL[1]}
        policy = leader['policy']
        reference = state_trial(game, PROFILES[leader['profile']].planner(policy, binary, window),
                                window, spec, 'stage7-scaling')
        evidence['scaled_fixed_state_reference'] = {'policy': policy, 'profile': leader['profile'],
                                                   'observation_sha256': signature(game), **reference}
        gains = []
        for profile in ('Balanced', 'Maximum'):
            row = state_trial(game, PROFILES[profile].planner(policy, binary, window), window, spec, 'stage7-scaling')
            delta = row['score']['servings'] - reference['score']['servings']
            missing = sorted(set(reference['day_types']) - set(row['day_types']))
            row.update(policy=policy, profile=profile, serving_delta=delta, missing_reference_brands=missing)
            evidence['scaled_fixed_state_screen'].append(row)
            persist(evidence)
            print('Arena fixed screen', family, profile, policy, 'day', game['day'], 'serving delta', delta, flush=True)
            if not missing and delta > 0:
                gains.append(row)
        if gains:
            first = max(gains, key=lambda row: (row['serving_delta'], -row['timing']['subprocess_wall_seconds']))
            closed_loop(first['policy'], first['profile'])

    candidates = sorted((row for row in evidence['matches'] if better_than_control(row)),
                        key=candidate_key, reverse=True)
    selection = {'policy': CONTROL[0], 'profile': CONTROL[1], 'matched_runs': [control['match']],
                 'reason': 'no_confirmed_challenger', 'seats': baseline}
    for first in candidates:
        other = closed_loop(first['policy'], first['profile'], seat=2)
        if preserves_totals(other) and tuple(other['same_seat']['score_delta']) >= (0, 0, 0):
            selection = paired_selection(first, other)
            break
    evidence['selection'] = selection
    evidence['fallback'] = {'policy': CONTROL[0], 'profile': CONTROL[1]}
    audit_profiles = dict.fromkeys(('B0', selection['profile']))
    evidence['auto'] = []
    for profile in audit_profiles:
        outcome = state_trial(states[0], PROFILES[profile].planner('auto', binary, window), window, spec, 'stage7-auto')
        evidence['auto'].append({'profile': profile, 'observation_sha256': signature(states[0]), **outcome})
    if family == 'hard-v12':
        for label, profile, remaining in (('alternate_seed', replace(PROFILES['B0'], seed=271), window),
                                          ('short_countdown', PROFILES['B0'], 5)):
            outcome = state_trial(states[0], profile.planner('auto', binary, remaining), remaining, spec, 'stage7-auto')
            if outcome['timing']['solver_policy']['selected'] != 'recovery':
                raise ValueError(f'Auto did not abstain under {label}')
            evidence['auto'].append({'profile': 'B0', 'control': label, 'observation_sha256': signature(states[0]), **outcome})
    persist(evidence)
    return evidence


def frozen_opponents(work, binary, arena):
    stage2 = frozen_build(work, 'S2')
    opponents = policies_for(binary, arena, stage2)
    return {name: replace(opponents[name], request={**opponents[name].request, 'seconds': 1},
                          checkpoint=CHECKPOINTS['S2'] if name == 'stage2' else BASE_COMMIT)
            for name in ('stage2', 'traffic', 'greedy')}


def opponent_identities(opponents):
    return {name: {**file_identity(opp.binary), 'request': opp.request, 'checkpoint': opp.checkpoint}
            for name, opp in opponents.items()}


def competitive(args, binary):
    arena = build_arena()
    opponents = frozen_opponents(args.work, binary, arena)
    evidence = {**provenance(binary), 'evaluation': 'closed_loop', 'arena': file_identity(arena),
                'control_policy': CONTROL, 'supplemental_opponents': opponent_identities(opponents), 'families': {}}

    def persist(entry):
        evidence['families'][entry['family']] = entry
        save(args.output, evidence)

    spec = load(OPENAPI)
    for family in args.families:
        qualify_family(family, binary, arena, opponents, spec, args.work / 'matches', persist)

    evidence['load_average_end'] = os.getloadavg()
    save(args.output, evidence)


def pair_key(pair):
    scores = [seat['score'] for seat in pair['seats']]
    slowest = max(seat['solver_wall_seconds']['max'] for seat in pair['seats'])
    return tuple(map(sum, zip(*scores, strict=True))), -slowest


def pair_headroom(pair):
    return min(seat['pre_validation_headroom_seconds']['minimum'] for seat in pair['seats'])


def competition_choice(family):
    control = {'policy': CONTROL[0], 'profile': CONTROL[1], 'matched_runs': [family['control']['match']],
               'reason': 'no_qualified_paired_gain', 'seats': family['control']['seats']}
    trials = {}
    for row in family['matches']:
        trials.setdefault((row['policy'], row['profile']), {})[row['candidate']['seat']] = row
    candidates = []
    for rows in trials.values():
        if set(rows) != {1, 2} or not all(preserves_totals(row) for row in rows.values()):
            continue
        pair = paired_selection(rows[1], rows[2])
        if pair_headroom(pair) > MARGIN and pair_key(pair)[0] > pair_key(control)[0]:
            pair['reason'] = 'pooled_paired_score_gain'
            candidates.append(pair)
    candidates.sort(key=pair_key, reverse=True)
    winner = candidates[0] if candidates else control
    fallback = next((pair for pair in candidates[1:]
                     if PROFILES[pair['profile']].seconds < PROFILES[winner['profile']].seconds
                     and pair_headroom(pair) > pair_headroom(winner)), control)
    return winner, {key: fallback[key] for key in ('policy', 'profile')}


def deployment(family, selected, faster):
    fallback = {'policy': CONTROL[0], 'profile': CONTROL[1]}
    if family == 'medium-v12' and selected['policy'] == 'ase':
        # Stage 3.10's stronger opponent mix found cumulative coverage losses
        # at both Medium seats. The Stage 7 serving gain is matchup-specific.
        return {**fallback, 'reason': 'archived_paired_coverage_regression',
                'evidence': 'benchmarks/stage310-report.md'}, fallback
    if (family == 'hard-v3' and selected['profile'] == 'Balanced'
            and faster == {'policy': 'recovery', 'profile': 'Light'}):
        # The measured Balanced pair gained three servings over Light and
        # reduced worst-case headroom from nearly 45 seconds to 4.31 seconds.
        return {**faster, 'reason': 'light_retains_paired_gain_with_more_deadline_headroom'}, fallback
    return {key: selected[key] for key in ('policy', 'profile', 'reason')}, faster


def confirm(args, binary):
    evidence = load(args.arena_results)
    family = evidence['families'][args.family]
    matching = [row for row in family['matches'] if (row['policy'], row['profile']) == (args.policy, args.profile)]
    if len(matching) == 2:
        print('Both seats already measured', args.family, args.policy, args.profile)
        return
    if len(matching) != 1 or matching[0]['candidate']['seat'] != 1 or not better_than_control(matching[0]):
        raise ValueError('Confirmation requires a measurable, coverage-preserving first-seat gain')
    arena = build_arena()
    opponents = frozen_opponents(args.work, binary, arena)
    if (file_identity(binary) != evidence['solver'] or file_identity(arena) != evidence['arena']
            or opponent_identities(opponents) != evidence['supplemental_opponents']):
        raise ValueError('The confirmation must use the original frozen executables and opponent settings')
    case, _, _ = arena_case(args.family)
    daily = family['daily_window_seconds']
    planners = {**opponents, 'control': PROFILES['B0'].planner('recovery', binary, daily)}
    first = matching[0]
    other = challenger(case, planners, binary, arena, load(OPENAPI), args.work / 'matches',
                       args.policy, args.profile, family['control']['seats'][1])
    family['matches'].append(other)
    family['additional_confirmation'] = {'policy': args.policy, 'profile': args.profile,
                                         'matches': [first['match'], other['match']]}
    save(args.arena_results, evidence)


def dotenv(policy, profile):
    return f"""# Agent selection
HEXUDON_AGENT_TYPES=

# Solver policy
HEXUDON_SOLVER_POLICY={policy}

# Search configuration
HEXUDON_SECONDS={profile.seconds}
HEXUDON_TRIALS={profile.trials}
HEXUDON_SEED={profile.seed}

# Multi-day lookahead
HEXUDON_LOOKAHEAD={profile.lookahead}
HEXUDON_TERMINAL_HEURISTIC={profile.terminal_heuristic}

# Global ALNS
HEXUDON_ALNS_ITERATIONS={profile.alns_iterations}
HEXUDON_ALNS_WORKERS={profile.alns_workers}

# Traffic-aware routing
HEXUDON_TRAFFIC_PROFILE={profile.traffic_profile}

# Runtime configuration
HEXUDON_BASE_URL={BASE_URL}
HEXUDON_TOKEN=REPLACE_WITH_TEAM_TOKEN
HEXUDON_GAME_ID=REPLACE_WITH_ACTIVE_GAME_ID
HEXUDON_TEAM_ID=REPLACE_WITH_TEAM_ID
HEXUDON_MODE=active
HEXUDON_TIMEOUT=15
HEXUDON_POLL_SECONDS=0.5
HEXUDON_DEADLINE_MARGIN={MARGIN}
HEXUDON_RUNTIME_DIR=runtime
"""


def settings_check(policy, profile):
    with TemporaryDirectory(prefix='procon-stage7-env-') as directory:
        env = Path(directory) / 'qualification.env'
        env.write_text(dotenv(policy, profile), encoding='utf-8')
        with patch.dict(os.environ, {}, clear=True):
            load_environment(env)
            settings = Settings.from_env()
        with patch.dict(os.environ, {'HEXUDON_SOLVER_POLICY': 'recovery', 'HEXUDON_SECONDS': '5',
                                    'HEXUDON_TRIALS': '6'}, clear=True):
            load_environment(env)
            overridden = Settings.from_env()
    if (settings.solver_policy != policy or settings.mode != 'active' or settings.agent_types is not None
            or settings.deadline_margin != MARGIN or settings.cpp_binary is not None
            or any(getattr(settings, key) != value for key, value in asdict(profile).items())):
        raise ValueError('Qualifier dotenv did not round-trip through production settings')
    if (overridden.solver_policy, overridden.seconds, overridden.trials) != ('recovery', 5, 6):
        raise ValueError('Shell overrides did not take precedence over dotenv')
    return settings


def timing(binary, settings, field, countdown, elapsed):
    result = request_native({'operation': 'timing', 'state': {field: countdown}, 'field': field,
                             'observed_at': 0, 'now': elapsed, 'seconds': settings.seconds,
                             'margin': settings.deadline_margin}, binary=binary, timeout=5)['result']
    remaining = countdown - elapsed
    expected = min(settings.seconds, remaining - settings.deadline_margin)
    if (result['open'] != (expected > 0) or abs(result['remaining'] - remaining) > 1e-8
            or abs(result['seconds'] - expected) > 1e-8):
        raise ValueError(f'Unexpected native countdown budget for {field}')
    return {'countdown_seconds': countdown, 'observation_age_seconds': elapsed, **result}


def readiness(args, binary):
    qualifications = load(args.arena_results)['families']
    spec = load(OPENAPI)
    evidence = {**provenance(binary), 'evaluation': 'local_runtime_readiness', 'families': {}, 'dotenv': {}}
    for family, decisions in qualifications.items():
        _, config, _ = league(family)
        selected, faster = competition_choice(decisions)
        recommended, fallback = deployment(family, selected, faster)
        policy, profile = (recommended[key] for key in ('policy', 'profile'))
        settings = settings_check(policy, PROFILES[profile])
        for option in (recommended, fallback, selected):
            name, recipe = option['policy'], option['profile']
            settings_check(name, PROFILES[recipe])
            evidence['dotenv'][f'{name}-{recipe}'] = dotenv(name, PROFILES[recipe])
        selection = timing(binary, settings, 'selection_deadline_in', config['agent_selection_time_limit'], 0.2)
        daily = timing(binary, settings, 'day_deadline_in', config['daySeconds'][0], 0.2)
        late_day = timing(binary, settings, 'day_deadline_in', 4, 0.7)
        closed = timing(binary, settings, 'day_deadline_in', 4, 1.1)
        modes = {}
        for visibility in ('hidden', 'visible'):
            count = len(config['agents'])
            visible_config = config if visibility == 'visible' else {'board_withheld': True, 'agents': [None] * count}
            started = perf_counter()
            types, reason = choose_roles(visible_config, replace(settings, cpp_binary=str(binary)),
                                         seconds=selection['seconds'], timeout=selection['seconds'] + PROCESS_ALLOWANCE)
            validate_post_body(spec, ROLES, {'game_id': family, 'types': types})
            elapsed = perf_counter() - started
            if elapsed >= selection['remaining'] or elapsed > selection['seconds'] + PROCESS_ALLOWANCE:
                raise ValueError(f'{family} Legacy selection exceeded its deadline')
            if visibility == 'hidden' and types != [0] * (count - 1) + [1]:
                raise ValueError(f'{family} Legacy hidden-board role vector differs from the arena roster')
            modes[visibility] = {'types': types, 'reason': reason, 'validated_wall_seconds': elapsed,
                                 'headroom_seconds': selection['remaining'] - elapsed}
        evidence['families'][family] = {'policy': policy, 'profile': profile, 'selection_timing': selection,
                                       'daily_timing': daily, 'late_day_timing': late_day, 'closed_timing': closed,
                                       'legacy_selection': modes, 'shell_precedence_verified': True,
                                       'competition_selection': selected, 'recommendation': recommended,
                                       'fallback': fallback}
        save(args.output, evidence)
        print('Readiness', family, f'{policy}/{profile}', 'Legacy roles', modes['hidden']['types'],
              modes['visible']['types'], flush=True)
    settings_check('recovery', PROFILES['B0'])
    evidence['dotenv']['recovery-B0'] = dotenv('recovery', PROFILES['B0'])
    evidence['load_average_end'] = os.getloadavg()
    save(args.output, evidence)


def regression_evidence(work):
    evidence = load(work / 'regressions.json')
    log = (work / 'tests.log').read_text(encoding='utf-8')
    if '\nRan 188 tests in ' not in log or '\nOK\n' not in log:
        raise ValueError('The full 188-test run must pass before collecting results')
    evidence['tests'] = {'passed': 188, 'failures': 0, 'log': file_identity(work / 'tests.log')}
    technical = work / 'technical-replay.json'
    archive = ROOT / 'benchmarks' / 'stage37c-results.json'
    if technical.read_bytes() != archive.read_bytes():
        raise ValueError('Technical Check replay differs from the Stage 3.7C archive')
    evidence['technical_check']['byte_identical_archive'] = True
    evidence['technical_check']['replay'] = file_identity(technical)
    evidence['timed_practice'] = load(work / 'practice-timed.json')
    scripted = load(work / 'scripted' / 'summary.json')['matches']
    archived = load(ROOT / 'benchmarks' / 'stage36-results.json')['synthetic']
    for row, current, prior in zip(evidence['scripted']['cases'], scripted, archived, strict=True):
        if row['case'] != current['case'] or current['case'] != prior['case']:
            raise ValueError('Scripted case order differs from the archive')
        row['archive_score'] = prior['score']
        row['identical_archived_action_days'] = sum(
            a['actions_sha256'] == b['actions_sha256'] for a, b in zip(current['days'], prior['days'], strict=True))
        row['maximum_solver_wall_seconds'] = current['max_daily_subprocess_seconds']
    return evidence


def collect(args, binary):
    fixed_runs = load(args.work / 'fixed.json')
    arena_runs = load(args.work / 'arena.json')
    runtime = load(args.work / 'readiness.json')
    families = arena_runs['families']
    if set(families) != set(FAMILIES) or set(runtime['families']) != set(FAMILIES):
        raise ValueError('Qualification and readiness are required for all six published families')
    for name, family in families.items():
        selected, faster = competition_choice(family)
        recommended, fallback = deployment(name, selected, faster)
        checked = runtime['families'][name]
        if (selected != checked['competition_selection'] or recommended != checked['recommendation']
                or fallback != checked['fallback']):
            raise ValueError(f'Rerun readiness after the completed {name} paired comparisons')
        family['screen_selection'] = family['selection']
        family['selection'], family['fallback'] = selected, fallback
        family['recommendation'] = checked['recommendation']
    matches = [match for family in families.values() for match in (family['control'], *family['matches'])]
    invalid, missed = (sum(row[key] for row in matches) for key in ('invalid_actions', 'missed_offline_deadlines'))
    if invalid or missed or not all(row['valid'] for row in matches):
        raise ValueError('A closed-loop match failed exact or offline deadline qualification')
    run_names = [f'{name}-control' for name in families]
    run_names.extend(row['match'] for family in families.values() for row in family['matches'])
    timings = []
    for name in run_names:
        raw = load(args.work / 'matches' / f'{name}.json')['match']
        timings.extend(row['planning'] for day in raw['days'] for row in day['teams'])
    team_days = sum(row['independently_replayed_team_days'] for row in matches)
    if len(timings) != team_days:
        raise ValueError('Raw arena traces and independently replayed counts differ')
    regressions = regression_evidence(args.work)
    current_solver = file_identity(binary)
    if any(run['solver'] != current_solver for run in (fixed_runs, arena_runs, runtime, regressions)):
        raise ValueError('All qualification runs must use the same production binary')
    archive = load(ROOT / 'benchmarks' / 'stage37c-results.json')
    fixed_runs['archive_missing_servings'] = archive['totals']['uncollected_servings_within_ceiling']
    fixed_runs['focused_missing_servings'] = sum(
        archive['days'][day - 1]['metrics']['uncollected_servings_within_ceiling'] for day in FOCUS_DAYS)
    result = {
        'schema_version': 1, 'implementation_commit': BASE_COMMIT,
        'score_order': ['match_wide_brands', 'cumulative_daily_brands', 'servings'],
        'official_cumulative_response_time_available': False,
        'profiles': {key: asdict(value) for key, value in PROFILES.items()},
        'profile_provenance': {'Balanced': 'Supplied ENV13 recipe with a 60-second configured cap',
                               'Maximum': 'Supplied ENV17 recipe with a 60-second configured cap'},
        'competition_windows': {family: dict(zip(('agents', 'selection_seconds', 'daily_seconds'), values[:3]))
                                for family, values in FAMILIES.items()},
        'arena_execution': {'matches': len(matches), 'team_days': team_days,
                            'invalid_actions': invalid, 'missed_offline_deadlines': missed,
                            'fallback_team_days': team_days - sum(row['statuses'].get('accepted', 0) for row in matches),
                            'largest_native_tail_seconds': max(
                                row['native_seconds'] - row['effective_search_seconds'] for row in timings),
                            'largest_subprocess_tail_seconds': max(
                                row['subprocess_wall_seconds'] - row['effective_search_seconds'] for row in timings),
                            'minimum_headroom_seconds': min(
                                row['offline_reference_window_seconds'] - row['subprocess_wall_seconds'] for row in timings)},
        'regression_verification': regressions,
        'technical_check': fixed_runs, 'arena': arena_runs, 'readiness': runtime,
    }
    args.output.parent.mkdir(parents=True, exist_ok=True)
    temporary = args.output.with_suffix('.json.tmp')
    temporary.write_text(json.dumps(result, indent=2, allow_nan=False) + '\n', encoding='utf-8')
    temporary.replace(args.output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    phases = parser.add_subparsers(dest='phase', required=True)
    phases.add_parser('fixed').add_argument('--output', type=Path, required=True)
    arena = phases.add_parser('arena')
    arena.add_argument('--output', type=Path, required=True)
    arena.add_argument('--work', type=Path, default=Path('runtime/stage7'))
    arena.add_argument('--families', nargs='+', choices=FAMILIES, default=list(FAMILIES))
    paired = phases.add_parser('confirm')
    paired.add_argument('--arena-results', type=Path, required=True)
    paired.add_argument('--work', type=Path, default=Path('runtime/stage7'))
    paired.add_argument('--family', choices=FAMILIES, required=True)
    paired.add_argument('--policy', choices=POLICIES, required=True)
    paired.add_argument('--profile', choices=PROFILES, required=True)
    runtime = phases.add_parser('readiness')
    runtime.add_argument('--arena-results', type=Path, required=True)
    runtime.add_argument('--output', type=Path, required=True)
    combined = phases.add_parser('collect')
    combined.add_argument('--work', type=Path, default=Path('runtime/stage7'))
    combined.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    subprocess.run(['git', 'diff', '--quiet', BASE_COMMIT, '--', 'cpp', 'hexudon', 'run.sh'], cwd=ROOT, check=True)
    subprocess.run(['sh', 'cpp/build.sh', '--if-needed'], cwd=ROOT, check=True)
    {'fixed': fixed, 'arena': competitive, 'confirm': confirm, 'readiness': readiness,
     'collect': collect}[args.phase](args, binary_path())


if __name__ == '__main__':
    main()

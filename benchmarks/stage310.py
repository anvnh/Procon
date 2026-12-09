"""Screen production solver policies using recorded observations and the exact offline arena."""

import argparse
from collections import Counter
from dataclasses import replace
import os
from pathlib import Path
from statistics import mean, median, quantiles
import subprocess
from time import perf_counter

from benchmarks.alns import replay, score
from benchmarks.multiplayer import (
    ARCHIVE, PRACTICE, ROOT, Match, archive_reference, build_arena, file_identity, host_details,
    observations_with_history, policies_for, run_match, write_result,
)
from benchmarks.multiplayer_metrics import CONDITIONS
from benchmarks.stability import load, require_exact, signature
from benchmarks.stage36 import CASES, OPENAPI, search_counts, terminate
from benchmarks.stage37c import audit_replay, frozen_observations, replay_day
from benchmarks.stage37c_capture import FIXTURE
from benchmarks.stage39 import CHECKPOINTS, frozen_build, qualification_cases, recorded_budgets
from hexudon.api import ACTIVE_ACTIONS, validate_post_body
from hexudon.config import SOLVER_POLICIES
from hexudon.native_bridge import binary_path, plan_day
from hexudon.wire import normalize_official, official_plan


PROFILES = {
    'B0': (5, 6, 2, 400, 4),
    'ENV13': (30, 6, 3, 400, 4),
    'ENV17': (30, 50, 4, 100_000, 8),
}


def options(profile, seed, budget=None):
    seconds, trials, depth, iterations, workers = PROFILES[profile]
    return {'seconds': seconds if budget is None else budget, 'seed': seed, 'trials': trials,
            'lookahead': depth, 'terminal_heuristic': 'coverage', 'alns_iterations': iterations,
            'alns_workers': workers, 'traffic_profile': 'recovery'}


def request_options(profile, seed, budget=None):
    request = options(profile, seed, budget)
    return {'operation': 'plan', 'alns': {'iterations': request.pop('alns_iterations'),
                                        'workers': request.pop('alns_workers')},
            'traffic': {'profile': request.pop('traffic_profile')}, **request}


def save(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    write_result(path, payload)


def environment(binary):
    host = host_details()
    if hasattr(os, 'sched_getaffinity'):
        host['cpu_affinity'] = sorted(os.sched_getaffinity(0))
    return {'host': host, 'solver': file_identity(binary)}


def fixed(args, binary):
    fixture = load(FIXTURE)
    budgets = recorded_budgets(fixture)
    games = frozen_observations(fixture, binary=binary)
    spec = load(OPENAPI)
    rows = []
    evidence = {'phase': 'fixed', **environment(binary), 'fixture': file_identity(FIXTURE),
                'seed': args.seed, 'rows': rows}
    for day in args.days:
        previous = {1: games[day - 2]} if day > 1 else {}
        archived = fixture['days'][day - 1]
        _, observations = observations_with_history({'observations': [{'team_id': 1, 'game': games[day - 1]}]}, previous)
        game = observations[1]
        for profile in args.profiles:
            settings = options(profile, args.seed, budgets[day - 1] if profile != 'B0' else None)
            for policy in args.policies:
                before = perf_counter()
                plan = plan_day(game, binary=binary, seed_offset=day - 1, solver_policy=policy,
                                timeout=settings['seconds'] + 0.25, **settings)
                wall = perf_counter() - before
                matrix, report = plan['official_actions'], plan['report']
                body = official_plan(game, plan, 'stage-310-fixed', binary=binary)
                validate_post_body(spec, ACTIVE_ACTIONS, body)
                if body['actions'] != matrix or body['day'] != day - 1 or wall > 30:
                    raise ValueError('Fixed-state planning failed the payload or window check')
                checked, independent, metrics = replay_day(game, matrix, binary=binary)
                require_exact(game, checked, report)
                require_exact(game, checked, independent)
                prediction = report.get('traffic_prediction', {})
                row = {'day': day, 'policy': policy, 'profile': profile, 'settings': settings,
                       'observation_sha256': signature(game), 'archived_observation_sha256': signature(games[day - 1]),
                       'actions_sha256': signature(matrix), 'official_actions': matrix,
                       'archived_matrix': matrix == archived['official_actions'], 'valid': True,
                       'score': checked['score'], 'terminal_readiness': metrics['terminal_readiness'],
                       'missing_archived_brands': sorted(set(archived['local_report']['day_types']) - set(checked['day_types'])),
                       'recorded_servings': archived['local_report']['score']['servings'],
                       'wall_seconds': wall, 'native_seconds': report['optimizer_seconds'],
                       'search_counts': search_counts(report), 'termination': terminate(report),
                       'alns_forecast_and_validation_seconds': report.get('alns', {}).get('forecast_and_validation_seconds', 0),
                       'recovery_forecast_seconds': report.get('traffic_search', {}).get('forecast_seconds', 0),
                       'prediction': {key: prediction[key] for key in (
                           'initialization_seconds', 'projection_seconds', 'telemetry_seconds',
                           'previous_road_observation_count', 'modeled_opponent_agents') if key in prediction},
                       'solver_policy': report['solver_policy']}
                for key in ('adaptive_search', 'hybrid_search', 'lookahead'):
                    if key in report:
                        row[key] = report[key]
                rows.append(row)
                print(profile, day, policy, checked['score'], round(wall, 3),
                      report['solver_policy']['effective'], flush=True)
                save(args.output, evidence)
    return 0


def distribution(values):
    return {'min': min(values), 'median': median(values), 'mean': mean(values),
            'p95': quantiles(values, n=20, method='inclusive')[-1], 'max': max(values)}


def compact_match(match, case, candidate_label):
    board = {row['team_id']: row for row in match['rankings']}
    candidate_id, baseline_id = case.policies.index(candidate_label) + 1, case.policies[:2].index('B0') + 1
    candidate, baseline = board[candidate_id], board[baseline_id]
    order = (candidate_id, baseline_id)
    days = [[day['teams'][seat - 1] for seat in order] for day in match['days']]
    all_rows = [team for day in match['days'] for team in day['teams']]
    execution_fallbacks = Counter(
        cause for row, _ in days if (cause := row['planning'].get('fallback') or
            row['planning'].get('solver_policy', {}).get('fallback_reason'))
    )
    adaptive_accepted = sum(max(0, len(row['planning'].get('adaptive_search', {}).get('incumbent_progression', [])) - 1)
                            for row, _ in days)
    hybrid = [row['planning']['hybrid_search'] for row, _ in days if 'hybrid_search' in row['planning']]
    counts = Counter(row['status'] for row in all_rows)
    return {**{key: match[key] for key in ('match', 'case', 'fixture', 'teams', 'starting_assignments', 'invocation_order',
                                          'independently_replayed_team_days', 'valid')},
            'candidate': {key: candidate[key] for key in ('team_id', 'rank', 'score', 'start_positions')},
            'baseline': {key: baseline[key] for key in ('team_id', 'rank', 'score', 'start_positions')},
            'head_to_head': 'win' if candidate['score'] > baseline['score'] else
                            'loss' if candidate['score'] < baseline['score'] else 'tie',
            'candidate_runtime_seconds': distribution([a['planning']['subprocess_wall_seconds'] for a, _ in days]),
            'baseline_runtime_seconds': distribution([b['planning']['subprocess_wall_seconds'] for _, b in days]),
            'invalid_submissions': counts['invalid_action'], 'deadline_misses': counts['missed_deadline'] + counts['timeout'],
            'arena_fallbacks': len(all_rows) - counts['accepted'], 'policy_fallback_reasons': dict(execution_fallbacks),
            'arena_status_counts': dict(counts), 'arena_wall_seconds': match['runtime']['arena_wall_seconds'],
            'candidate_days': [{'day': day, 'score': a['score'], 'actions_sha256': a['actions_sha256'],
                                'policy': a['planning'].get('solver_policy', {}),
                                'missing_brands': sorted(set(b['day_types']) - set(a['day_types'])),
                                'baseline_score': b['score']} for day, (a, b) in enumerate(days, 1)],
            'adaptive_accepted_in_search': adaptive_accepted,
            'hybrid_terminations': dict(Counter(h['termination'] for h in hybrid)),
            'hybrid_incumbent_wall_seconds': [h['incumbent']['elapsed_seconds'] for h in hybrid]}


def qualify(args, binary):
    baseline = frozen_build(args.work, 'B0')
    archived = frozen_build(args.work, 'S2')
    arena = build_arena()
    planners = policies_for(baseline, arena, archived)
    planners['B0'] = replace(planners['recovery'], checkpoint=CHECKPOINTS['B0'])
    profile = args.profile
    budget = 26.5 if profile != 'B0' else None
    label = args.policy
    planners[label] = replace(planners['B0'], identity=f'Stage 3.10 {label}', binary=binary, checkpoint=None,
                             request={**request_options(profile, args.seed, budget), 'solver_policy': label})
    # In scaling runs both head-to-head policies receive the larger budget.
    baseline_label = 'B0'
    if profile != 'B0':
        baseline_label = 'scaled_recovery'
        planners[baseline_label] = replace(planners['B0'], request=request_options(profile, args.seed, budget))
    elif args.seed != 42:
        baseline_label = 'seeded_recovery'
        planners[baseline_label] = replace(planners['B0'], request=request_options(profile, args.seed))
    cases = {case.name: replace(case, prediction_history=True) for case in qualification_cases(label)}
    # The hard pair uses distinct starts so the seat exchange tests terminal and fuel sensitivity.
    hard = replace(cases['hard-v12'], starts='spread')
    cases[hard.name] = hard
    cases['hard-v12-swap'] = replace(hard, name='hard-v12-swap', policies=('B0', label, *hard.policies[2:]),
                                    reverse_invocation=True)
    if any(name not in cases for name in args.matches):
        raise ValueError('Unknown match selection')
    evidence = {'phase': 'qualify', **environment(binary), 'profile': profile, 'policy': label,
                'seed': args.seed, 'arena': file_identity(arena), 'scheduled_matches': args.matches,
                'planners': {key: {'request': value.request, 'checkpoint': value.checkpoint, **file_identity(value.binary)}
                             for key, value in planners.items()}, 'matches': []}
    spec = load(OPENAPI)
    raw = args.output.with_suffix('')
    valid = True
    for name in args.matches:
        case = cases[name]
        if baseline_label != 'B0':
            case = replace(case, policies=tuple(baseline_label if i < 2 and p == 'B0' else p
                                                for i, p in enumerate(case.policies)))
        match, traffic = run_match(case, planners, baseline, arena, spec, probe_successors=False)
        save(raw / f'{case.name}.json', {'match': match, 'traffic': traffic})
        # Keep the lead Recovery seat identifiable even when its budget or seed was changed.
        summary_case = replace(case, policies=tuple('B0' if p == baseline_label else p for p in case.policies))
        row = compact_match(match, summary_case, label)
        print(name, label, row['candidate']['score'], row['baseline']['score'], row['head_to_head'], row['valid'], flush=True)
        evidence['matches'].append(row)
        save(args.output, evidence)
        valid &= row['valid'] and not any(reason in row['policy_fallback_reasons'] for reason in (
            'native_search_failed', 'native_validation_failed', 'warm_start_mismatch', 'prediction_unavailable',
            'incomplete_scenarios'))
    return int(not valid)


def regress(args, binary):
    archive = archive_reference()
    matrices = archive['official_actions']
    practice = load(PRACTICE)['game']
    practice['road_conditions'] = {str(cell): 'smooth' for cell, terrain in enumerate(practice['terrain'])
                                   if terrain == 'road'}
    states, reports = replay(practice, matrices, binary)
    for game, matrix, report in zip(states, matrices, reports, strict=True):
        native, independent, _ = replay_day(game, matrix, binary=binary)
        require_exact(game, report, native)
        require_exact(game, report, independent)
        if native['official_actions'] != matrix:
            raise ValueError('Practice action matrix failed exact round trip')
    technical = load(FIXTURE)
    audit = audit_replay(technical, frozen_observations(technical, binary=binary), binary=binary)
    if score(reports) != archive['score'] or audit != load(ROOT / 'benchmarks' / 'stage37c-results.json'):
        raise ValueError('Archived replay differs from the recorded results')
    result = {'phase': 'regress', **environment(binary), 'practice': {'fixture': file_identity(ARCHIVE),
              'score': score(reports), 'exact_action_days': len(matrices), 'actions_sha256': [signature(m) for m in matrices]},
              'technical_check': {'score': audit['replayed_score'], 'exact_action_days': len(audit['days']),
                                  'refueling_events': audit['totals']['refueling_events'], 'discrepancies': 0}}
    if args.scripted:
        checks = []
        for name in CASES:
            match = load(args.scripted / f'{name}.json')
            for day in match['days']:
                native, independent, _ = replay_day(day['start'], day['actions'], binary=binary)
                require_exact(day['start'], native, day['checked'])
                require_exact(day['start'], native, independent)
                if day['subprocess_wall_seconds'] > day['official_window_seconds']:
                    raise ValueError(f'{name} missed its offline deadline')
            checks.append({'case': name, 'days': len(match['days']), 'score': match['score'], 'valid': match['valid']})
        result['scripted'] = {'cases': checks, 'days': sum(row['days'] for row in checks)}
        if result['scripted']['days'] != 53 or not all(row['valid'] for row in checks):
            raise ValueError('Expected 53 validated scripted days')
    save(args.output, result)
    print({k: v for k, v in result.items() if k not in ('host', 'solver')}, flush=True)
    return 0


def practice(args, binary):
    arena = build_arena()
    frozen = frozen_build(args.work, 'B0')
    planners = policies_for(frozen, arena)
    planners['current'] = replace(planners['recovery'], binary=binary,
                                  request={**request_options('B0', 42), 'solver_policy': 'recovery'})
    evidence = {'phase': 'practice', **environment(binary), 'runs': []}
    for label in ('recovery', 'current'):
        case = Match(f'practice-{label}', PRACTICE, (label,), groups=('A',))
        match, _ = run_match(case, planners, frozen, arena, load(OPENAPI), probe_successors=False)
        evidence['runs'].append({'label': label, 'binary': file_identity(planners[label].binary),
                                 **match['practice_baseline'], 'score': match['rankings'][0]['score'],
                                 'valid': match['valid'], 'runtime': match['runtime']})
    save(args.output, evidence)
    print(evidence['runs'], flush=True)
    return int(not all(run['valid'] for run in evidence['runs']))


def diagnose_medium(args, binary):
    first = load(args.paired / 'medium-v12.json')
    swap = load(args.paired / 'medium-v12-swap.json')
    template = normalize_official(load(ROOT / first['match']['fixture']['path'])['config'], binary=binary)
    evidence = {'phase': 'medium_successors', **environment(binary), 'rows': []}
    for seat, (ase, recovery) in enumerate(((first, swap), (swap, first)), 1):
        for idx, (a_day, r_day) in enumerate(zip(ase['match']['days'], recovery['match']['days'], strict=True)):
            a, r = a_day['teams'][seat - 1], r_day['teams'][seat - 1]
            if idx == 0 or a['score']['day_types'] >= r['score']['day_types']:
                continue
            missing = sorted(set(r['day_types']) - set(a['day_types']))
            row = {'seat': seat, 'day': idx + 1, 'previous_day': {}, 'observed_day': {}, 'controls': [],
                   'missing_relative_to_recovery': missing}
            timelines = {'ase': ase, 'recovery': recovery}
            for policy, match in timelines.items():
                prev = match['match']['days'][idx - 1]['teams'][seat - 1]
                now = match['match']['days'][idx]['teams'][seat - 1]
                row['previous_day'][policy] = {'score': prev['score'], 'agents': prev['end_agents'],
                    'adaptive_progression': prev['planning'].get('adaptive_search', {}).get('incumbent_progression', []),
                    'forecast_daily_types': prev['planning'].get('lookahead', {}).get('forecast_daily_types')}
                row['observed_day'][policy] = {'score': now['score'], 'openings': {
                    brand: now['opening_bounds'].get(brand) for brand in missing},
                    'first_refuel': next(iter(now['refuels']), None)}
            for terminal, start in (('ase', a), ('recovery', r)):
                for traffic, match in timelines.items():
                    roads = {str(cell): CONDITIONS[status] for cell, status in zip(
                        match['traffic']['road_cells'], match['traffic']['days'][idx]['actual_condition'], strict=True)}
                    # Hold the immediate route search fixed and remove future lookahead from this retrospective control.
                    game = {**template, 'agents': start['start_agents'], 'day': idx + 1, 'days': idx + 1,
                            'steps': a_day['steps'], 'day_steps': template['day_steps'][:idx + 1],
                            'road_conditions': roads, 'seen_global': sorted({spot['chain'] for spot in template['spots']})}
                    plan = plan_day(game, **options('B0', 42), solver_policy='recovery', binary=binary, seed_offset=idx,
                                    timeout=5.25)
                    checked, independent, _ = replay_day(game, plan['official_actions'], binary=binary)
                    require_exact(game, checked, independent)
                    row['controls'].append({'terminal': terminal, 'roads': traffic, 'score': checked['score'],
                                            'missing': sorted(set(game['seen_global']) - set(checked['day_types']))})
            evidence['rows'].append(row)
    save(args.output, evidence)
    print([(row['seat'], row['day'], [control['score']['day_types'] for control in row['controls']])
           for row in evidence['rows']], flush=True)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    phases = parser.add_subparsers(dest='phase', required=True)
    for phase in ('fixed', 'qualify', 'regress', 'practice', 'medium'):
        command = phases.add_parser(phase)
        command.add_argument('--output', type=Path, required=True)
        command.add_argument('--binary', type=Path)
        if phase in ('fixed', 'qualify'):
            command.add_argument('--seed', type=int, default=42)
        if phase == 'fixed':
            command.add_argument('--days', nargs='+', type=int, choices=range(1, 7), default=[6, 5, 3])
            command.add_argument('--profiles', nargs='+', choices=PROFILES, default=['B0', 'ENV17'])
            command.add_argument('--policies', nargs='+', choices=SOLVER_POLICIES, default=list(SOLVER_POLICIES))
        elif phase == 'qualify':
            command.add_argument('--policy', choices=SOLVER_POLICIES, required=True)
            command.add_argument('--profile', choices=PROFILES, default='B0')
            command.add_argument('--work', type=Path, default=Path('runtime/stage310'))
            command.add_argument('--matches', nargs='+', required=True)
        elif phase == 'regress':
            command.add_argument('--scripted', type=Path)
        elif phase == 'practice':
            command.add_argument('--work', type=Path, default=Path('runtime/stage310'))
        elif phase == 'medium':
            command.add_argument('--paired', type=Path, required=True)
    args = parser.parse_args()
    if args.binary is None:
        subprocess.run(['sh', 'cpp/build.sh', '--if-needed'], cwd=ROOT, check=True)
    binary = binary_path(args.binary)
    return {'fixed': fixed, 'qualify': qualify, 'regress': regress,
            'practice': practice, 'medium': diagnose_medium}[args.phase](args, binary)


if __name__ == '__main__':
    raise SystemExit(main())

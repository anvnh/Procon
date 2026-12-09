"""Compare opt-in search policies on Technical Check starts and exact multiplayer matches."""

import argparse
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import replace
from io import BytesIO
from pathlib import Path
import subprocess
import tarfile
from time import perf_counter

from benchmarks.multiplayer import (
    Match, ROOT, STAGE2, build_arena, file_identity, policies_for, run_match, write_result,
)
from benchmarks.stability import load, require_exact, signature
from benchmarks.stage36 import FIXTURES, OPENAPI, search_counts, terminate
from benchmarks.stage37c import frozen_observations, replay_day
from benchmarks.stage37c_capture import FIXTURE
from hexudon.api import ACTIVE_ACTIONS, validate_post_body
from hexudon.native_bridge import binary_path, request_native


CHECKPOINTS = {'B0': '25518d353fb1a41aa64839fc71c5f57bab5235c4',
               'B1': 'a4e6de6476ea3ebb832db0519eccbf6c42430a7e', 'S2': STAGE2}
FLAGS = {'F': ('finalists',), 'J': ('batches',), 'A': ('batches', 'finalists'),
         'S': ('serving',), 'AS': ('batches', 'finalists', 'serving'),
         'ASE': ('batches', 'finalists', 'serving', 'endgame')}
SEED = 42


def settings(reference, seconds):
    env17 = reference == 'B1'
    return {'operation': 'plan', 'seed': SEED, 'seconds': seconds, 'trials': 50 if env17 else 6,
            'lookahead': 4 if env17 else 2, 'terminal_heuristic': 'coverage',
            'alns': {'iterations': 100_000 if env17 else 400, 'workers': 8 if env17 else 4},
            'traffic': {'profile': 'recovery'}}


def frozen_build(root, label):
    source = root / f'frozen-{label.lower()}'
    revision = CHECKPOINTS[label]
    content = subprocess.check_output(['git', 'archive', revision, 'cpp'], cwd=ROOT)
    source.mkdir(parents=True, exist_ok=True)
    with tarfile.open(fileobj=BytesIO(content)) as snapshot:
        snapshot.extractall(source, filter='data')
    subprocess.run(['sh', 'cpp/build.sh', '--if-needed'], cwd=source, check=True)
    return binary_path((source / 'build' / 'hexudon_solver').resolve())


def recorded_budgets(fixture):
    if fixture['config']['daySeconds'] != [30] * 6 or fixture['config']['players'] != 24:
        raise ValueError('Unexpected Technical Check window or participant count')
    budgets = []
    for row in fixture['days']:
        search = row['search']
        workers = search['alns']['worker_iterations']
        timing = search['timing']
        if (workers != [100_000] * 8 or search.get('lookahead', {}).get('requested_depth', 4) != 4
                or search['traffic_termination'] != 'full_coverage'
                or not 0 < timing['solver_budget_seconds'] < timing['remaining_before_planning_seconds'] <= 30):
            raise ValueError('Technical Check counters disagree with the documented ENV17 request')
        budgets.append(timing['solver_budget_seconds'])
    return budgets


def run_fixed(game, request, binary, fixture_day, spec, wall_limit, archive_budget):
    before = perf_counter()
    plan = request_native({**request, 'game': game, 'seed_offset': game['day'] - 1}, binary=binary,
                          timeout=min(wall_limit, request['seconds'] + 0.25))
    elapsed = perf_counter() - before
    matrix, report = plan['official_actions'], plan['report']
    validate_post_body(spec, ACTIVE_ACTIONS, {'game_id': 'stage-39-fixed', 'day': game['day'] - 1, 'actions': matrix})
    checked, independent, metrics = replay_day(game, matrix, binary=binary)
    require_exact(game, checked, report)
    require_exact(game, checked, independent)
    local = fixture_day['local_report']
    return {'day': game['day'], 'observation_sha256': signature(game), 'actions_sha256': signature(matrix),
            'same_archived_matrix': matrix == fixture_day['official_actions'], 'score': checked['score'],
            'missing_archived_brands': sorted(set(local['day_types']) - set(checked['day_types'])),
            'archived_servings': local['score']['servings'], 'recorded_solver_budget_seconds': archive_budget,
            'request': request, 'elapsed_seconds': elapsed, 'native_seconds': report['optimizer_seconds'],
            'within_window': elapsed <= wall_limit, 'termination': terminate(report),
            'search_counts': search_counts(report), 'additional_forecasts': report.get('alns', {}).get('additional_forecasts', 0),
            'alns_progression': report.get('alns', {}).get('incumbent_progression', []),
            'adaptive_search': report.get('adaptive_search'), 'terminal_readiness': metrics['terminal_readiness'],
            'official_actions': matrix}


def fixed(args, output, candidate):
    fixture = load(FIXTURE)
    budgets = recorded_budgets(fixture)
    games = frozen_observations(fixture)
    spec = load(OPENAPI)
    binaries = {label: frozen_build(args.work, label) for label in ('B0', 'B1')
                if label in args.variants or (label == 'B1' and 'B' in args.variants)}
    rows = []
    payload = {'schema_version': 1, 'evaluation': 'fixed_state_daily_only', 'seed': SEED,
               'fixture': file_identity(FIXTURE), 'candidate': file_identity(candidate),
               'frozen': {label: {'checkpoint': CHECKPOINTS[label], **file_identity(binary)}
                          for label, binary in binaries.items()}, 'rows': rows}
    for day in args.days:
        for budget in args.budgets or [None]:
            for label in args.variants:
                reference = label if label in CHECKPOINTS else 'B1' if label == 'B' else args.reference
                seconds = budget if budget is not None else 5 if reference == 'B0' else budgets[day - 1]
                request = settings(reference, seconds)
                if label in FLAGS:
                    request['benchmark_search'] = dict.fromkeys(FLAGS[label], True)
                if args.warm:
                    request['operation'] = 'serving_refine'
                    request['official_actions'] = fixture['days'][day - 1]['official_actions']
                if label == 'B0' or label == 'B1' or label == 'B':
                    binary = binaries[reference]
                else:
                    binary = candidate
                row = run_fixed(games[day - 1], request, binary, fixture['days'][day - 1], spec, 30, budgets[day - 1])
                rows.append({'variant': label, **row})
                print(day, label, round(seconds, 3), row['score'], round(row['elapsed_seconds'], 3), flush=True)
                write_result(output, payload)
    return 0


def qualification_cases(variant):
    opponents = ('stage2', 'traffic', 'lookahead', 'B0', 'traffic', 'stage2', 'B0', 'lookahead')
    organizer = (('medium-v12', 6), ('medium-v12-live-variant', 6), ('hard-v12', 8),
                 ('very-hard-v12', 10), ('medium-v3', 4), ('hard-v3', 10), ('easy-v12', 4))
    pairs = []
    for name, count in organizer:
        for swapped in ((False, True) if name == 'medium-v12' else (False,)):
            heads = ('B0', variant) if swapped else (variant, 'B0')
            pairs.append(Match(name + ('-swap' if swapped else ''), FIXTURES / f'{name}.json',
                               (*heads, *opponents[:count - 2]), starts='spread' if name == 'medium-v12' else 'fixture',
                               visibility='positions', reverse_invocation=swapped))
    for name in ('forked-bridges', 'staggered-ridge'):
        path = ROOT / 'benchmarks' / 'fixtures' / 'stage38' / f'{name}.json'
        starts = load(path)['starting_assignments']
        for swapped in (False, True):
            heads = ('B0', variant) if swapped else (variant, 'B0')
            pairs.append(Match(name + ('-swap' if swapped else ''), path, (*heads, *opponents[:len(starts) - 2]),
                               starts=starts, visibility='positions', reverse_invocation=swapped))
    return pairs


def qualify_case(case, planners, frozen, arena, spec, output):
    match, traffic = run_match(case, planners, frozen, arena, spec, probe_successors=False)
    write_result(output / f'{case.name}.json', {'match': match, 'traffic': traffic})
    return {key: match[key] for key in ('match', 'fixture', 'teams', 'starting_assignments', 'invocation_order',
                                        'rankings', 'valid', 'independently_replayed_team_days', 'runtime')}


def qualify(args, output, candidate):
    frozen = frozen_build(args.work, 'B0')
    arena = build_arena()
    archived = frozen_build(args.work, 'S2')
    planners = policies_for(frozen, arena, archived)
    planners['B0'] = replace(planners['recovery'], identity='Frozen Stage 3.7B Recovery', checkpoint=CHECKPOINTS['B0'])
    planners[args.qualifier] = replace(planners['B0'], identity=f'Stage 3.9 {args.qualifier}', binary=candidate,
                                       checkpoint=None, request={**settings('B0', 5),
                                                                 'benchmark_search': dict.fromkeys(FLAGS[args.qualifier], True)})
    cases = qualification_cases(args.qualifier)
    if args.matches:
        cases = [case for case in cases if case.name in args.matches]
        if len(cases) != len(set(args.matches)):
            raise ValueError('Unknown match selection')
    raw = output.with_suffix('')
    raw.mkdir(parents=True, exist_ok=True)
    payload = {'schema_version': 1, 'evaluation': 'closed_loop_simulated_opponents', 'seed': SEED,
               'arena': file_identity(arena), 'qualifier': args.qualifier,
               'policies': {key: {'checkpoint': policy.checkpoint, 'request': policy.request,
                                  'binary': file_identity(policy.binary)}
                            for key, policy in planners.items() if any(key in match.policies for match in cases)},
               'scheduled_matches': [case.name for case in cases], 'matches': []}
    spec = load(OPENAPI)
    with ThreadPoolExecutor(max_workers=args.jobs) as executor:
        pending = [executor.submit(qualify_case, case, planners, frozen, arena, spec, raw) for case in cases]
        for task in as_completed(pending):
            result = task.result()
            payload['matches'].append(result)
            payload['matches'].sort(key=lambda match: payload['scheduled_matches'].index(match['match']))
            print(result['match'], [(row['policy'], row['score']) for row in result['rankings']
                                    if row['policy'] == args.qualifier or row['team_id'] in (1, 2)],
                  result['valid'], flush=True)
            write_result(output, payload)
    return int(not all(match['valid'] for match in payload['matches']))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('fixed', 'qualify'))
    parser.add_argument('--work', type=Path, default=Path('runtime/stage39'))
    parser.add_argument('--output', type=Path, required=True)
    parser.add_argument('--binary', type=Path)
    parser.add_argument('--days', type=int, nargs='+', choices=range(1, 7), default=[6, 5, 3, 1, 2, 4])
    parser.add_argument('--variants', nargs='+', choices=('B', 'B0', 'B1', *FLAGS), default=['B', 'A', 'S', 'AS', 'ASE'])
    parser.add_argument('--reference', choices=('B0', 'B1'), default='B1', help='Request parameters for experimental runs')
    parser.add_argument('--budgets', type=float, nargs='+', choices=(5, 10, 15, 20))
    parser.add_argument('--warm', action='store_true', help='Time an isolated refinement from the recorded matrix')
    parser.add_argument('--qualifier', choices=FLAGS, default='ASE')
    parser.add_argument('--matches', nargs='+')
    parser.add_argument('--jobs', type=int, default=1, choices=(1, 2, 3))
    args = parser.parse_args()
    if args.warm and (args.phase != 'fixed' or any(variant not in FLAGS for variant in args.variants)):
        parser.error('The warm probe takes only experimental fixed-state variants')
    if args.binary is None:
        subprocess.run(['sh', 'cpp/build.sh', '--if-needed'], cwd=ROOT, check=True)
    candidate = binary_path(args.binary)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    return (fixed if args.phase == 'fixed' else qualify)(args, args.output, candidate)


if __name__ == '__main__':
    raise SystemExit(main())

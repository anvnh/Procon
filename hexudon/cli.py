"""Run as: python -m hexudon <command> --help"""
from __future__ import annotations
import argparse
from dataclasses import replace
import json
from pathlib import Path
import sys
from .model import normalize, Game
from .planner import plan_day, select_roles
from .simulator import simulate, commands_to_dict
from .config import Settings, load_environment, effective_game_id, parse_agent_types
from .wire import normalize_official, official_roles
from .runner import MatchRunner, choose_roles, check_acknowledgement
from .api import (Client, APIContractError, load_profile, game_query,
                  normalize_wire, serialize_plan, serialize_roles,
                  schema_endpoint_details, validate_post_body, ROLES, ACTIVE_ACTIONS, PRACTICE_ACTIONS)


def load_json(p):
    return json.loads(Path(p).read_text(encoding='utf-8'))


def save_json(p, value):
    path = Path(p)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + '\n',
                    encoding='utf-8')


def game_to_dict(game: Game) -> dict:
    return {
        'width': game.width, 'height': game.height,
        'terrain': game.terrain,
        'spots': [{'cell':s.cell, 'chain':s.chain, 'stock':s.stock}
                  for s in game.spots],
        'agents': [{'id':a.id, 'position':a.position, 'role':a.role,
                    'fuel':a.fuel} for a in game.agents],
        'road_conditions': game.road_conditions,
        'fuel_capacity': game.fuel_capacity,
        'steps': game.steps, 'day': game.day, 'days': game.days,
        'seen_global': sorted(game.seen_global),
    }


def solve(game: Game, args, output_path: str):
    role_info = None
    if any(a.role == 'unknown' for a in game.agents):
        game, role_info = select_roles(game, trials=min(args.trials,3),
                                      seconds=max(2, args.seconds),seed=args.seed)
    actions, report = plan_day(game, trials=args.trials,
                               seed=args.seed, seconds=args.seconds)
    # Extra independent validation at the boundary.
    sim = simulate(game, actions)
    output = {
        'format': 'HEXUDON-NEUTRAL-PLAN-v1',
        'warning': 'Neutral JSON, not necessarily the organizer POST schema',
        'agents': commands_to_dict(game, actions),
        'report': report,
        'role_selection': role_info,
        'score_checked': list(sim.score(game.seen_global)),
    }
    save_json(output_path, output)
    return game, actions, report


def make_parser(settings: Settings | None = None):
    settings = settings or Settings()
    p = argparse.ArgumentParser(prog='python -m hexudon',
        description='HEXUDON offline optimizer and official API match runner (.env supported)')
    p.add_argument('--env-file', help='dotenv file (default: .env in the project root)')
    sub = p.add_subparsers(dest='cmd', required=True)

    def optimizer_options(q):
        q.add_argument('--trials',type=int,default=settings.trials, help='hub candidate layouts')
        q.add_argument('--seconds',type=float,default=settings.seconds,help='approx. search budget')
        q.add_argument('--seed',type=int,default=settings.seed)

    def connection_options(q):
        q.add_argument('--base-url',default=settings.base_url)
        q.add_argument('--game-id',default=settings.game_id)
        q.add_argument('--team-id',default=settings.team_id)
        q.add_argument('--mode',choices=['practice','active'],default=settings.mode)

    s = sub.add_parser('solve',help='solve one normalized day; no HTTP')
    s.add_argument('--input',required=True)
    s.add_argument('--output',default='plan.json')
    optimizer_options(s)

    r = sub.add_parser('roles',help='select agent roles from normalized config')
    r.add_argument('--input',required=True)
    r.add_argument('--output',default='roles_selected.json')
    optimizer_options(r)

    c = sub.add_parser('rollout',help='simulate remaining days offline (traffic held constant)')
    c.add_argument('--input',required=True)
    c.add_argument('--output',default='rollout.json')
    optimizer_options(c)

    a = sub.add_parser('inspect-api',help='download and summarize live /openapi.json (GET only)')
    a.add_argument('--base-url',default=settings.base_url)
    a.add_argument('--output',default='openapi.json')

    f = sub.add_parser('fetch',help='fetch raw official config/day (GET only)')
    connection_options(f)
    f.add_argument('--endpoint',choices=['config','day','state','board','result'],default='config')
    f.add_argument('--query-field',default='game_id')
    f.add_argument('--output',default='raw_api.json')

    x = sub.add_parser('normalize-api',help='convert captured official JSON to the offline model')
    x.add_argument('--config',required=True)
    x.add_argument('--day',required=True)
    x.add_argument('--profile',help='optional legacy custom field mapping')
    x.add_argument('--history',help='JSON with server-confirmed seen_global for day 2+')
    x.add_argument('--output',default='normalized.json')

    v = sub.add_parser('play-api',help='prepare/submit one API cycle; .env supplies connection settings')
    connection_options(v)
    v.add_argument('--profile',help='optional legacy custom adapter; official format is the default')
    v.add_argument('--history',default=None,
                   help='JSON file with {"seen_global": [..]} if API omits match history')
    v.add_argument('--output',default=None,help='optional extra copy of the official payload')
    v.add_argument('--submit',action='store_true',
                   help='ACTUALLY send POST request; omitted by default')
    v.add_argument('--openapi-file',default=None,
                   help='local OpenAPI file to validate POST; otherwise fetch live schema')
    v.add_argument('--confirm-active',action='store_true',
                   help='mandatory guard when POSTing an Active match')
    optimizer_options(v)

    live = sub.add_parser('run-api',help='select roles and play successive days using .env settings')
    connection_options(live)
    live.add_argument('--submit',action='store_true',help='send roles/actions (otherwise dry run)')
    live.add_argument('--once',action='store_true',help='process one state update and exit')
    live.add_argument('--confirm-active',action='store_true',help='allow submissions to an Active match')
    live.add_argument('--openapi-file',help='use a captured OpenAPI schema instead of downloading it')
    live.add_argument('--poll-seconds',type=float,default=settings.poll_seconds)
    live.add_argument('--runtime-dir',default=settings.runtime_dir)
    live.add_argument('--agent-types',help='override agent types, e.g. 0,0,0,1')
    optimizer_options(live)

    ar = sub.add_parser('roles-api', help='build role JSON and optionally POST to API')
    ar.add_argument('--input',help='optional normalized pre-match JSON; otherwise fetch config')
    connection_options(ar)
    ar.add_argument('--profile',help='optional legacy custom adapter')
    ar.add_argument('--agent-types',help='override agent types, e.g. 0,0,0,1')
    ar.add_argument('--output',default='official_roles_dry_run.json')
    ar.add_argument('--submit',action='store_true')
    ar.add_argument('--confirm-active',action='store_true')
    ar.add_argument('--openapi-file',default=None)
    optimizer_options(ar)
    return p


def api_client(args, profile=None):
    settings = getattr(args, 'settings', None) or Settings.from_env()
    token = settings.token
    if not token:
        raise APIContractError('Set HEXUDON_TOKEN (or HEXUDON_API_KEY) in .env')
    profile = profile or {}
    return Client(args.base_url, token, timeout=settings.timeout,
                  auth_header=profile.get('auth_header', 'Authorization'),
                  auth_scheme=profile.get('auth_scheme', 'Bearer'))


def live_settings(args):
    settings = getattr(args, 'settings', None) or Settings.from_env()
    return replace(settings, base_url=args.base_url, game_id=args.game_id,
                   team_id=args.team_id, mode=args.mode, seconds=args.seconds,
                   trials=args.trials, seed=args.seed,
                   poll_seconds=getattr(args, 'poll_seconds', settings.poll_seconds),
                   runtime_dir=getattr(args, 'runtime_dir', settings.runtime_dir),
                   agent_types=(parse_agent_types(args.agent_types)
                                if getattr(args, 'agent_types', None) is not None else settings.agent_types))


def run(args):
    if args.cmd in ('run-api', 'play-api') and not getattr(args, 'profile', None):
        runner = MatchRunner(live_settings(args), api_client(args), submit=args.submit,
                             once=args.cmd == 'play-api' or getattr(args, 'once', False),
                             confirm_active=args.confirm_active, openapi_file=args.openapi_file)
        phase = runner.run()
        if getattr(args, 'output', None) and phase in ('roles', 'planned', 'submitted'):
            source = (runner.directory / 'roles.payload.json' if phase == 'roles'
                      else sorted(runner.directory.glob('day-*.payload.json'))[-1])
            save_json(args.output, load_json(source))
        return
    if args.cmd == 'solve':
        game = normalize(load_json(args.input))
        _, _, report = solve(game,args,args.output)
        print('Validated neutral plan:',args.output)
        print('Score:',report['score'])
        return
    if args.cmd == 'roles':
        game = normalize(load_json(args.input))
        selected, report = select_roles(game,trials=min(3,args.trials),
                                        seed=args.seed,seconds=args.seconds)
        save_json(args.output, game_to_dict(selected))
        print('Selected roles:',report)
        print('Saved:',args.output)
        return
    if args.cmd == 'rollout':
        game = normalize(load_json(args.input))
        if any(a.role == 'unknown' for a in game.agents):
            game, report = select_roles(game, trials=2, seconds=args.seconds)
            print('Roles:',report['selected_roles'])
        results = []
        previous = set(game.seen_global)
        total_daily_types = total_servings = 0
        for day in range(game.day, game.days+1):
            actions, report = plan_day(game, trials=args.trials,
                                       seconds=args.seconds, seed=args.seed+day)
            sim = simulate(game, actions)
            results.append(report)
            total_daily_types += len(sim.day_types)
            total_servings += sim.servings
            projected_roads = dict(game.road_conditions)
            for cell, kind in enumerate(game.terrain):
                if kind == 'road' and cell not in projected_roads:
                    projected_roads[cell] = 'smooth'
            game = game.clone(agents=sim.agents, day=min(day+1,game.days),
                              road_conditions=projected_roads,
                              seen_global=sim.global_types,
                              collected_day_types=set())
        out = {'warning': 'Offline projection only: opposition-driven future '
                          'traffic is NOT modeled. Do not treat as actual future scores.',
               'new_match_types': len(game.seen_global - previous),
               'sum_daily_types': total_daily_types,
               'total_servings': total_servings,
               'daily_reports': results}
        save_json(args.output,out)
        print('Offline multi-day projection:', {k:out[k] for k in ('new_match_types','sum_daily_types','total_servings')})
        return
    if args.cmd == 'inspect-api':
        settings = getattr(args, 'settings', None) or Settings.from_env()
        c = Client(args.base_url,settings.token,timeout=settings.timeout)
        spec = c.openapi()
        save_json(args.output,spec)
        details = schema_endpoint_details(spec)
        print(json.dumps(details,ensure_ascii=False,indent=2)[:9000])
        print('Full OpenAPI saved:',args.output)
        return
    if args.cmd == 'fetch':
        from .api import CONFIG, DAY, STATE, RESULT
        client = api_client(args)
        gid = effective_game_id(args.game_id, args.team_id, args.mode)
        endpoints = {'config':CONFIG, 'day':DAY, 'state':STATE,
                     'board':'/api/game/board', 'result':RESULT}
        result = client.request('GET',endpoints[args.endpoint],
                                params={args.query_field:gid})
        save_json(args.output,result)
        print('Saved raw API response to',args.output)
        return
    if args.cmd == 'normalize-api':
        if args.profile:
            profile = load_json(args.profile)
            game = normalize_wire(load_json(args.config),load_json(args.day), profile)
        else:
            seen = set(map(str, load_json(args.history)['seen_global'])) if args.history else None
            game = normalize_official(load_json(args.config),load_json(args.day),seen_global=seen)
        save_json(args.output,game_to_dict(game))
        print('Normalized organizer response:',args.output)
        return
    if args.cmd == 'play-api':
        if not args.output:
            args.output = 'official_plan_dry_run.json'
        profile = load_profile(args.profile)
        client = api_client(args,profile)
        from .api import CONFIG, DAY
        config = client.request('GET', CONFIG, params=game_query(profile,'config',
                                                 args.game_id,args.team_id,args.mode))
        day_data = client.request('GET', DAY, params=game_query(profile,'day',
                                                 args.game_id,args.team_id,args.mode))
        history = (load_json(args.history).get('seen_global') if args.history else None)
        game = normalize_wire(config,day_data,profile,seen_global=history)
        if any(a.role=='unknown' for a in game.agents):
            raise APIContractError('roles unset in API day response; register team roles first')
        neutral_path = str(Path(args.output).with_suffix('.neutral.json'))
        _, commands, report = solve(game,args,neutral_path)
        body = serialize_plan(game,commands,report,args.game_id,args.team_id,profile)
        save_json(args.output,body)
        print('Prepared official-format payload from VERIFIED profile:',args.output)
        print('Local validation:',report['score'])
        if args.submit:
            if args.mode=='active' and not args.confirm_active:
                raise APIContractError('official match: supply --confirm-active before POST')
            endpoint = ACTIVE_ACTIONS if args.mode=='active' else PRACTICE_ACTIONS
            spec = (load_json(args.openapi_file) if args.openapi_file
                    else client.openapi())
            validate_post_body(spec,endpoint,body)
            print('POST payload passes OpenAPI schema validation.')
            response = client.request('POST',endpoint,body=body)
            print('Server response:',json.dumps(response,ensure_ascii=False)[:3000])
            print('Check server validation before updating your seen_global history.')
        else:
            print('DRY RUN: nothing was POSTed. Use --submit only after checking payload.')
        return
    if args.cmd == 'roles-api':
        if not args.profile:
            settings = live_settings(args)
            gid = effective_game_id(args.game_id, args.team_id, args.mode)
            if args.submit and args.mode == 'active' and not args.confirm_active:
                raise APIContractError('Active submissions require --confirm-active')
            client = api_client(args)
            if args.input:
                game = normalize(load_json(args.input))
                if settings.agent_types is not None:
                    if len(settings.agent_types) != len(game.agents):
                        raise APIContractError('Agent type count must equal agent count')
                    game = game.clone(agents=[replace(a, role='patrol' if kind == 0 else 'refuel')
                                             for a,kind in zip(game.agents,settings.agent_types)])
                elif any(a.role == 'unknown' for a in game.agents):
                    game, _ = select_roles(game, trials=min(3,args.trials),
                                           seconds=args.seconds,seed=args.seed)
                body = official_roles(game,gid)
            else:
                from .api import CONFIG
                config = client.request('GET',CONFIG,params={'game_id':gid})
                types, reason = choose_roles(config,settings)
                body = {'game_id':gid,'types':types}
                print('Role selection:',reason)
            spec = load_json(args.openapi_file) if args.openapi_file else client.openapi()
            validate_post_body(spec,ROLES,body)
            save_json(args.output,body)
            print('Prepared official roles payload:',args.output)
            if args.submit:
                response = client.request('POST',ROLES,body=body)
                check_acknowledgement(response)
                print('Agent types accepted by the server.')
            else:
                print('DRY RUN: nothing was POSTed.')
            return
        if not args.input:
            raise APIContractError('Legacy profile roles-api requires --input')
        profile = load_profile(args.profile)
        game = normalize(load_json(args.input))
        if any(a.role=='unknown' for a in game.agents):
            game, info = select_roles(game,trials=min(3,args.trials),
                                      seconds=args.seconds,seed=args.seed)
        body = serialize_roles(game,args.game_id,args.team_id,profile)
        save_json(args.output,body)
        print('Prepared roles payload:',args.output)
        print({a.id:a.role for a in game.agents})
        if args.submit:
            client = api_client(args,profile)
            spec = (load_json(args.openapi_file) if args.openapi_file
                    else client.openapi())
            validate_post_body(spec,ROLES,body)
            print('Roles payload passes OpenAPI schema validation.')
            response = client.request('POST',ROLES,body=body)
            print('Server response:',json.dumps(response,ensure_ascii=False)[:2000])
        else:
            print('DRY RUN: no role was registered on server.')
        return
    raise ValueError('unsupported subcommand')


def main(argv=None):
    # Keep Vietnamese report labels readable in Windows terminals and redirected logs.
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, 'reconfigure'):
            stream.reconfigure(encoding='utf-8')
    try:
        bootstrap = argparse.ArgumentParser(add_help=False)
        bootstrap.add_argument('--env-file')
        early, remaining = bootstrap.parse_known_args(argv)
        load_environment(early.env_file)
        settings = Settings.from_env()
        parser = make_parser(settings)
        args = parser.parse_args(remaining)
        args.settings = settings
        run(args)
    except (ValueError, APIContractError, OSError, KeyError) as e:
        print(f'ERROR: {e}',file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print('Stopped. Runtime state was preserved.',file=sys.stderr)
        return 130
    return 0


if __name__=='__main__':
    raise SystemExit(main())

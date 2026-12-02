from pathlib import Path
from tempfile import TemporaryDirectory
import argparse
import json
import os
import sys

from .domain import FiringOperator, InputError
from .engine import FiringDesk, fixture_at, sample_actor
from .kiln_order.demo import run_kiln_demo


SAMPLE = 'sample_data/glaze_specs.json'
KILN_SAMPLE = 'sample_data/kiln_orders_demo.json'


def read(path):
    if path == '-':
        return json.load(sys.stdin)
    return json.loads(Path(path).read_text(encoding='utf-8'))


def human_demo(sample):
    actor = sample_actor(sample)
    with TemporaryDirectory() as scratch:
        runtime = FiringDesk(Path(scratch)/'demonstration.sqlite', lambda:sample['clock'])
        startup = runtime.seed(sample)
        normal = runtime.decide(sample['request'], actor)
        preflight = runtime.diagnostics(sample['request'], actor)
        update = runtime.publish(sample['incident'])
        degraded = runtime.decide(sample['request'],actor)
        restored = runtime.rollback({'expected_cursor':update['cursor'], 'effective':sample['clock'],
                                     'generation':startup['generation']})
        resumed = runtime.decide(sample['request'],actor)
        return {'normal':normal,'diagnostics':preflight,'update':update,'degraded':degraded,
                'restored':restored,'resumed':resumed}


def options():
    cli = argparse.ArgumentParser(description='陶艺窑炉釉料跨语检索')
    cli.add_argument('--db', default=os.environ.get('DECISION_DB','state/decisions.sqlite'))
    cli.add_argument('--actor',default='operator',help='audit identity of the local operator')
    cli.add_argument('--role', action='append',default=[],help='repeat to supply authenticated roles')
    action = cli.add_subparsers(dest='command',required=True)
    for command in ('seed','demo'):
        action.add_parser(command).add_argument('--sample',default=SAMPLE)
    kiln_demo = action.add_parser('kiln-demo', help='run the same-kiln order narrative demo')
    kiln_demo.add_argument('--sample',default=KILN_SAMPLE)
    for command in ('substitute','inspect','batch','publish','rollback','kiln-order'):
        action.add_parser(command).add_argument('input',help='JSON file or - for standard input')
    action.add_parser('versions')
    return cli


def execute(args):
    if args.command=='demo':
        return human_demo(fixture_at(args.sample))
    if args.command=='kiln-demo':
        return run_kiln_demo(args.sample)
    engine = FiringDesk(args.db)
    actor = FiringOperator(args.actor,frozenset(args.role),True)
    if args.command == 'seed':
        return engine.seed(fixture_at(args.sample))
    if args.command == 'versions':
        return engine.store.timeline()
    body = read(args.input)
    paths = {'substitute':lambda:engine.decide(body,actor),'inspect':lambda:engine.diagnostics(body,actor),
             'batch':lambda:engine.batch(body,actor),'publish':lambda:engine.publish(body),
             'rollback':lambda:engine.rollback(body),
             'kiln-order':lambda:engine.issue_kiln_order(body,actor)}
    return paths[args.command]()


def main():
    try:
        result = execute(options().parse_args())
    except (InputError, OSError, json.JSONDecodeError) as exc:
        print(json.dumps({'error':str(exc)},ensure_ascii=False),file=sys.stderr)
        return 2
    print(json.dumps(result,ensure_ascii=False,indent=2,allow_nan=False))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())

"""Run `python3 -m repair_comparison --help` for implemented commands."""
import argparse
import json
from pathlib import Path
import sys


def main():
    parser=argparse.ArgumentParser(description=__doc__);sub=parser.add_subparsers(dest='command',required=True)
    p=sub.add_parser('prepare');p.add_argument('--case',required=True);p.add_argument('--output',required=True);p.add_argument('--seed',required=True)
    p=sub.add_parser('generate')
    for name in ('case','protocol','provider','output','boundary-report','evaluation-manifest'):p.add_argument('--'+name,required=True)
    p.add_argument('--condition',choices=['B0','B1','B2','P'],required=True);p.add_argument('--repetition',type=int,default=1)
    p=sub.add_parser('select');p.add_argument('--run',required=True);p.add_argument('--output',required=True)
    p=sub.add_parser('evaluate');p.add_argument('--manifest',required=True);p.add_argument('--closure',required=True);p.add_argument('--output',required=True)
    p=sub.add_parser('validate-controls');p.add_argument('--manifest',required=True);p.add_argument('--controls',required=True);p.add_argument('--output',required=True)
    p=sub.add_parser('report');p.add_argument('--batch',required=True)
    p=sub.add_parser('bundle');p.add_argument('--batch',required=True);p.add_argument('--output')
    p=sub.add_parser('verify-bundle',aliases=['verify_bundle']);p.add_argument('--bundle',required=True);p.add_argument('--report')
    p=sub.add_parser('replay');p.add_argument('--run',required=True);p.add_argument('--case',required=True);p.add_argument('--output',required=True);p.add_argument('--max-processes',required=True,type=int);p.add_argument('--boundary-report',required=True)
    p=sub.add_parser('run');p.add_argument('--study',required=True);p.add_argument('--output',required=True)
    p=sub.add_parser('preflight');p.add_argument('--output',required=True);p.add_argument('--python',default=sys.executable)
    args=parser.parse_args()
    from . import runner
    if args.command=='prepare': result=runner.prepare(runner.read(args.case),args.output,args.seed)
    elif args.command=='generate': result=runner.generate_stage(args.case,args.protocol,args.provider,args.output,condition=args.condition,repetition=args.repetition,boundary_path=args.boundary_report,evaluation_manifest=args.evaluation_manifest)
    elif args.command=='select': result=runner.select(args.run,args.output)
    elif args.command=='evaluate':
        from .evaluation import evaluate
        result=evaluate(args.manifest,args.closure,args.output)
    elif args.command=='validate-controls':
        from .evaluation import validate_controls
        result=validate_controls(args.manifest,args.controls,args.output)
    elif args.command=='report':
        from .reporting import generate_report
        result=generate_report(args.batch)
    elif args.command=='bundle':
        from .bundle import export_bundle
        result=export_bundle(args.batch,args.output)
    elif args.command in ('verify-bundle','verify_bundle'):
        from .bundle import verify_bundle
        result=verify_bundle(args.bundle,report_path=args.report)
    elif args.command=='replay':result=runner.replay(args.run,args.case,args.output,max_processes=args.max_processes,boundary_path=args.boundary_report)
    elif args.command=='preflight':
        from .isolation import verify_boundary
        result=verify_boundary(args.output,args.python)
    else:result=runner.run(args.study,args.output)
    # Avoid flooding the console with code snapshots or model prompts.
    print(json.dumps({k:v for k,v in result.items() if k in ('issue_id','eligible','status','run_id','integrity_passed','scientifically_complete','path','sha256','errors','blockers','exit_status','verified','controls_valid','scenario_controls_valid','scenario_count','processes_executed','max_processes','candidate_execution')},indent=2))
    if args.command=='validate-controls' and result.get('controls_valid') is False: return 1
    if result.get('integrity_passed') is False or result.get('verified') is False: return 1
    return 0


if __name__=='__main__':
    try: raise SystemExit(main())
    except (ValueError,OSError,RuntimeError) as error:
        print(type(error).__name__+': '+str(error),file=sys.stderr);raise SystemExit(2)

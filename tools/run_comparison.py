"""Prepare the curated SymPy case and run B0, recorded replay, or new generation."""

import argparse
import json
import os
from pathlib import Path, PurePosixPath
import subprocess
import sys
import tarfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from repair_comparison import runner
from repair_comparison.engine import generate
from repair_comparison.execution import build_support_manifest
from repair_comparison.isolation import verify_boundary
from repair_pipeline.common import file_digest, read_json, tree_files, write_json
from tools.verify_recorded import verify_recorded


PROTOCOL = ROOT / 'configs/development-protocol.json'
RECORDED = ROOT / 'artifact/recorded'
GENERATED_CONDITIONS = ('B1', 'B2', 'P')


def extract_source(archive, destination):
    with tarfile.open(archive, 'r:gz') as source:
        members = source.getmembers()
        paths = [PurePosixPath(member.name) for member in members]
        if any(not path.parts or path.is_absolute() or '..' in path.parts for path in paths):
            raise ValueError('Unsafe source archive path')
        if len(set(paths)) != len(paths) or any(not (m.isfile() or m.isdir()) for m in members):
            raise ValueError('Unexpected source archive member')
        roots = {path.parts[0] for path in paths}
        if len(roots) != 1:
            raise ValueError('Source archive must contain one checkout')
        destination.mkdir()
        source.extractall(destination, members=members)
    return destination / roots.pop()


def setup(workspace, python):
    # Keep the venv executable's path when it is a symlink to the base Python.
    python = python.expanduser().absolute()
    version_check = subprocess.run(
        [str(python), '-c', 'import sys, mpmath; print(sys.version_info[:2], mpmath.__version__)'],
        capture_output=True, text=True, timeout=15,
    )
    if version_check.returncode or version_check.stdout.strip() != '(3, 9) 1.3.0':
        raise ValueError('Setup requires Python 3.9 with mpmath==1.3.0')

    case = read_json(ROOT / 'configs/sympy-curated.json')
    vendor = ROOT / 'vendor'
    manifest = read_json(vendor / 'manifest.json')
    for name, expected in manifest.items():
        file = vendor / name
        if file.stat().st_size != expected['bytes'] or file_digest(file) != expected['sha256']:
            raise ValueError(f'Vendored input changed: {name}')

    workspace.mkdir(parents=True, exist_ok=False)
    boundary_dir = workspace / 'boundary'
    if not verify_boundary(boundary_dir, python)['verified']:
        raise ValueError(f'macOS sandbox preflight failed. See {boundary_dir / "result.json"}')

    archive = vendor / case['archive']['path']
    case['archive']['path'] = str(archive)
    case['base_dir'] = str(extract_source(archive, workspace / 'source'))
    case['python'] = str(python)
    for candidate in case['candidates']:
        candidate['patch'] = str(vendor / candidate['patch'])
    support = build_support_manifest()
    case['execution_support'] = support
    case['public_support_documents'] = [{
        'source_id': support['source_id'],
        'path': support['documentation_path'],
        'sha256': support['documentation_sha256'],
    }]
    prepared = runner.prepare(case, workspace / 'prepared', case['order_seed'])
    if not prepared['eligible']:
        raise ValueError(f'Visible tests did not establish eligibility. See {workspace / "prepared/eligibility"}')
    return {'eligible': True, 'issue_id': prepared['issue_id'],
            'visible_tests': len(prepared['selection_visible_collection']), 'workspace': str(workspace)}


def run_baseline(case, output):
    for version, checkout in case['checkouts'].items():
        if tree_files(checkout) != case['source_snapshots'][version]:
            raise ValueError(f'Pinned source changed: {version}')
    generate(case, read_json(PROTOCOL), 'B0', 1, None, None, output)
    selection = runner.select(output, output / 'selection.json')
    return {'recommendation': selection['recommendation'], 'status': selection['status']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument('--workspace', type=Path, default=ROOT / 'work/curated')
    commands = parser.add_subparsers(dest='command', required=True)
    setup_command = commands.add_parser('setup', parents=[common], help='Prepare the case and run visible tests')
    setup_command.add_argument('--python', type=Path, required=True)
    for command in ('run', 'replay', 'generate'):
        subparser = commands.add_parser(command, parents=[common])
        choices = ('B0',) if command == 'run' else (*GENERATED_CONDITIONS, 'all')
        subparser.add_argument('--condition', choices=choices, required=True)
        subparser.add_argument('--output', type=Path, required=True)
        if command == 'generate':
            subparser.add_argument('--allow-model-calls', action='store_true', required=True)
            subparser.add_argument('--codex', required=True, type=Path)
            subparser.add_argument('--codex-home', type=Path, default=Path(os.environ.get('CODEX_HOME', Path.home() / '.codex')))
            subparser.add_argument('--evaluation-manifest', type=Path, required=True)
    args = parser.parse_args()
    workspace = args.workspace.expanduser().resolve()

    if args.command == 'setup':
        print(json.dumps(setup(workspace, args.python), indent=2))
        return 0

    case_path = workspace / 'prepared/prepared_case.json'
    boundary = workspace / 'boundary/result.json'
    if not case_path.is_file() or not boundary.is_file():
        raise ValueError('Run setup successfully before using this command')
    case = read_json(case_path)
    if not case['eligible'] or not read_json(boundary)['verified']:
        raise ValueError('Setup did not establish eligibility and isolation')
    output = args.output.expanduser().resolve()
    if output.exists():
        raise ValueError(f'Choose a new output directory: {output}')
    if args.command == 'run':
        print(json.dumps(run_baseline(case, output), indent=2))
        return 0

    if args.command == 'replay':
        verification = verify_recorded(RECORDED)
        if not verification['passed']:
            raise ValueError(f'Recorded evidence failed verification: {verification["errors"]}')
        replay_runs = read_json(RECORDED / 'index.json')['replay_runs']
    else:
        protocol = read_json(PROTOCOL)
        provider_path = output.with_name(output.name + '-provider.json')
        write_json(provider_path, {
            'cli': str(args.codex.expanduser().resolve()),
            'codex_home': str(args.codex_home.expanduser().resolve()),
            'model': protocol['model'],
            'reasoning_effort': protocol['reasoning_effort'],
        })

    conditions = GENERATED_CONDITIONS if args.condition == 'all' else (args.condition,)
    reports = {}
    for condition in conditions:
        destination = output / condition if args.condition == 'all' else output
        if args.command == 'replay':
            reports[condition] = runner.replay(
                RECORDED / replay_runs[condition], case_path, destination,
                max_processes=60, boundary_path=boundary,
            )
            continue

        run = runner.generate_stage(
            case_path, PROTOCOL, provider_path, destination, condition=condition,
            repetition=1, boundary_path=boundary,
            evaluation_manifest=args.evaluation_manifest.expanduser().resolve(),
        )
        selected = runner.select(destination, destination / 'selection.json')
        reports[condition] = {'status': run['status'], 'recommendation': selected['recommendation'],
                              'usage_complete': run['usage']['usage_complete']}
        if not run['usage']['usage_complete']:
            break
    print(json.dumps(reports, indent=2))
    return 0 if len(reports) == len(conditions) and all(
        report['status'] == 'complete' for report in reports.values()
    ) else 1


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except (OSError, RuntimeError, ValueError, subprocess.SubprocessError) as error:
        raise SystemExit(str(error)) from error

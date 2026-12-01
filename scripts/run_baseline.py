"""Run a frozen native available-test suite, with durable raw output and timeouts."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import signal
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]
EXP = ROOT / 'experiments/001-feasibility'
PYTHON = ROOT / '.venv-sympy/bin/python'


def dump(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2) + '\n')


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def parse_summary(raw):
    """Parse SymPy's final summary without confusing expected failures/passes."""
    found = 'tests finished:' in raw
    summary = raw.rsplit('tests finished:', 1)[-1] if found else ''
    patterns = {'passed': r'(\d+) passed', 'failed': r'(\d+) failed',
                'skipped': r'(\d+) skipped', 'exceptions': r'(\d+) exceptions',
                'xfailed': r'(\d+) expected to fail(?! but passed)',
                'xpassed': r'(\d+) expected to fail but passed'}
    return {'summary_found': found, **{name: int(match.group(1)) if (match := re.search(pattern, summary)) else 0
                                      for name, pattern in patterns.items()}}


def run(case, label, checkout, protocol, attempt):
    output = EXP / 'artifacts' / case['instance_id'] / attempt
    output.mkdir(parents=True, exist_ok=True)
    result_path = output / f'{label}.json'
    if result_path.exists():
        raise RuntimeError(f'Result already exists; choose an explicit new run rather than overwrite: {result_path}')
    base = ROOT / case['base_checkout']
    for rel, digest in protocol['test_hashes'].items():
        if sha(checkout / rel) != digest:
            raise RuntimeError(f'Test changed: {label}/{rel}')
    command = [str(PYTHON), 'bin/test', '--no-colors', '--no-subprocess', '--seed', '1729', *protocol['suites']]
    env = dict(os.environ, PYTHONHASHSEED='0', PYTHONNOUSERSITE='1', SYMPY_GROUND_TYPES='python', PYTHONDONTWRITEBYTECODE='1')
    start = time.monotonic()
    log = output / f'{label}.txt'
    with log.open('w') as f:
        p = subprocess.Popen(command, cwd=checkout, stdout=f, stderr=subprocess.STDOUT, env=env, start_new_session=True)
        try:
            returncode = p.wait(timeout=120)
            timed_out = False
        except subprocess.TimeoutExpired:
            os.killpg(p.pid, signal.SIGKILL)
            returncode = p.wait()
            timed_out = True
    raw = log.read_text()
    counts = parse_summary(raw)
    result = {'case_id': case['instance_id'], 'label': label, 'command': command, 'cwd': str(checkout),
              'elapsed_seconds': round(time.monotonic() - start, 3), 'returncode': returncode,
              'timed_out': timed_out, **counts,
              'eligible_suite_pass': returncode == 0 and counts['passed'] > 0 and counts['summary_found'] and not timed_out,
              'protocol_sha256': sha(output / 'protocol.json'), 'output_sha256': sha(log),
              'environment': {k: env[k] for k in ['PYTHONHASHSEED','PYTHONNOUSERSITE','SYMPY_GROUND_TYPES']}}
    dump(result_path, result)
    print(json.dumps(result), flush=True)
    return result


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('case_id')
    ap.add_argument('--attempt', default='module-files-v2')
    args = ap.parse_args()
    manifest = json.loads((EXP / 'screening.json').read_text())
    case = next(c for c in manifest if c['instance_id'] == args.case_id)
    base = ROOT / case['base_checkout']
    # v2: exact pre-existing test files named for changed library modules.
    # Chosen after base-only compatibility failure, before any candidate test runs.
    suites = sorted({str(Path(p).parent / 'tests' / ('test_' + Path(p).name))
                     for c in case['candidates'] for p in c['changed_paths'] if p.startswith('sympy/')
                     and (base / Path(p).parent / 'tests' / ('test_' + Path(p).name)).is_file()})
    if not suites:
        raise RuntimeError('No discoverable suite; do not count as passing')
    hashes = {suite: sha(base / suite) for suite in suites}
    protocol = {'case_id': case['instance_id'], 'base_commit': case['base_commit'], 'suites': suites,
                'scope': 'pre-existing changed-module test files, not full repository suite',
                'test_hashes': hashes, 'seed': 1729, 'timeout_seconds': 120,
                'runner_sha256': sha(Path(__file__)), 'platform': platform.platform(),
                'candidate_order': [c['candidate_id'] for c in case['candidates']],
                'environment': subprocess.check_output([str(PYTHON), '-m', 'pip', 'freeze'], text=True).splitlines(),
                'python': subprocess.check_output([str(PYTHON), '--version'], text=True).strip()}
    protocol_file = EXP / 'artifacts' / args.case_id / args.attempt / 'protocol.json'
    if protocol_file.exists():
        raise RuntimeError('Protocol already exists; use recorded run or an explicitly separate experiment')
    dump(protocol_file, protocol)
    base_result = run(case, 'base', base, protocol, args.attempt)
    if not base_result['eligible_suite_pass']:
        case.update(status='environment_or_base_suite_failure', reason='base_does_not_pass_frozen_suite')
    else:
        results = [run(case, c['candidate_id'], ROOT / c['checkout'], protocol, args.attempt) for c in case['candidates']]
        if all(r['eligible_suite_pass'] for r in results):
            case.update(status='eligible_native', reason=None, baseline_selection=case['candidates'][0]['candidate_id'])
        elif any(r['timed_out'] or r['exceptions'] or not r['summary_found'] for r in results):
            case.update(status='candidate_execution_error', reason='inconclusive_infrastructure_or_candidate_exception_requires_review')
        else:
            case.update(status='excluded', reason='fewer_than_two_candidates_pass_frozen_suite')
    case['baseline_attempt'] = args.attempt
    dump(EXP / 'screening.json', manifest)


if __name__ == '__main__':
    main()

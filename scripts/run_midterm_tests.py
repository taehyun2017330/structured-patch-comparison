"""Run reviewed frozen Requests assertions, then lock deterministic selections.

No model generation or reserved evaluation is performed here. Review must be
complete before invocation; each assertion runs in a fresh offline process.
"""
import argparse
import ast
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import signal
import subprocess
import tarfile
import tempfile
import time

try:
    from .selection import IncompleteSelectionError, select_candidate
except ImportError:
    from selection import IncompleteSelectionError, select_candidate

ROOT = Path(__file__).resolve().parents[1]
EXP = ROOT / 'experiments/004-midterm-pilot'
PYTHON = ROOT / '.venv-midterm-requests/bin/python'
ARMS = ('ordinary', 'difference')
WRAPPER = r'''
import inspect, json, runpy, socket, sys, traceback
def blocked(*args, **kwargs):
    raise RuntimeError("OFFLINE_NETWORK_BLOCKED")
socket.create_connection = blocked
socket.getaddrinfo = blocked
for name in ("connect", "connect_ex", "sendto", "sendmsg", "bind", "listen", "accept"):
    if hasattr(socket.socket, name):
        setattr(socket.socket, name, blocked)
try:
    namespace = runpy.run_path(sys.argv[1], run_name="reviewed_generated_test")
    function = namespace[sys.argv[2]]
    if not inspect.isfunction(function) or inspect.signature(function).parameters:
        raise TypeError("Reviewed function is not a plain zero-argument function")
    function()
    result = {"status": "pass"}
except AssertionError:
    traceback.print_exc()
    result = {"status": "fail", "kind": "assertion"}
except Exception as exc:
    traceback.print_exc()
    result = {"status": "error", "kind": type(exc).__name__, "message": str(exc)}
print("MIDTERM_ASSERTION_RESULT=" + json.dumps(result))
'''


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def write_new(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x') as handle:
        json.dump(value, handle, indent=2)
        handle.write('\n')


def relative(path):
    try:
        return str(Path(path).relative_to(ROOT))
    except ValueError:
        return str(path)


def frozen_path(value):
    path = ROOT / value
    if path.is_symlink() or not path.is_file() or not path.resolve().is_relative_to(ROOT):
        raise RuntimeError('Unsafe/missing frozen input: ' + str(value))
    return path


def verify_hashes(mapping):
    if not isinstance(mapping, dict) or not mapping:
        raise RuntimeError('Missing frozen file hashes')
    for name, digest in mapping.items():
        if sha(frozen_path(name)) != digest:
            raise RuntimeError('Frozen file changed: ' + name)


def source_hashes(checkout):
    package = checkout / 'requests'
    paths = sorted(package.rglob('*.py'))
    if not paths or any(path.is_symlink() for path in paths):
        raise RuntimeError('Missing/unsafe Requests source tree')
    return {str(path.relative_to(checkout)): sha(path) for path in paths}


def verify_checkouts(case):
    """Verify base source against its archive and each candidate against its patch."""
    base = ROOT / case['base_checkout']
    archive = frozen_path(case['archive']['path'])
    if sha(archive) != case['archive']['sha256']:
        raise RuntimeError('Original archive changed')
    base_hashes = source_hashes(base)
    archive_hashes = {}
    prefix = 'requests-' + case['base_commit'] + '/'
    with tarfile.open(archive) as handle:
        for member in handle.getmembers():
            if member.name.startswith(prefix + 'requests/') and member.name.endswith('.py'):
                if not member.isfile():
                    raise RuntimeError('Non-file source archive entry')
                archive_hashes[member.name[len(prefix):]] = hashlib.sha256(handle.extractfile(member).read()).hexdigest()
    if archive_hashes != base_hashes:
        raise RuntimeError('Original checkout differs from pinned archive')
    snapshots = {'base': base_hashes}
    for candidate in case['candidates']:
        patch = frozen_path(candidate['path'])
        if sha(patch) != candidate['sha256']:
            raise RuntimeError('Candidate patch changed')
        with tempfile.TemporaryDirectory(prefix='midterm-source-check-') as temporary:
            expected = Path(temporary)
            shutil.copytree(base / 'requests', expected / 'requests')
            result = subprocess.run(['git', 'apply', str(patch)], cwd=expected, capture_output=True, text=True)
            if result.returncode:
                raise RuntimeError('Frozen candidate cannot be reconstructed')
            expected_hashes = source_hashes(expected)
        current = source_hashes(ROOT / candidate['checkout'])
        if current != expected_hashes:
            raise RuntimeError('Candidate checkout differs from frozen patch')
        snapshots[candidate['candidate_id']] = current
    return snapshots


def kill_group(process):
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    process.wait()


def run_artifact(artifact, function, checkout, output, timeout=120, context=None):
    artifact, checkout, output = map(lambda p: Path(p).absolute(), (artifact, checkout, output))
    if output.with_suffix('.json').exists() or output.with_suffix('.txt').exists():
        raise RuntimeError('Refusing to overwrite assertion evidence: ' + str(output))
    output.parent.mkdir(parents=True, exist_ok=True)
    before_hash = sha(artifact)
    command = [str(PYTHON), '-c', WRAPPER, str(artifact), function]
    env = dict(os.environ, PYTHONPATH=str(checkout), PYTHONNOUSERSITE='1',
               PYTHONHASHSEED='0', PYTHONDONTWRITEBYTECODE='1', PYTEST_DISABLE_PLUGIN_AUTOLOAD='1')
    started = time.monotonic()
    timed_out = interrupted = False
    with output.with_suffix('.txt').open('x') as log:
        process = subprocess.Popen(command, cwd=checkout, env=env, stdout=log,
                                   stderr=subprocess.STDOUT, start_new_session=True)
        try:
            returncode = process.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            timed_out = True
            kill_group(process)
            returncode = process.returncode
        except BaseException:
            interrupted = True
            kill_group(process)
            returncode = process.returncode
        finally:
            # Also remove descendants that outlive an otherwise completed test.
            kill_group(process)
    records = []
    with output.with_suffix('.txt').open() as handle:
        for line in handle:
            if line.startswith('MIDTERM_ASSERTION_RESULT='):
                try:
                    records.append(json.loads(line.split('=', 1)[1]))
                except ValueError:
                    records.append({})
    if interrupted:
        result = {'status': 'error', 'kind': 'interrupted'}
    elif timed_out:
        result = {'status': 'error', 'kind': 'timeout'}
    elif returncode:
        result = {'status': 'error', 'kind': 'process_exit'}
    elif len(records) != 1 or records[0].get('status') not in ('pass', 'fail', 'error'):
        result = {'status': 'error', 'kind': 'missing_or_invalid_result'}
    else:
        result = records[0]
    if sha(artifact) != before_hash:
        result = {'status': 'error', 'kind': 'artifact_changed_during_execution'}
    record = {'artifact': relative(artifact), 'artifact_sha256': before_hash,
              'checkout': relative(checkout), 'function': function, 'command': command,
              'pid': process.pid, 'elapsed_seconds': round(time.monotonic() - started, 3),
              'returncode': returncode, 'timeout': timed_out, 'interrupted': interrupted,
              'result': result, 'output_sha256': sha(output.with_suffix('.txt')),
              'wrapper_sha256': hashlib.sha256(WRAPPER.encode()).hexdigest(),
              'context': context or {}}
    write_new(output.with_suffix('.json'), record)
    if interrupted:
        raise KeyboardInterrupt('Assertion interrupted; evidence saved and process group terminated')
    return record


def reviewed_functions(review, artifacts):
    by_arm = {}
    for arm in ARMS:
        tree = ast.parse(artifacts[arm].read_text())
        functions = [node for node in tree.body if isinstance(node, ast.FunctionDef)]
        if len(functions) > 4 or len({node.name for node in functions}) != len(functions):
            raise RuntimeError('Invalid number/uniqueness of generated functions')
        for node in functions:
            args = node.args
            if not node.name.startswith('test_') or args.posonlyargs or args.args or args.kwonlyargs or args.vararg or args.kwarg or node.decorator_list:
                raise RuntimeError('Generated tests must be plain top-level zero-argument functions')
        items = [item for item in review['tests'] if item['arm'] == arm]
        if {item['function'] for item in items} != {node.name for node in functions} or len(items) != len(functions):
            raise RuntimeError('Review does not cover each generated function exactly once')
        for item in items:
            validity = item['validity']
            if validity.get('status') not in ('valid', 'invalid', 'abstain') or not str(validity.get('reason', '')).strip() or item.get('independent_of_outcomes') is not True:
                raise RuntimeError('Missing outcome-independent validity decision')
        by_arm[arm] = items
    if any(item['arm'] not in ARMS for item in review['tests']):
        raise RuntimeError('Unknown review arm')
    return by_arm


def stable(records):
    states = [record['result']['status'] for record in records]
    return states[0] if len(states) == 2 and states[0] == states[1] and states[0] in ('pass', 'fail') else 'error'


def model_metadata(generation, arm):
    paths = [generation / arm / stage / 'run/metadata.json' for stage in ('stage1', 'stage2')]
    metadata = []
    for path in paths:
        item = json.loads(path.read_text())
        metadata.append({key: item.get(key) for key in ('configured_model', 'reasoning_effort', 'elapsed_seconds', 'usage', 'valid_generation')})
        metadata[-1].update(path=relative(path), sha256=sha(path))
    usages = [usage for item in metadata for usage in item.get('usage', [])]
    tokens = None
    if usages and all(item.get('usage') for item in metadata):
        tokens = {key: sum(int(usage.get(key, 0)) for usage in usages)
                  for key in ('input_tokens', 'cached_input_tokens', 'output_tokens')}
        tokens['total_tokens'] = tokens['input_tokens'] + tokens['output_tokens']
    return metadata, tokens


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--case-id', choices=('psf__requests-5414', 'psf__requests-6028'), required=True)
    parser.add_argument('--review', required=True)
    args = parser.parse_args()
    if not json.loads((ROOT / 'RUN_STATUS.json').read_text()).get('experiments_enabled'):
        raise RuntimeError('Experiments disabled')
    generation = EXP / 'generation' / args.case_id
    freeze_path = generation / 'generation-freeze.json'
    freeze = json.loads(freeze_path.read_text())
    if freeze.get('case', freeze.get('case_id')) != args.case_id or freeze.get('final_assertions_executed') is not False:
        raise RuntimeError('Missing matching unexecuted generation freeze')
    generation_hashes = freeze.get('artifacts_sha256', freeze.get('files'))
    verify_hashes(generation_hashes)
    protocol_path = generation / 'protocol-freeze.json'
    if relative(protocol_path) not in generation_hashes:
        raise RuntimeError('Generation protocol must be hashed in freeze')
    source_files = json.loads(protocol_path.read_text())['source_files']
    verify_hashes(source_files)
    artifacts = {arm: generation / arm / 'final_tests.py' for arm in ARMS}
    if any(relative(path) not in generation_hashes for path in artifacts.values()):
        raise RuntimeError('Final test code missing from generation freeze')
    review_path = Path(args.review).absolute()
    review = json.loads(review_path.read_text())
    by_arm = reviewed_functions(review, artifacts)
    case = next(item for item in json.loads((EXP / 'screening_midterm_requests.json').read_text()) if item['instance_id'] == args.case_id)
    if case['status'] != 'eligible_native' or len(case['candidates']) != 2:
        raise RuntimeError('Frozen case/pair is not eligible')
    public = ROOT / 'data/public' / args.case_id
    required_inputs = [public / name for name in ('issue.json', 'base_code_midterm_requests.json', 'candidate_order.json')]
    required_inputs += [ROOT / candidate['path'] for candidate in case['candidates']]
    if any(relative(path) not in source_files for path in required_inputs):
        raise RuntimeError('Generation inputs are not completely frozen')
    order = [candidate['candidate_id'] for candidate in case['candidates']]
    if order != [item['candidate_id'] for item in json.loads((public / 'candidate_order.json').read_text())]:
        raise RuntimeError('Candidate order changed')
    checkout_hashes = verify_checkouts(case)
    available_protocol = json.loads((ROOT / case['available_protocol']).read_text())
    for label, checkout in [('base', ROOT / case['base_checkout'])] + [(c['candidate_id'], ROOT / c['checkout']) for c in case['candidates']]:
        if any(sha(checkout / name) != digest for name, digest in available_protocol['test_hashes'].items()):
            raise RuntimeError('Available-test inputs changed: ' + label)
    destination = EXP / 'artifacts' / args.case_id
    run_root = destination / 'generated-tests'
    if (destination / 'results.json').exists() or (destination / 'selection-lock.json').exists():
        raise RuntimeError('Selection already exists; never overwrite')
    protocol = {'case_id': args.case_id, 'frozen_at_utc': datetime.now(timezone.utc).isoformat(),
                'review_path': relative(review_path), 'review_sha256': sha(review_path),
                'generation_freeze_sha256': sha(freeze_path), 'runner_sha256': sha(Path(__file__)),
                'selection_code_sha256': sha(ROOT / 'scripts/selection.py'),
                'artifact_hashes': {arm: sha(path) for arm, path in artifacts.items()},
                'source_files': source_files, 'checkout_source_hashes': checkout_hashes,
                'candidate_order': order, 'repeats': 2, 'timeout_seconds': 120,
                'network_policy': 'socket connection/address resolution and server/datagram paths blocked; socket class preserved for SSL imports',
                'environment': {'PYTHONHASHSEED': '0', 'PYTHONNOUSERSITE': '1', 'PYTHONDONTWRITEBYTECODE': '1', 'PYTEST_DISABLE_PLUGIN_AUTOLOAD': '1'},
                'python': subprocess.check_output([str(PYTHON), '--version'], text=True).strip(),
                'packages': subprocess.check_output([str(PYTHON), '-m', 'pip', 'freeze'], text=True).splitlines(),
                'reviewed_tests': review['tests']}
    write_new(run_root / 'protocol.json', protocol)
    result = {'case_id': args.case_id, 'scope': 'native development pilot; narrow available suite; reserved evaluation separate',
              'baseline': select_candidate(order), 'arms': {}, 'independent_evaluation': None,
              'review_sha256': sha(review_path), 'generation_freeze_sha256': sha(freeze_path)}
    incomplete = []
    labels = [('base', ROOT / case['base_checkout'])] + [(c['candidate_id'], ROOT / c['checkout']) for c in case['candidates']]
    for arm in ARMS:
        tests, runs, base_errors = [], [], []
        for item in by_arm[arm]:
            validity = {**item['validity'], 'independent_of_outcomes': True}
            outcomes, base_outcome = {}, None
            if validity['status'] == 'valid':
                for label, checkout in labels:
                    pair = []
                    for repeat in (1, 2):
                        if sha(artifacts[arm]) != protocol['artifact_hashes'][arm] or source_hashes(checkout) != checkout_hashes[label] or sha(review_path) != protocol['review_sha256']:
                            raise RuntimeError('Frozen execution input changed')
                        output = run_root / arm / f'{item["function"]}-{label}-r{repeat}'
                        pair.append(run_artifact(artifacts[arm], item['function'], checkout, output,
                                    context={'case_id': args.case_id, 'arm': arm, 'label': label, 'repeat': repeat, 'protocol_sha256': sha(run_root / 'protocol.json')}))
                    runs += pair
                    if label == 'base':
                        base_outcome = stable(pair)
                        if base_outcome == 'error':
                            base_errors.append(item['function'])
                    else:
                        outcomes[label] = stable(pair)
            tests.append({'test_id': item['function'], 'validity': validity, 'outcomes': outcomes, 'base_outcome': base_outcome})
        metadata, tokens = model_metadata(generation, arm)
        metrics = {'generated_functions': len(tests), 'admitted_functions': sum(t['validity']['status'] == 'valid' for t in tests),
                   'invalid_functions': sum(t['validity']['status'] == 'invalid' for t in tests),
                   'abstained_functions': sum(t['validity']['status'] == 'abstain' for t in tests),
                   'discriminatory_functions': sum(len(set(t['outcomes'].values())) > 1 for t in tests if t['validity']['status'] == 'valid'),
                   'execution_processes': len(runs), 'execution_seconds': round(sum(r['elapsed_seconds'] for r in runs), 3),
                   'execution_errors': sum(r['result']['status'] == 'error' for r in runs),
                   'llm_tokens': tokens, 'llm_cost_usd': None, 'paid_api_cloud_spend_usd': 0,
                   'false_rejection_of_evaluation_successful_candidates': None}
        write_new(run_root / arm / 'outcomes.json', tests)
        write_new(run_root / arm / 'metrics.json', {**metrics, 'model_stages': metadata})
        try:
            selection = select_candidate(order, tests)
            if base_errors:
                incomplete.append({'arm': arm, 'base_execution_errors': base_errors})
                selection = {'candidate_order': order, 'raw_tests': tests, 'status': 'inconclusive_base_error'}
        except IncompleteSelectionError as error:
            selection = error.audit
            incomplete.append({'arm': arm, 'audit': error.audit})
        selection['metrics'] = metrics
        result['arms'][arm] = selection
    verify_hashes(generation_hashes)
    verify_hashes(source_files)
    if sha(review_path) != protocol['review_sha256'] or any(source_hashes(checkout) != checkout_hashes[label] for label, checkout in labels):
        raise RuntimeError('Frozen inputs changed during execution')
    if incomplete:
        write_new(destination / 'selection-inconclusive.json', {'case_id': args.case_id, 'status': 'inconclusive', 'issues': incomplete, 'partial_results': result})
        raise RuntimeError('Execution errors prevent finalized selection; see selection-inconclusive.json')
    write_new(destination / 'results.json', result)
    write_new(destination / 'selection-lock.json', {'case_id': args.case_id, 'locked_at_utc': datetime.now(timezone.utc).isoformat(),
               'results_sha256': sha(destination / 'results.json'), 'selection_code_sha256': protocol['selection_code_sha256'],
               'review_sha256': protocol['review_sha256'], 'generation_freeze_sha256': protocol['generation_freeze_sha256'],
               'execution_protocol_sha256': sha(run_root / 'protocol.json'), 'runner_sha256': protocol['runner_sha256']})
    print(json.dumps({'case_id': args.case_id, 'baseline': result['baseline']['selected_candidate'],
                      'arms': {arm: {'selected': data['selected_candidate'], 'fallback': data['fallback_reason'], 'metrics': data['metrics']} for arm, data in result['arms'].items()}}))


if __name__ == '__main__':
    main()

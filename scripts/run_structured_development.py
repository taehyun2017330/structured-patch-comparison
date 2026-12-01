"""Prepare, freeze, execute, and verify the single Requests 6028 development case.

Replays frozen agent-authored tests and reviews; does not generate semantic
judgments, inspect reference data, or implement a general research framework.
"""
import argparse
import ast
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import time

from scripts.compare_candidates import parse_patch, reconstruct
from scripts.run_midterm_tests import verify_checkouts


ROOT = Path(__file__).resolve().parents[1]
EXP = ROOT / 'experiments/005-requests6028-structured'
PYTHON = ROOT / '.venv-midterm-requests/bin/python'
UNITS = {
    'U1': ('requests/utils.py', 'select_proxy', 'selected_proxy'),
    'U2': ('requests/adapters.py', 'HTTPAdapter.proxy_manager_for', 'cached_proxy_authentication'),
}


def read(path):
    return json.loads(Path(path).read_text())


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open('x') as handle:
        json.dump(value, handle, indent=2, sort_keys=True)
        handle.write('\n')


def rel(path):
    return str(Path(path).absolute().relative_to(ROOT))


def now():
    return datetime.now(timezone.utc).isoformat()


def symbol(source, qualified_name):
    found = []

    def visit(node, parents):
        context = parents
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            context = parents + [node.name]
            if '.'.join(context) == qualified_name:
                found.append(node)
        for child in ast.iter_child_nodes(node):
            visit(child, context)

    visit(ast.parse(source), [])
    if len(found) != 1:
        raise ValueError('Unresolved symbol: ' + qualified_name)
    node = found[0]
    lines = source.splitlines()
    return {'start': node.lineno, 'end': node.end_lineno,
            'text': '\n'.join(f'{i}: {lines[i-1]}' for i in range(node.lineno, node.end_lineno + 1))}


def make_inventory(case):
    base = ROOT / case['base_checkout']
    patches = {c['candidate_id']: parse_patch((ROOT / c['path']).read_text()) for c in case['candidates']}
    records = []
    mapped = set()
    for unit_id, (path, name, contract) in UNITS.items():
        original = (base / path).read_text()
        alternatives = {}
        for candidate in case['candidates']:
            cid = candidate['candidate_id']
            changes = [p for p in patches[cid] if p['new_path'] == path]
            if len(changes) > 1:
                raise ValueError('Ambiguous file mapping')
            change = changes[0] if changes else None
            source = reconstruct(original, change) if change else original
            span = symbol(source, name)
            hunks = change['hunks'] if change else []
            added = [line for h in hunks for line in h['lines'] if line['kind'] == '+']
            if any(not span['start'] <= line['new_line'] <= span['end'] for line in added):
                raise ValueError('Change outside declared comparison unit')
            for index, _ in enumerate(hunks):
                mapped.add((cid, path, index))
            # Declared branch witnesses are drawn from the actual candidate AST.
            needle = 'if proxy_key in proxies:' if unit_id == 'U1' else 'manager = self.proxy_manager[proxy]'
            witness = [i for i, line in enumerate(source.splitlines(), 1) if needle == line.strip()]
            if len(witness) != 1:
                raise ValueError('Ambiguous witness')
            if change:
                needle = 'auth = b64encode(' if unit_id == 'U1' else 'manager.proxy_headers.update('
                witness += [i for i, line in enumerate(source.splitlines(), 1) if needle in line]
                if len(witness) != 2:
                    raise ValueError('Missing changed-operation witness')
            alternatives[cid] = {'status': 'changed' if change else 'unchanged',
                'source_sha256': hashlib.sha256(source.encode()).hexdigest(),
                'function_span': span, 'hunks': hunks, 'required_lines': witness,
                'patch_path': candidate['path'], 'patch_sha256': candidate['sha256']}
        base_needle = 'if proxy_key in proxies:' if unit_id == 'U1' else 'manager = self.proxy_manager[proxy]'
        records.append({'unit_id': unit_id, 'stable_key': hashlib.sha256(
            f"{case['base_commit']}|{path}|{name}|{contract}".encode()).hexdigest(),
            'path': path, 'qualified_function': name, 'contract': contract,
            'base': {'function_span': symbol(original, name), 'source_sha256': sha(base / path),
                     'required_lines': [i for i, line in enumerate(original.splitlines(), 1) if base_needle == line.strip()]},
            'alternatives': alternatives,
            'alignment_actor': 'session_agent_declared_function_and_contract; script_verified_spans',
            'relevance': 'R2', 'relevance_reason': 'Supported regression on original authenticated-proxy request path.'})
    all_hunks = {(cid, p['new_path'], i) for cid, files in patches.items() for p in files for i, _ in enumerate(p['hunks'])}
    if mapped != all_hunks:
        raise ValueError('Unaccounted patch hunks')
    return {'units': records, 'hunks_total': len(all_hunks), 'hunks_mapped': len(mapped),
            'semantic_alignment_automatic': False}


def prepare():
    case = read(EXP / 'inputs/case.json')
    source_hashes = verify_checkouts(case)
    save(EXP / 'inputs/source-integrity.json', source_hashes)
    save(EXP / 'inputs/difference-inventory.json', make_inventory(case))
    historical = {}
    for directory in sorted((ROOT / 'experiments').glob('00[1-4]-*')):
        for path in sorted(directory.rglob('*')):
            if path.is_file() and '__pycache__' not in path.parts:
                historical[rel(path)] = sha(path)
    save(EXP / 'inputs/historical-integrity.json', historical)
    print(json.dumps({'prepared': True, 'mapped_units': 2, 'historical_files': len(historical)}))


def generation_files(revision):
    suffix = '' if revision == 0 else '-r1'
    return (EXP / f'generation/{"draft_tests" if revision == 0 else "revised_tests"}.py',
            EXP / f'generation/proposals{suffix}.json', EXP / f'generation/assertion-review{suffix}.json')


def check_hashes(hashes):
    for path, digest in hashes.items():
        if sha(ROOT / path) != digest:
            raise ValueError('Frozen input changed: ' + path)


def freeze(revision, previous=None):
    tests, proposals_path, review_path = generation_files(revision)
    review = read(review_path)
    proposals = read(proposals_path)
    if review['test_sha256'] != sha(tests):
        raise ValueError('Review is not for this test version')
    names = {n.name for n in ast.parse(tests.read_text()).body if isinstance(n, ast.FunctionDef)}
    if names != {x['function'] for x in review['tests']} or names != {x['function'] for x in proposals['tests']}:
        raise ValueError('Review/proposal must cover every test')
    if {x['unit_id'] for x in review['tests']} != set(UNITS) or len(review['tests']) != 2:
        raise ValueError('Exactly two reviewed units required')
    if any(x['status'] not in ('admitted', 'abstain', 'rejected') for x in review['tests']):
        raise ValueError('Invalid admission state')
    enabled_units = list(UNITS)
    if revision:
        if previous is None:
            raise ValueError('Revision needs previous results')
        previous = Path(previous).resolve()
        verify(previous.parent)
        prior = read(previous)
        if prior['revision'] != 0:
            raise ValueError('Only one revision allowed')
        enabled_units = [u for u, v in prior['unit_results'].items() if v['next_action'] == 'revise_once']
        if not enabled_units:
            raise ValueError('No permitted revision: stable results are terminal')
        old = read(generation_files(0)[1])
        if {x['unit_id']: x['expected_predicate'] for x in old['tests']} != {x['unit_id']: x['expected_predicate'] for x in proposals['tests']}:
            raise ValueError('Revision may not change semantic expectations in this example')
    files = [tests, proposals_path, review_path, EXP / 'scope.json', EXP / 'METHOD.txt',
             EXP / 'inputs/case.json', EXP / 'inputs/contract-evidence.json',
             EXP / 'inputs/source-integrity.json', EXP / 'inputs/difference-inventory.json',
             EXP / 'inputs/historical-integrity.json', Path(__file__), ROOT / 'scripts/structured_probe_worker.py',
             ROOT / 'scripts/compare_candidates.py', ROOT / 'scripts/run_midterm_tests.py',
             ROOT / 'tests/test_structured_development.py', ROOT / 'tests/test_structured_probe_worker.py',
             EXP / 'automation-ledger.json', EXP / 'artifacts/engineering-validation-pinned.log']
    case = read(EXP / 'inputs/case.json')
    files += [ROOT / c['path'] for c in case['candidates']]
    files += [ROOT / s['path'] for s in read(EXP / 'inputs/contract-evidence.json')['sources']]
    files += [EXP / name for name in ('generation/review-packet.json', 'generation/assertion-review-initial.json',
              'generation/evidence-completion.json', 'inputs/contract-evidence-initial.json') if (EXP / name).exists()]
    if previous:
        files.append(previous)
    manifest = {'frozen_at_utc': now(), 'revision': revision, 'enabled_units': enabled_units,
                'tests': rel(tests), 'proposals': rel(proposals_path), 'review': rel(review_path),
                'previous_results': rel(previous) if previous else None,
                'hashes': {rel(p): sha(p) for p in files}, 'python': rel(PYTHON),
                'repeats': 2, 'timeout_seconds': 30, 'max_processes': 12,
                'case_id': 'psf__requests-6028', 'paid_calls': 0}
    save(EXP / f'freeze-r{revision}.json', manifest)
    print(json.dumps({'frozen': True, 'revision': revision, 'tests_sha256': sha(tests)}))


def observation_values(record):
    values = {}
    for item in record.get('observations', []):
        if item['label'] in values:
            raise ValueError('Duplicate observation label')
        values[item['label']] = item['value']
    return values


def assess_evidence(record, unit, label):
    if record['status'] == 'unknown':
        return {'reach': False, 'observation': False, 'reason': record.get('kind', 'unknown')}
    alternative = unit['base'] if label == 'base' else unit['alternatives'][label]
    name = unit['qualified_function'].split('.')[-1]
    events = [e for e in record.get('trace', []) if e['path'] == unit['path'] and e['function'] == name]
    reached = {e['line'] for e in events if e['event'] == 'line'}
    observations = observation_values(record)
    calls = [e for e in events if e['event'] == 'call']
    reach = set(alternative['required_lines']).issubset(reached)
    if 'target_exception' in observations:
        observed = any(e.get('exception') == observations['target_exception'] for e in events)
    elif unit['unit_id'] == 'U1':
        observed = 'selected_proxy' in observations and any(e['event'] == 'return' and e.get('return_value') == observations['selected_proxy'] for e in events)
    else:
        returns = [e.get('return_value', {}) for e in events if e['event'] == 'return']
        observed = all(k in observations for k in ('first_proxy_authorization', 'second_proxy_authorization')) and len(returns) == 2 and all(isinstance(x, dict) for x in returns)
        if observed:
            observed = (returns[0].get('proxy_headers', {}).get('Proxy-Authorization') == observations.get('first_proxy_authorization') and
                        returns[1].get('proxy_headers', {}).get('Proxy-Authorization') == observations.get('second_proxy_authorization'))
    if unit['unit_id'] == 'U2':
        reach = reach and len(calls) == 2 and observations.get('cache_present_before_first') is False and observations.get('cache_present_before_second') is True
        reach = reach and calls[0].get('locals', {}).get('cache_present') is False and calls[-1].get('locals', {}).get('cache_present') is True
        # Branch witnesses must belong to the second actual cache-hit invocation.
        if calls:
            second_lines = {e['line'] for e in events if e['event'] == 'line' and e['call_id'] == calls[-1]['call_id']}
            reach = reach and set(alternative['required_lines']).issubset(second_lines)
            if 'target_exception' in observations:
                observed = observed and len(calls) == 2 and any(e.get('exception') == observations['target_exception'] and e['call_id'] == calls[-1]['call_id'] for e in events)
    return {'reach': bool(reach), 'observation': bool(observed),
            'required_lines': alternative['required_lines'], 'observed_lines': sorted(reached),
            'target_call_count': len(calls), 'source_assertion_link': 'reviewed before execution; see proposal and review',
            'reason': 'Trace-to-observation consistency; not a formal causality proof.'}


def stable_result(records):
    if len(records) != 2 or any(r['status'] == 'unknown' for r in records):
        return 'unknown'
    def signature(r):
        return {'status': r['status'], 'observations': r.get('observations'),
                'line_sets': r.get('line_sets'), 'call_counts': r.get('call_counts')}
    return records[0]['status'] if signature(records[0]) == signature(records[1]) else 'unknown'


def revision_action(admitted, statuses, evidence, revision):
    if not admitted:
        return 'stop_not_admitted'
    if 'unknown' in statuses or not all(e['reach'] and e['observation'] for e in evidence):
        return 'revise_once' if revision == 0 else 'stop_unresolved_budget'
    return 'stop_completed'


def select(order, unit_results):
    active = [r for r in unit_results.values() if r['admission'] == 'admitted']
    if any(r['next_action'] != 'stop_completed' for r in active):
        return {'state': 'inconclusive', 'selected': None, 'reason': 'Unresolved admitted test/reach/observation.'}
    survivors = [cid for cid in order if all(r['outcomes'][cid] == 'pass' for r in active)]
    state = 'unique_survivor' if len(survivors) == 1 else 'tie' if survivors else 'no_survivors'
    chosen = survivors[0] if survivors else order[0]
    return {'state': state, 'survivors': survivors, 'selected': chosen,
            'fallback': len(survivors) != 1 or not active,
            'fallback_reason': 'no_valid_tests' if not active else 'fixed_order_tie' if len(survivors) > 1 else 'all_fail' if not survivors else None,
            'existing_tests_baseline': order[0], 'changed_recommendation': chosen != order[0],
            'independent_correctness_evaluated_here': False}


def execute_one(manifest, function, checkout, stem):
    result_path = stem.with_suffix('.json')
    command = [str(ROOT / manifest['python']), str(ROOT / 'scripts/structured_probe_worker.py'),
               '--checkout', str(checkout), '--tests', str(ROOT / manifest['tests']),
               '--function', function, '--output', str(result_path)]
    env = dict(os.environ, PYTHONPATH=str(checkout), PYTHONNOUSERSITE='1', PYTHONHASHSEED='0',
               PYTHONDONTWRITEBYTECODE='1', PYTEST_DISABLE_PLUGIN_AUTOLOAD='1')
    started = time.monotonic()
    timed_out = False
    with stem.with_suffix('.log').open('x') as log:
        process = subprocess.Popen(command, cwd=checkout, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            code = process.wait(timeout=manifest['timeout_seconds'])
        except subprocess.TimeoutExpired:
            timed_out = True
            code = None
        finally:
            try:
                os.killpg(process.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            process.wait()
    try:
        worker_record = read(result_path)
    except (OSError, ValueError):
        worker_record = {'status': 'unknown', 'kind': 'missing_or_invalid_worker_output'}
    if timed_out or code != 0:
        worker_record = {'status': 'unknown', 'kind': 'timeout' if timed_out else 'process_exit', 'raw_worker_record': worker_record}
    save(stem.with_suffix('.process.json'), {'command': command, 'returncode': code, 'timed_out': timed_out,
        'elapsed_seconds': round(time.monotonic()-started, 4), 'result': worker_record,
        'worker_output_sha256': sha(result_path) if result_path.exists() else None,
        'log_sha256': sha(stem.with_suffix('.log'))})
    return worker_record


def run(revision, output, replay=False):
    state = read(ROOT / 'RUN_STATUS.json')
    if not replay and not (state['experiments_enabled'] and state['active_experiment'] == EXP.name):
        raise ValueError('Development execution disabled; explicit --replay writes a new bounded replay only')
    output = Path(output).resolve()
    if not output.is_relative_to(EXP / 'artifacts') or output.exists():
        raise ValueError('Output must be a new directory under this experiment/artifacts')
    manifest_path = EXP / f'freeze-r{revision}.json'
    manifest = read(manifest_path)
    check_hashes(manifest['hashes'])
    case = read(EXP / 'inputs/case.json')
    source_before = verify_checkouts(case)
    if source_before != read(EXP / 'inputs/source-integrity.json'):
        raise ValueError('Source differs from preparation')
    output.mkdir()
    (output / 'runs').mkdir()
    labels = {'base': ROOT / case['base_checkout'], **{c['candidate_id']: ROOT / c['checkout'] for c in case['candidates']}}
    inventory = {x['unit_id']: x for x in read(EXP / 'inputs/difference-inventory.json')['units']}
    reviews = read(ROOT / manifest['review'])['tests']
    unit_results = {}
    if manifest['previous_results']:
        unit_results.update(read(ROOT / manifest['previous_results'])['unit_results'])
    count = 0
    for reviewed in reviews:
        uid = reviewed['unit_id']
        if uid not in manifest['enabled_units']:
            continue
        outcome, evidence, records = {}, {}, {}
        if reviewed['status'] == 'admitted':
            for label, checkout in labels.items():
                records[label] = []
                evidence[label] = []
                for repetition in range(1, 3):
                    if count >= manifest['max_processes']:
                        raise ValueError('Execution ceiling exceeded')
                    count += 1
                    stem = output / 'runs' / f'{uid}-{label}-r{repetition}'
                    record = execute_one(manifest, reviewed['function'], checkout, stem)
                    records[label].append(record)
                    evidence[label].append(assess_evidence(record, inventory[uid], label))
                outcome[label] = stable_result(records[label])
        action = revision_action(reviewed['status'] == 'admitted', list(outcome.values()),
                                 [e for values in evidence.values() for e in values], revision)
        values = [outcome.get(c['candidate_id']) for c in case['candidates']]
        unit_results[uid] = {'unit_id': uid, 'function': reviewed['function'], 'revision': revision,
            'admission': reviewed['status'], 'outcomes': outcome, 'evidence_checks': evidence,
            'discriminates': action == 'stop_completed' and set(values) == {'pass', 'fail'},
            'next_action': action, 'revision_remaining': int(revision == 0 and action == 'revise_once'),
            'records_directory': rel(output / 'runs')}
    source_after = verify_checkouts(case)
    if source_after != source_before:
        raise ValueError('Source changed during execution')
    check_hashes(manifest['hashes'])
    check_hashes(read(EXP / 'inputs/historical-integrity.json'))
    results = {'completed_at_utc': now(), 'revision': revision, 'replay': replay,
        'manifest': rel(manifest_path), 'manifest_sha256': sha(manifest_path),
        'processes_this_revision': count, 'unit_results': unit_results,
        'selection': select([c['candidate_id'] for c in case['candidates']], unit_results),
        'historical_evidence_unchanged': True, 'sources_unchanged': True,
        'session_inference_cost': 'unavailable', 'new_paid_api_cloud_calls': 0}
    save(output / 'results.json', results)
    save(output / 'evidence-manifest.json', {rel(p): sha(p) for p in sorted(output.rglob('*')) if p.is_file()})
    print(json.dumps(results, indent=2))


def verify(output):
    output = Path(output).resolve()
    check_hashes(read(output / 'evidence-manifest.json'))
    results = read(output / 'results.json')
    if sha(ROOT / results['manifest']) != results['manifest_sha256']:
        raise ValueError('Freeze manifest changed')
    manifest = read(ROOT / results['manifest'])
    check_hashes(manifest['hashes'])
    check_hashes(read(EXP / 'inputs/historical-integrity.json'))
    if verify_checkouts(read(EXP / 'inputs/case.json')) != read(EXP / 'inputs/source-integrity.json'):
        raise ValueError('Checkouts changed')
    print(json.dumps({'verified': True, 'output': rel(output), 'selection': results['selection']}))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('phase', choices=('prepare', 'freeze', 'run', 'verify'))
    parser.add_argument('--revision', type=int, choices=(0, 1), default=0)
    parser.add_argument('--previous-results', type=Path)
    parser.add_argument('--output', type=Path, default=EXP / 'artifacts/run-r0')
    parser.add_argument('--replay', action='store_true', help='Replay frozen case only into a new output directory, without enabling experiments')
    args = parser.parse_args()
    if args.phase == 'prepare':
        prepare()
    elif args.phase == 'freeze':
        freeze(args.revision, args.previous_results)
    elif args.phase == 'run':
        run(args.revision, args.output, args.replay)
    else:
        verify(args.output)


if __name__ == '__main__':
    main()

"""Verify the compact recorded artifact without executing candidates or models."""
from __future__ import annotations

import argparse
import ast
from collections import Counter
import hashlib
import json
from pathlib import Path, PurePosixPath
import sys
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from repair_comparison.selection import decision_digest, derive_selection


def sha(data):
    return hashlib.sha256(data).hexdigest()


def safe_path(root, relative):
    path = PurePosixPath(relative)
    if not relative or path.is_absolute() or '..' in path.parts or '\\' in relative:
        raise ValueError('Unsafe artifact path: ' + str(relative))
    result = root.joinpath(*path.parts)
    if result.is_symlink() or not result.resolve().is_relative_to(root.resolve()):
        raise ValueError('Artifact path escapes its directory: ' + relative)
    return result


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def read_rows(path):
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]


def verify_directory(root):
    errors = []
    manifest = read_json(root / 'manifest.json')
    if manifest.get('schema_version') != 1 or not isinstance(manifest.get('files'), dict):
        raise ValueError('Unsupported artifact manifest')
    expected = set(manifest['files'])
    actual = {p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file()}
    if actual != expected | {'manifest.json'}:
        errors.append('Artifact file set differs from the manifest')
    for relative, digest in manifest['files'].items():
        path = safe_path(root, relative)
        if not path.is_file() or sha(path.read_bytes()) != digest:
            errors.append('File hash mismatch: ' + relative)
    if errors:
        return {'passed': False, 'errors': errors, 'operation': 'offline_verification',
                'model_calls': 0, 'candidate_executions': 0}
    index = read_json(root / 'index.json')
    runs = index['runs']
    if len({r['run_id'] for r in runs}) != len(runs):
        errors.append('Duplicate run identity')
    attempts, supported = Counter(), Counter()
    calls = tokens = workers = launches = versions = 0
    summaries = []
    for entry in runs:
        directory = safe_path(root, entry['directory'])
        run = read_json(directory / 'run.json')
        reviews = read_rows(directory / 'reviews.jsonl')
        executions = read_rows(directory / 'raw_runs.jsonl')
        selection = read_json(directory / 'selection.json')
        if run['run_id'] != entry['run_id'] or run['condition'] != entry['condition']:
            errors.append('Run index metadata mismatch: ' + entry['run_id'])
        for test in run['final_tests']:
            source = test['source'].encode('utf-8')
            if sha(source) != test['test_sha256'] or sha(source) != test['source_sha256']:
                errors.append('Test source hash mismatch: ' + test['test_version_id'])
            path = safe_path(directory, test['source_path'])
            if path.read_bytes() != source:
                errors.append('Test source file mismatch: ' + test['test_version_id'])
            ast.parse(test['source'])  # Syntax inspection only, never execution.
        expected_selection = derive_selection(
            run['candidate_order'], run['final_tests'], reviews, executions,
            run_id=run['run_id'], condition=run['condition'],
            required_repeats=selection['required_repeats'], run_status=run['status'])
        if decision_digest(selection) != decision_digest(expected_selection):
            errors.append('Recorded selection differs from recomputation: ' + run['run_id'])
        if any(type(row.get('process_count')) is not int or row['process_count'] < 1 for row in executions):
            errors.append('Invalid controlled launch accounting: ' + run['run_id'])
        counted = sum(row.get('process_count', 0) for row in executions)
        if counted != run['processes']:
            errors.append('Run/receipt launch accounting mismatch: ' + run['run_id'])
        usage = run['usage']
        if usage.get('usage_complete') is not True or usage.get('calls') != run['calls']:
            errors.append('Missing or inconsistent recorded token usage: ' + run['run_id'])
        if type(usage.get('reported_tokens')) is not int or usage['reported_tokens'] < 0:
            errors.append('Invalid recorded token count: ' + run['run_id'])
        attempts[run['condition']] += 1
        supported[run['condition']] += int(expected_selection['status'] == 'unique_survivor'
                                            and not expected_selection['used_fallback'])
        calls += run['calls']
        tokens += usage.get('reported_tokens') or 0
        workers += len(executions)
        launches += counted
        versions += len(run['final_tests'])
        summaries.append({'run_id': run['run_id'], 'condition': run['condition'],
                          'status': run['status'], 'selection_status': expected_selection['status'],
                          'recommendation': expected_selection['recommendation'],
                          'administrative_fallback': expected_selection['administrative_fallback']})
    totals = {'run_count': len(runs), 'generated_test_versions': versions,
              'worker_executions': workers, 'controlled_launches': launches,
              'generation_model_calls': calls, 'generation_reported_tokens': tokens,
              'attempts_by_condition': dict(attempts),
              'test_supported_selections_by_condition': dict(supported)}
    if totals != index['recorded_totals']:
        errors.append('Recorded totals differ from recomputation')
    by_id = {entry['run_id']: entry for entry in runs}
    for condition, relative in index['replay_runs'].items():
        selected_run = read_json(safe_path(root, relative) / 'run.json')
        if (selected_run['run_id'] not in by_id or selected_run['condition'] != condition
                or selected_run['status'] != 'complete' or not selected_run['final_tests']):
            errors.append('Invalid successful replay alias: ' + condition)
    return {'passed': not errors, 'errors': errors, 'operation': 'offline_verification',
            'model_calls': 0, 'candidate_executions': 0, **totals, 'runs': summaries,
            'scope': 'Checks the compact projection and recomputes historical selections; does not run a baseline, replay tests, or authenticate omitted raw evidence.',
            'limitations': index['limitations']}


def verify_recorded(path=None):
    """Return a result dictionary. A false passed field means do not replay it."""
    path = Path(path) if path is not None else ROOT / 'artifact/recorded'
    try:
        if path.is_dir():
            return verify_directory(path.resolve())
        if not path.is_file() or not zipfile.is_zipfile(path):
            raise ValueError('Expected a recorded artifact directory or ZIP')
        with tempfile.TemporaryDirectory(prefix='recorded-evidence-') as tmp:
            root = Path(tmp)
            with zipfile.ZipFile(path) as archive:
                members = archive.infolist()
                if len(members) > 1000 or sum(m.file_size for m in members) > 16 * 1024 * 1024:
                    raise ValueError('Artifact ZIP exceeds the inspection limit')
                names = [member.filename for member in members]
                if len(set(names)) != len(names):
                    raise ValueError('Duplicate artifact ZIP member')
                for member in members:
                    safe_path(root, member.filename)
                    if (member.external_attr >> 16) & 0o170000 == 0o120000:
                        raise ValueError('Symlink in artifact ZIP')
                archive.extractall(root)
            return verify_directory(root)
    except (OSError, ValueError, KeyError, TypeError, SyntaxError, zipfile.BadZipFile) as error:
        return {'passed': False, 'errors': [type(error).__name__ + ': ' + str(error)],
                'operation': 'offline_verification', 'model_calls': 0, 'candidate_executions': 0}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--artifact', type=Path, default=ROOT / 'artifact/recorded',
                        help='Recorded directory or development-evidence.zip')
    args = parser.parse_args()
    result = verify_recorded(args.artifact)
    print(json.dumps(result, indent=2, sort_keys=True))
    return 0 if result['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())

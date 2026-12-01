"""Execute a frozen probe or one generated assertion; preserve evidence without grading hidden tests."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import signal
import subprocess
import time

ROOT = Path(__file__).resolve().parents[1]
WRAPPER = '''
import json, runpy, sys, traceback
try:
    namespace = runpy.run_path(sys.argv[1], run_name="generated_test")
    namespace[sys.argv[2]]()
    result = {"status": "pass"}
except AssertionError:
    traceback.print_exc()
    result = {"status": "fail", "kind": "assertion"}
except Exception as exc:
    traceback.print_exc()
    result = {"status": "error", "kind": type(exc).__name__}
print("ARTIFACT_RESULT=" + json.dumps(result))
'''


def run_artifact(artifact, checkout, output, function=None):
    artifact, checkout, output = map(lambda p: Path(p).resolve(), (artifact, checkout, output))
    if output.with_suffix('.json').exists() or output.with_suffix('.txt').exists():
        raise RuntimeError(f'Refusing to overwrite run evidence: {output}')
    output.parent.mkdir(parents=True, exist_ok=True)
    interpreter = ROOT / '.venv-sympy/bin/python'
    command = [str(interpreter), '-c', WRAPPER, str(artifact), function] if function else [str(interpreter), str(artifact)]
    env = dict(os.environ, PYTHONPATH=str(checkout), PYTHONNOUSERSITE='1', PYTHONHASHSEED='0',
               SYMPY_GROUND_TYPES='python', PYTHONDONTWRITEBYTECODE='1')
    start = time.monotonic()
    with output.with_suffix('.txt').open('w') as log:
        process = subprocess.Popen(command, cwd=checkout, env=env, stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
        try:
            returncode = process.wait(timeout=120)
            timeout = False
        except subprocess.TimeoutExpired:
            os.killpg(process.pid, signal.SIGKILL)
            returncode = process.wait()
            timeout = True
    raw = output.with_suffix('.txt').read_text()
    result = {'status': 'error' if returncode or timeout else 'completed_probe'}
    if function and not timeout and returncode == 0:
        records = [line for line in raw.splitlines() if line.startswith('ARTIFACT_RESULT=')]
        if len(records) == 1:
            result = json.loads(records[0].split('=', 1)[1])
        else:
            result = {'status': 'error', 'kind': 'missing_or_duplicate_result'}
    record = {'artifact': str(artifact.relative_to(ROOT)), 'artifact_sha256': hashlib.sha256(artifact.read_bytes()).hexdigest(),
              'checkout': str(checkout.relative_to(ROOT)), 'function': function, 'command': command,
              'elapsed_seconds': round(time.monotonic() - start, 3), 'returncode': returncode,
              'timeout': timeout, 'result': result, 'output_sha256': hashlib.sha256(raw.encode()).hexdigest()}
    output.with_suffix('.json').write_text(json.dumps(record, indent=2) + '\n')
    return record


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--artifact', required=True)
    parser.add_argument('--checkout', required=True)
    parser.add_argument('--output', required=True)
    parser.add_argument('--function')
    args = parser.parse_args()
    print(json.dumps(run_artifact(args.artifact, args.checkout, args.output, args.function)))

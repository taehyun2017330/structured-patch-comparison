"""Bounded native C execution. This module contains no project-specific oracle."""
import hashlib
import json
import math
import os
from pathlib import Path
import re
import subprocess
import time


class HelperEnvironmentError(RuntimeError):
    """Compiler/control/runtime unavailable; never a candidate failure."""


class HelperLimitError(RuntimeError):
    """Helper process, time, or output limit; never a candidate failure."""


class HelperInputError(ValueError):
    """Invalid fixture/helper input; never a candidate failure."""


_state = None


def _sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def configure(output, manifest, max_processes):
    """Worker-only initialization with the frozen public support manifest."""
    global _state
    root = Path(output).resolve() / 'c-support'
    root.mkdir(exist_ok=False)
    _state = {'root': root, 'manifest': manifest, 'remaining': min(max_processes, 4),
              'processes': [], 'calls': 0, 'events': [], 'control_passed': False}
    _persist()
    for key in ('helper_sha256', 'compiler_sha256'):
        location = Path(__file__) if key == 'helper_sha256' else Path(manifest['compiler'])
        if _sha(location) != manifest[key]:
            raise HelperEnvironmentError('Frozen helper/toolchain identity changed: ' + key)
    if _sha(Path(manifest['sdk']) / 'SDKSettings.json') != manifest['sdk_settings_sha256']:
        raise HelperEnvironmentError('Frozen SDK settings changed')


def receipt():
    if _state is None:
        return {'enabled': False, 'processes': [], 'events': [], 'process_count': 0}
    return {'enabled': True, 'processes': _state['processes'], 'events': _state['events'],
            'process_count': len(_state['processes']), 'control_passed': _state['control_passed'],
            'manifest_sha256': _state['manifest'].get('manifest_sha256')}


def _persist():
    (_state['root'] / 'receipt.json').write_text(json.dumps(receipt(), indent=2) + '\n')


def _run(argv, label, timeout):
    if _state['remaining'] <= 0:
        raise HelperLimitError('Nested subprocess budget exhausted')
    _state['remaining'] -= 1
    root = _state['root']
    row = {'index': len(_state['processes']) + 1, 'label': label, 'argv': list(map(str, argv)),
           'status': 'starting', 'stdout_path': str(root / (label + '.stdout')),
           'stderr_path': str(root / (label + '.stderr')), 'exit_status': None}
    _state['processes'].append(row)
    _persist()
    start = time.monotonic()
    process = None
    error = None
    with Path(row['stdout_path']).open('wb') as out, Path(row['stderr_path']).open('wb') as err:
        try:
            process = subprocess.Popen(row['argv'], cwd=root, env=os.environ.copy(),
                                       stdout=out, stderr=err)
            row['pid'] = process.pid
            while process.poll() is None:
                if time.monotonic() - start > timeout:
                    error = 'timeout'
                    break
                if out.tell() + err.tell() > 262144:
                    error = 'output_limit'
                    break
                time.sleep(.01)
        except OSError as failure:
            error = 'process_start_error'
            row['error'] = str(failure)
        finally:
            if process is not None:
                if process.poll() is None:
                    process.kill()
                process.wait(timeout=2)
                row['exit_status'] = process.returncode
    row.update(status=error or 'completed', elapsed_seconds=time.monotonic() - start)
    for name in ('stdout', 'stderr'):
        path = Path(row[name + '_path'])
        data = path.read_bytes()
        row[name + '_truncated'] = len(data) > 262144
        if len(data) > 262144:
            path.write_bytes(data[:262144])
        row[name] = data[:262144].decode(errors='replace')
    _persist()
    if error in ('timeout', 'output_limit') or row['stdout_truncated'] or row['stderr_truncated']:
        raise HelperLimitError(label + ': ' + (error or 'output_limit'))
    if error:
        raise HelperEnvironmentError(label + ': ' + error)
    return row


def _compile(source, label):
    root = _state['root']
    path = root / (label + '.c')
    binary = root / label
    path.write_text(source)
    manifest = _state['manifest']
    argv = [manifest['compiler'], '-x', 'c', '-std=c11', '-O0', '-fno-fast-math',
            '-fno-color-diagnostics', '-isysroot', manifest['sdk'], str(path), '-lm', '-o', str(binary)]
    result = _run(argv, label + '-compile', 6)
    result.update(source_path=str(path), source_sha256=_sha(path))
    _persist()
    return result, binary


def run_c(source):
    """Compile and execute one complete C11 program, returning observations only.

    Compilation/nonzero program exits are returned for reviewer-justified
    assertions. Infrastructure/control/limit failures raise typed exceptions.
    """
    if _state is None:
        raise HelperEnvironmentError('C helper is not configured by the scenario worker')
    if not isinstance(source, str) or not source or len(source.encode()) > 65536:
        raise HelperInputError('C source must be nonempty UTF-8 text of at most 64 KiB')
    if _state['calls']:
        raise HelperLimitError('One batched C helper call is permitted per scenario')
    _state['calls'] += 1
    if _state['remaining'] < 4:
        raise HelperLimitError('Four nested process slots are required before starting C helper')
    control, binary = _compile('#include <stdio.h>\n#include <math.h>\n#include <stdbool.h>\n#include <float.h>\n#include <stdint.h>\nint main(void) { volatile double x = 4.0; if (sqrt(x) != 2.0) return 1; puts("compiler-control-ok"); return 0; }\n', 'control')
    if control['exit_status'] != 0:
        raise HelperEnvironmentError('Harmless compiler control did not compile')
    control_run = _run([str(binary)], 'control-run', 2)
    if control_run['exit_status'] != 0 or control_run['stdout'] != 'compiler-control-ok\n':
        raise HelperEnvironmentError('Harmless compiled-program control did not execute correctly')
    _state['control_passed'] = True
    compiled, binary = _compile(source, 'scenario')
    if compiled['exit_status'] != 0:
        # Signal termination is infrastructure/resource uncertainty, not evidence
        # that a supported C expression violates its behavioral contract.
        infrastructure_diagnostics = ('permission denied', 'no space left', 'unable to execute command',
                                      'unable to make temporary file', 'resource temporarily unavailable')
        if compiled['exit_status'] < 0 or any(text in compiled['stderr'].lower() for text in infrastructure_diagnostics):
            raise HelperEnvironmentError('Compiler terminated by signal')
        result = {'ok': False, 'status': 'compile_error', 'compile': compiled, 'run': None,
                  'stdout': '', 'stderr': compiled['stderr'], 'exit_status': compiled['exit_status']}
    else:
        ran = _run([str(binary)], 'scenario-run', 2)
        if ran['exit_status'] < 0:
            raise HelperEnvironmentError('Native program terminated by signal; cause is unclassified')
        result = {'ok': ran['exit_status'] == 0, 'status': 'completed' if ran['exit_status'] == 0 else 'program_error',
                  'compile': compiled, 'run': ran, 'stdout': ran['stdout'], 'stderr': ran['stderr'],
                  'exit_status': ran['exit_status']}
    _state['events'].append({'type': 'native_c_observation', 'status': result['status'],
                             'source_sha256': compiled['source_sha256'], 'control_passed': True})
    _persist()
    return result


def evaluate_c(expression, rows, ctype='double'):
    """Observe a C scalar expression for numeric argument rows in one binary.

    Returns run_c fields plus decimal-string values and parsed numeric values.
    Non-finite native values are preserved as strings; no correctness is inferred.
    """
    if not isinstance(expression, str) or not expression or len(expression.encode()) > 32768:
        raise HelperInputError('Expression must be nonempty C text of at most 32 KiB')
    if ctype not in ('double', 'long double'):
        raise HelperInputError('ctype must be double or long double')
    if not isinstance(rows, list) or not 1 <= len(rows) <= 32 or not all(isinstance(row, dict) for row in rows):
        raise HelperInputError('rows must contain 1..32 argument dictionaries')
    names = sorted(rows[0])
    if any(not isinstance(n, str) or not re.fullmatch(r'[A-Za-z][A-Za-z0-9_]*', n) for n in names):
        raise HelperInputError('Arguments must have simple C identifier names')
    code = ['#include <stdio.h>', '#include <math.h>', '#include <stdbool.h>',
            '#include <float.h>', '#include <stdint.h>', 'int main(void) {']
    for row in rows:
        if sorted(row) != names or any(type(value) not in (int, float) or not math.isfinite(value) for value in row.values()):
            raise HelperInputError('Rows must have identical arguments with finite numeric values')
        code.append('{')
        for name in names:
            value = row[name]
            # Decimal literal round-trips the supplied Python float; no symbolic
            # evaluation or source rewriting takes place.
            literal = repr(float(value)) + ('L' if ctype == 'long double' else '')
            code.append(ctype + ' ' + name + ' = ' + literal + ';')
        code.append('printf("%.21Lg\\n", (long double)(' + expression + '));')
        code.append('}')
    code.append('return 0; }')
    result = run_c('\n'.join(code) + '\n')
    result['values'] = None
    result['value_text'] = None
    if result['ok']:
        lines = result['stdout'].splitlines()
        if len(lines) != len(rows):
            raise HelperInputError('Program output does not contain exactly one scalar per argument row')
        try:
            values = [float(line) for line in lines]
        except ValueError as error:
            raise HelperInputError('Program output is not numeric') from error
        result['values'] = [value if math.isfinite(value) else line for value, line in zip(values, lines)]
        result['value_text'] = lines
    return result

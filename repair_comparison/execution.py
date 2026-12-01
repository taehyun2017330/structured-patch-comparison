"""Fresh-process execution with immutable source snapshots and restricted OS access."""
from datetime import datetime, timezone
import ast
import difflib
import hashlib
import io
import json
import os
from pathlib import Path
import signal
import subprocess
import time
import tokenize
import uuid

from repair_pipeline.common import tree_files
from .isolation import command, profile, runtime_paths, safe_env


def build_support_manifest():
    """Freeze the public helper and local C toolchain before any model request."""
    support = Path(__file__).with_name('support').resolve()
    compiler = Path(subprocess.run(['/usr/bin/xcrun', '--find', 'clang'], capture_output=True,
                                   text=True, timeout=10, check=True).stdout.strip()).resolve()
    sdk = Path(subprocess.run(['/usr/bin/xcrun', '--show-sdk-path'], capture_output=True,
                              text=True, timeout=10, check=True).stdout.strip()).resolve()
    version = subprocess.run([str(compiler), '--version'], capture_output=True,
                             text=True, timeout=10, check=True).stdout
    manifest = {'schema_version': 1, 'source_id': 'shared-c-execution-helper-v1',
                'helper_path': str(support / 'comparison_support.py'),
                'helper_sha256': hashlib.sha256((support / 'comparison_support.py').read_bytes()).hexdigest(),
                'documentation_path': str(support / 'README.txt'),
                'documentation_sha256': hashlib.sha256((support / 'README.txt').read_bytes()).hexdigest(),
                'compiler': str(compiler), 'compiler_sha256': hashlib.sha256(compiler.read_bytes()).hexdigest(),
                'compiler_version': version, 'sdk': str(sdk),
                'sdk_settings_sha256': hashlib.sha256((sdk / 'SDKSettings.json').read_bytes()).hexdigest(),
                'read_paths': [str(support), str(compiler.parent.parent), str(sdk)],
                'max_calls_per_scenario': 1, 'max_nested_processes': 4,
                'max_processes_per_scenario': 5,
                'process_accounting_unit': 'Controlled Python worker/compiler-driver/program launch attempts; compiler-internal descendants are not separately counted and share the worker process group',
                'compile_timeout_seconds': 6, 'program_timeout_seconds': 2,
                'output_limit_bytes_per_process': 262144,
                'oracle': None, 'network': 'none'}
    manifest['manifest_sha256'] = hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest()
    return manifest


def now():
    return datetime.now(timezone.utc).isoformat()


def _function(tree, symbol):
    found = []
    def visit(node, scope):
        names = scope + [node.name] if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) else scope
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) and '.'.join(names) == symbol:
            found.append(node)
        for child in ast.iter_child_nodes(node):
            visit(child, names)
    visit(tree, [])
    return found[0] if len(found) == 1 else None


def _statements(function):
    """Statements in this function, without entering a different function/class."""
    found = []
    def visit(node):
        if isinstance(node, ast.stmt):
            found.append(node)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return
        for child in ast.iter_child_nodes(node):
            visit(child)
    for node in function.body:
        visit(node)
    return found


def _fingerprint(node):
    return ast.dump(node, include_attributes=False)


def _statement_roles(function):
    """Enclosing control-flow roles, excluding sibling positions and body contents."""
    roles = {}
    def header(node):
        values = []
        for field, value in ast.iter_fields(node):
            if field in ('body', 'orelse', 'finalbody', 'handlers', 'cases'):
                continue
            if isinstance(value, ast.AST):
                value = _fingerprint(value)
            elif isinstance(value, list):
                value = [_fingerprint(v) if isinstance(v, ast.AST) else v for v in value]
            values.append((field, value))
        return hashlib.sha256(repr(values).encode()).hexdigest()
    def visit(node, role):
        if isinstance(node, ast.stmt):
            roles[node] = role
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            return
        for field, value in ast.iter_fields(node):
            children = value if isinstance(value, list) else [value]
            for child in children:
                if isinstance(child, (ast.stmt, ast.ExceptHandler)) or type(child).__name__ == 'match_case':
                    visit(child, role + (type(node).__name__ + '.' + field + ':' + header(node),))
    for node in function.body:
        visit(node, ('function.body',))
    return roles


def _function_header_lines(function, source):
    """Actual declaration/decorator token lines, excluding blank/comment lines."""
    tokens = list(tokenize.tokenize(io.BytesIO(source).readline))
    trivia = {tokenize.ENCODING, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT,
              tokenize.DEDENT, tokenize.COMMENT, tokenize.ENDMARKER}
    lines = set()
    decorators = [(d.lineno, d.end_lineno) for d in function.decorator_list]
    started, depth = False, 0
    for token in tokens:
        if token.type in trivia:
            continue
        if any(start <= token.start[0] <= end for start, end in decorators):
            lines.update(range(token.start[0], token.end[0] + 1))
        if not started:
            if token.start[0] == function.lineno and token.string in ('async', 'def'):
                started = True
            else:
                continue
        lines.update(range(token.start[0], token.end[0] + 1))
        if token.type == tokenize.OP:
            if token.string in ('(', '[', '{'):
                depth += 1
            elif token.string in (')', ']', '}'):
                depth -= 1
            elif token.string == ':' and depth == 0:
                break
    return lines


def _paired_statement(original, current, wanted):
    """Map a statement through matched blocks, refusing ambiguous replacements."""
    a = [_fingerprint(n) for n in original]
    b = [_fingerprint(n) for n in current]
    pairs = []
    for tag, i, j, k, l in difflib.SequenceMatcher(a=a, b=b, autojunk=False).get_opcodes():
        if tag == 'equal':
            pairs.extend(zip(original[i:j], current[k:l]))
        elif tag == 'replace':
            before, after = original[i:j], current[k:l]
            if len(before) == len(after) == 1 and (type(before[0]) is type(after[0]) or
                    (not any(isinstance(n, ast.stmt) for n in ast.iter_child_nodes(before[0])) and
                     not any(isinstance(n, ast.stmt) for n in ast.iter_child_nodes(after[0])))):
                pairs.append((before[0], after[0]))
            else:
                # A sole return among other inserted statements is still identifiable.
                for node in before:
                    same_before = [n for n in before if type(n) is type(node)]
                    same_after = [n for n in after if type(n) is type(node)]
                    if len(same_before) == len(same_after) == 1:
                        pairs.append((node, same_after[0]))
    for old, new in pairs:
        if old is wanted:
            return new
        if type(old) is not type(new):
            continue
        for field, value in ast.iter_fields(old):
            other = getattr(new, field, None)
            if isinstance(value, list) and isinstance(other, list):
                before = [n for n in value if isinstance(n, ast.stmt)]
                after = [n for n in other if isinstance(n, ast.stmt)]
                mapped = _paired_statement(before, after, wanted)
                if mapped is not None:
                    return mapped
    return None


def _operation_lines(node):
    # A compound statement's body is a separate operation; reaching its header
    # must not stand in for executing the target branch.
    children = [child for child in ast.iter_child_nodes(node) if isinstance(child, ast.stmt)]
    end = min([child.lineno - 1 for child in children] + [node.end_lineno])
    return list(range(node.lineno, max(node.lineno, end) + 1))


def resolve_trace_targets(test, original, checkout):
    """Resolve original-source targets independently against the executed version.

    AST equality supports comment/line movement. Changed statements are mapped
    only through unique block replacements; ambiguous/deleted targets stay unknown.
    """
    resolved = []
    for target in test.get('trace_targets', []):
        row = {'target_id': target['target_id'], 'path': target['path'], 'symbol': target['symbol'],
               'original_lines': target.get('lines', []), 'resolved_lines': [],
               'mapping_status': 'unresolved', 'statement_mappings': [],
               'mapping_policy': 'per-version-ast-role-and-entry-v3',
               'original_function_entry_lines': [], 'original_operation_lines': []}
        try:
            path = (checkout / target['path']).resolve()
            if not path.is_relative_to(checkout):
                raise ValueError('Target path leaves checkout')
            source = path.read_bytes()
            function = _function(ast.parse(source), target['symbol'])
            row.update(source_path=str(path), source_sha256=hashlib.sha256(source).hexdigest())
            if function is None:
                raise ValueError('Target symbol is absent or ambiguous')
            row['function_span'] = [min([function.lineno] + [d.lineno for d in function.decorator_list]), function.end_lineno]
            if not row['original_lines']:
                row['mapping_status'] = 'function_only'
            else:
                if original is None:
                    raise ValueError('Original checkout required for original-line mapping')
                old_path = (original / target['path']).resolve()
                if not old_path.is_relative_to(original):
                    raise ValueError('Original target path leaves checkout')
                old_source = old_path.read_bytes()
                old_function = _function(ast.parse(old_source), target['symbol'])
                if old_function is None:
                    raise ValueError('Original target symbol is absent or ambiguous')
                row['original_source_sha256'] = hashlib.sha256(old_source).hexdigest()
                header_lines = _function_header_lines(old_function, old_source)
                row['original_function_entry_lines'] = sorted(set(row['original_lines']) & header_lines)
                row['original_operation_lines'] = sorted(set(row['original_lines']) - header_lines)
                row['resolved_function_header_lines'] = sorted(_function_header_lines(function, source))
                old_nodes, new_nodes = _statements(old_function), _statements(function)
                old_roles, new_roles = _statement_roles(old_function), _statement_roles(function)
                for line in row['original_operation_lines']:
                    eligible = [n for n in old_nodes if line in _operation_lines(n)]
                    if len(eligible) != 1:
                        raise ValueError('Original target line does not identify one executable statement: ' + str(line))
                    old = eligible[0]
                    matching = [n for n in new_nodes if _fingerprint(n) == _fingerprint(old) and
                                new_roles[n] == old_roles[old]]
                    old_matching = [n for n in old_nodes if _fingerprint(n) == _fingerprint(old) and
                                    old_roles[n] == old_roles[old]]
                    if len(matching) == len(old_matching) == 1:
                        mapped, method = matching[0], 'unique_same_role_ast_identity'
                    else:
                        mapped, method = _paired_statement(old_function.body, function.body, old), 'anchored_block_replacement'
                    if mapped is None:
                        raise ValueError('Target operation has no unambiguous mapping: ' + str(line))
                    lines = _operation_lines(mapped)
                    row['statement_mappings'].append({'original_line': line, 'original_node': type(old).__name__,
                        'resolved_node': type(mapped).__name__, 'resolved_lines': lines, 'method': method,
                        'original_control_role': old_roles[old], 'resolved_control_role': new_roles[mapped],
                        'original_ast_sha256': hashlib.sha256(_fingerprint(old).encode()).hexdigest(),
                        'resolved_ast_sha256': hashlib.sha256(_fingerprint(mapped).encode()).hexdigest()})
                    row['resolved_lines'].extend(lines)
                row['resolved_lines'] = sorted(set(row['resolved_lines']))
                row['mapping_status'] = 'mapped' if row['original_operation_lines'] else 'function_only'
        except (OSError, ValueError, SyntaxError) as error:
            row.update(mapping_status='unresolved', mapping_error=str(error), resolved_lines=[])
        resolved.append(row)
    return resolved


class ScenarioExecutor:
    def __init__(self, checkouts, python, output, *, timeout=30, max_processes=60,
                 network='none', isolation_verified=False, engineering_native=False,
                 support_manifest=None):
        self.checkouts = {k:Path(v).resolve() for k,v in checkouts.items()}
        self.python = str(Path(python).absolute())
        self.output = Path(output).resolve(); self.output.mkdir(parents=True,exist_ok=True)
        self.timeout = min(timeout,30)
        self.max_processes = min(max_processes,60)
        self.processes = 0
        self.network = network
        self.isolation_verified = isolation_verified
        self.engineering_native = engineering_native
        self.runtimes = runtime_paths(self.python)
        self.support_manifest = support_manifest
        self.max_processes_per_scenario = 5 if support_manifest else 1
        if support_manifest:
            manifest = dict(support_manifest)
            checksum = manifest.pop('manifest_sha256', None)
            if checksum != hashlib.sha256(json.dumps(manifest, sort_keys=True).encode()).hexdigest():
                raise ValueError('Support manifest hash mismatch')
            if support_manifest.get('max_nested_processes') != 4 or network != 'none':
                raise ValueError('C support requires four bounded nested processes and no network')
            expected_helper = Path(__file__).with_name('support') / 'comparison_support.py'
            if expected_helper.resolve() != Path(support_manifest['helper_path']).resolve():
                raise ValueError('Support helper path is not the approved implementation')

    def __call__(self, test, code_version, repeat, stage):
        if self.processes + self.max_processes_per_scenario > self.max_processes:
            raise RuntimeError('Subprocess budget exhausted')
        if not self.isolation_verified and not self.engineering_native:
            raise RuntimeError('OS isolation not verified; refusing generated-code execution')
        self.processes += 1
        output = self.output / f'{self.processes:03d}-{code_version}-{stage}-{repeat}'
        output.mkdir(exist_ok=False)
        checkout = self.checkouts[code_version]
        source = output/'scenario.py'; source.write_text(test['source'])
        before = tree_files(checkout)
        source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
        packet = {'checkout':str(checkout),'test':test,'source':str(source),'result':str(output/'result.json'),
                  'resolved_trace_targets': resolve_trace_targets(test, self.checkouts.get('original'), checkout)}
        if self.support_manifest:
            packet['execution_support'] = self.support_manifest
            packet['nested_process_budget'] = 4
        (output/'packet.json').write_text(json.dumps(packet))
        worker = Path(__file__).with_name('worker.py').resolve()
        argv = [self.python, str(worker), str(output/'packet.json')]
        if not self.engineering_native:
            policy = output/'policy.sb'
            extra_reads = self.support_manifest['read_paths'] if self.support_manifest else []
            policy.write_text(profile([checkout, output, worker, *self.runtimes, *extra_reads], [output], self.network))
            argv = command(policy,argv)
        started, tic = now(), time.monotonic()
        reason = None; process = None
        with (output/'stdout.log').open('xb') as stdout, (output/'stderr.log').open('xb') as stderr:
            try:
                process = subprocess.Popen(argv,cwd=output,env=safe_env(output),stdout=stdout,stderr=stderr,start_new_session=True)
                while process.poll() is None:
                    if time.monotonic()-tic>self.timeout:
                        reason='unclassified_timeout'; break
                    if sum(p.stat().st_size for p in output.glob('*.log'))>1048576:
                        reason='output_limit'; break
                    time.sleep(.02)
            except OSError:
                reason='process_start_error'
            finally:
                if process:
                    try: os.killpg(process.pid,signal.SIGKILL)
                    except ProcessLookupError: pass
                    process.wait(timeout=5)
        after = tree_files(checkout)
        result = {}
        try:
            if (output/'result.json').stat().st_size>4*1024*1024:
                reason='result_output_limit'
            else:
                result=json.loads((output/'result.json').read_text())
        except (OSError,ValueError):
            reason=reason or 'missing_worker_receipt'
        if before != after or hashlib.sha256(source.read_bytes()).hexdigest()!=source_hash:
            reason='source_mutation'
        if process is not None and process.returncode and not reason:
            reason='worker_failure'
        if reason:
            result.update(status='unknown',kind=reason,valid=False,reach_verified=False,observation_verified=False)
        nested = 0
        process_accounting = 'observed_worker_only'
        if self.support_manifest:
            receipt = output / 'c-support' / 'receipt.json'
            try:
                support = json.loads(receipt.read_text())
                nested = support['process_count']
                if (type(nested) is not int or not 0 <= nested <= 4 or
                        nested != len(support['processes'])):
                    raise ValueError('Invalid helper process receipt')
                result['execution_support'] = support
                process_accounting = 'observed_helper_launch_attempts'
            except (OSError, ValueError, KeyError, TypeError):
                # Missing receipt after timeout is not zero usage. Reserve and
                # charge the complete bound so the shared ceiling cannot grow.
                nested = 4
                process_accounting = 'conservative_missing_helper_receipt_upper_bound'
            self.processes += nested
        result.update(id=str(uuid.uuid4()),record_type='execution',producer='script',timestamp=now(),
            started_at=started,ended_at=now(),elapsed_seconds=time.monotonic()-tic,
            candidate_id=code_version,code_version=code_version,repeat=repeat,stage=stage,
            test_version_id=test.get('version_id',test.get('test_version_id')),test_sha256=source_hash,
            process_count=1+nested,process_accounting=process_accounting,
            process_count_upper_bound=self.max_processes_per_scenario,
            exit_status=process.returncode if process is not None else None,timeout=reason=='unclassified_timeout',
            argv=argv,working_directory=str(output),source_before=before,source_after=after,
            isolation='engineering_native_only' if self.engineering_native else 'macos-seatbelt-deny-default',
            stdout_path=str(output/'stdout.log'),stderr_path=str(output/'stderr.log'),
            process_id=process.pid if process is not None else None,stdout_truncated=False,stderr_truncated=False)
        for name in ('stdout','stderr'):
            p=output/(name+'.log')
            if p.stat().st_size>1048576:
                with p.open('r+b') as handle: handle.truncate(1048576)
                result[name+'_truncated']=True
            result[name]=p.read_text(errors='replace')
        (output/'execution.json').write_text(json.dumps(result,indent=2)+'\n')
        return result

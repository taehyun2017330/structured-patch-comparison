"""Python 3.9-compatible scenario worker with evidence-bound observations."""
import hashlib
import json
from pathlib import Path
import runpy
import sys
import threading
import traceback


def same_json(left, right):
    if type(left) in (int, float) and type(right) in (int, float):
        return left == right
    if type(left) != type(right):
        return False
    if isinstance(left, list):
        return len(left) == len(right) and all(same_json(a, b) for a, b in zip(left, right))
    if isinstance(left, dict):
        return left.keys() == right.keys() and all(same_json(left[k], right[k]) for k in left)
    return left == right


def main():
    packet = json.loads(Path(sys.argv[1]).read_text())
    root = Path(packet['checkout']).resolve()
    sys.path.insert(0, str(root))
    test = packet['test']
    targets = test.get('trace_targets', [])
    mappings = packet.get('resolved_trace_targets', [])
    mapped_targets = []
    for target in targets:
        matches = [row for row in mappings if row['target_id'] == target['target_id']]
        if len(matches) != 1:
            continue
        mapping = matches[0]
        source_path = (root / target['path']).resolve()
        if not source_path.is_relative_to(root) or not source_path.is_file():
            continue
        if hashlib.sha256(source_path.read_bytes()).hexdigest() != mapping.get('source_sha256'):
            continue
        if mapping.get('function_span'):
            mapped_targets.append((target, str(source_path), mapping))
    trace, observations, support_failures = [], [], []
    seen, functions_seen, operations_seen = set(), set(), set()
    counts, frame_targets, frame_operations = {}, {}, {}
    setup_frames, setup_target_ids = set(), set()
    truncated = [False]
    phase = ['scenario_import']

    def import_setup_context(frame):
        # Python may remove importlib frames from the escaping traceback. Inspect
        # the active stack at operation entry as well as project module frames.
        current = frame
        while current is not None:
            filename = current.f_code.co_filename
            module = current.f_globals.get('__name__', '')
            if filename.startswith('<frozen importlib.') or module in (
                    'importlib._bootstrap', 'importlib._bootstrap_external'):
                return True
            if (current.f_code.co_name == '<module>' and
                    Path(filename).resolve().is_relative_to(root)):
                return True
            current = current.f_back
        return False

    def tracer(frame, event, arg):
        if event not in ('line', 'call', 'return', 'exception'):
            return tracer
        if (event == 'exception' and support and isinstance(arg[1],
                (support.HelperEnvironmentError, support.HelperLimitError, support.HelperInputError))):
            failure = {'type': type(arg[1]).__name__, 'message': str(arg[1])}
            if failure not in support_failures:
                support_failures.append(failure)
        for target, target_path, mapping in mapped_targets:
            if frame.f_code.co_filename != target_path:
                continue
            if frame.f_code.co_name != target['symbol'].split('.')[-1]:
                continue
            if frame.f_code.co_firstlineno != mapping['function_span'][0]:
                continue
            key = target['target_id']
            if event == 'call' and import_setup_context(frame):
                setup_frames.add(frame)
                setup_target_ids.add(key)
            active_action = phase[0] == 'scenario_actions' and frame not in setup_frames
            if event == 'call' and active_action:
                counts[key] = counts.get(key, 0) + 1
                functions_seen.add(key)
                frame_targets.setdefault(frame, set()).add(key)
                if mapping['mapping_status'] == 'function_only':
                    seen.add(key)
            if (event == 'line' and active_action and
                    mapping['mapping_status'] == 'mapped' and frame.f_lineno in mapping['resolved_lines']):
                seen.add(key)
                operations_seen.add(key)
                frame_operations.setdefault(frame, set()).add(key)
            if len(trace) < 12000:
                row = {'target_id': key, 'event': event, 'line': frame.f_lineno,
                       'phase': 'module_initialization' if frame in setup_frames else phase[0]}
                if event == 'exception':
                    row['exception_type'] = arg[0].__name__
                trace.append(row)
            else:
                truncated[0] = True
        return tracer

    properties = {p['property_id']: p for p in test['properties']}

    def reach_evidence():
        return {'targets_reached_before_observation': sorted(seen),
                'functions_reached_before_observation': sorted(functions_seen),
                'operations_reached_before_observation': sorted(operations_seen)}

    def observe(property_id, value):
        if property_id not in properties or any(o['property_id'] == property_id for o in observations):
            raise ValueError('Unknown or duplicate observation property')
        actual = json.loads(json.dumps(value, allow_nan=False))
        prop = properties[property_id]
        observations.append({'property_id': property_id, 'actual': actual,
            'expected': prop['expected'], 'assertion': 'JSON equality',
            'passed': same_json(actual, prop['expected']),
            **reach_evidence(), 'observation_index': len(observations)})

    result = {'status': 'unknown', 'kind': 'missing_observation',
              'reach_verified': False, 'observation_verified': False}
    support = None
    try:
        if packet.get('execution_support'):
            sys.path.insert(0, str(Path(packet['execution_support']['helper_path']).parent))
            import comparison_support
            support = comparison_support
            support.configure(Path(packet['result']).parent, packet['execution_support'],
                              packet['nested_process_budget'])
        sys.settrace(tracer)
        threading.settrace(tracer)
        namespace = runpy.run_path(packet['source'], run_name='reviewed_scenario')
        phase[0] = 'scenario_actions'
        namespace['test_scenario'](observe)
        observed_ids = {o['property_id'] for o in observations}
        reach = bool(targets) and all(t['target_id'] in seen for t in targets)
        bound = observed_ids == set(properties) and all(
            bool(properties[o['property_id']].get('target_ids')) and
            set(properties[o['property_id']]['target_ids']).issubset(o['targets_reached_before_observation'])
            for o in observations)
        result.update(reach_verified=reach, observation_verified=bound)
        if reach and bound and not truncated[0]:
            result.update(status='pass' if all(o['passed'] for o in observations) else 'fail', kind='reviewed_property')
    except BaseException as error:
        # Successful operation entry alone is insufficient. The escaping error
        # must be raised by project code on the active target-operation stack.
        frames = []
        tb = error.__traceback__
        while tb:
            frames.append((tb.tb_frame, tb.tb_lineno))
            tb = tb.tb_next
        error_record = {'type': type(error).__name__, 'message': str(error), 'traceback': traceback.format_exc()}
        result.update(kind='unclassified_exception', exception=error_record)
        supported_errors = (NameError, AttributeError, TypeError, ValueError, LookupError, ArithmeticError, AssertionError)
        environmental_errors = (OSError, ImportError, MemoryError, RecursionError, SystemExit, KeyboardInterrupt)
        setup_exception = any(frame in setup_frames or import_setup_context(frame) for frame, _ in frames)
        eligible = (phase[0] == 'scenario_actions' and not setup_exception and isinstance(error, supported_errors) and
                    not isinstance(error, environmental_errors))
        exception_targets = set()
        binding = []
        if eligible:
            for index, (frame, line) in enumerate(frames):
                for target, target_path, mapping in mapped_targets:
                    key = target['target_id']
                    if key not in frame_targets.get(frame, set()) or frame is not frames[-1][0]:
                        continue
                    if mapping['mapping_status'] == 'function_only':
                        reached = True
                    else:
                        reached = (mapping['mapping_status'] == 'mapped' and
                                   key in frame_operations.get(frame, set()) and line in mapping['resolved_lines'])
                    # Checkout containment cannot distinguish production helpers
                    # from fixtures/callbacks. Require direct declared-target
                    # origin; an untraced deeper helper conservatively stays unknown.
                    project_stack = all(Path(f.f_code.co_filename).resolve().is_relative_to(root)
                                        for f, _ in frames[index:])
                    if reached and project_stack:
                        exception_targets.add(key)
                        binding.append({'target_id': key, 'path': target['path'], 'line': line,
                                        'mapping_status': mapping['mapping_status'],
                                        'origin_is_declared_target': True,
                                        'project_frames_only_after_target': True})
        failure_properties = []
        for prop in properties.values():
            bound_targets = set(prop.get('target_ids', [])) & exception_targets
            if (prop.get('requires_success') is True and bound_targets and
                    not any(o['property_id'] == prop['property_id'] for o in observations)):
                failure_properties.append(prop['property_id'])
                observations.append({'property_id': prop['property_id'],
                    'actual': {'uncaught_exception': {'type': type(error).__name__, 'message': str(error)}},
                    'expected': prop['expected'], 'assertion': 'required operation completes successfully',
                    'requires_success': True, 'passed': False, 'exception_target_ids': sorted(bound_targets),
                    **reach_evidence(), 'observation_index': len(observations)})
        result['exception_attribution'] = {'eligible_exception_class': eligible, 'phase': phase[0],
            'import_or_module_initialization': setup_exception,
            'target_ids': sorted(exception_targets), 'bindings': binding,
            'required_success_properties': failure_properties,
            'policy': 'Supported-success property; entered and reached target operation; direct declared-target exception origin; no active import/module initialization; explicit programming/contract exception classes'}
        if failure_properties and not truncated[0]:
            result.update(status='fail', kind='required_success_violation', reach_verified=True,
                          observation_verified=True)
        elif phase[0] != 'scenario_actions' or setup_exception:
            result['kind'] = 'scenario_import_or_setup_exception'
        elif isinstance(error, environmental_errors):
            result['kind'] = 'environment_or_dependency_exception'
        elif frames and not Path(frames[-1][0].f_code.co_filename).resolve().is_relative_to(root):
            result['kind'] = 'fixture_or_harness_exception'
        if support and isinstance(error, (support.HelperEnvironmentError, support.HelperLimitError, support.HelperInputError)):
            result.update(status='unknown', kind='execution_support_' + type(error).__name__,
                          reach_verified=False, observation_verified=False)
    finally:
        sys.settrace(None)
        threading.settrace(None)
    if support:
        result['execution_support'] = support.receipt()
    if support_failures:
        # Catch-and-convert fixture code must not make resource/environment
        # uncertainty look like an observed candidate failure (or a pass).
        result.update(status='unknown', kind='execution_support_' + support_failures[0]['type'],
                      reach_verified=False, observation_verified=False,
                      execution_support_failures=support_failures)
    result.update(observations=observations, trace=trace, operation_counts=counts,
        function_call_counts=counts, function_targets_reached=sorted(functions_seen),
        setup_target_ids=sorted(setup_target_ids),
        operation_targets_reached=sorted(operations_seen), target_mappings=mappings,
        all_targets_reached=bool(targets) and all(t['target_id'] in seen for t in targets),
        all_properties_observed={o['property_id'] for o in observations} == set(properties),
        trace_truncated=truncated[0],
        capture_scope='Per-version AST-mapped operations and separate function entry; no causal slicing claim',
        supported_expectation=result['status'] in ('pass', 'fail'),
        valid=result['status'] in ('pass', 'fail'))
    Path(packet['result']).write_text(json.dumps(result, allow_nan=False) + '\n')


if __name__ == '__main__':
    main()

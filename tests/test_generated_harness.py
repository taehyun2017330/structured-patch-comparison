"""Ambiguous process failures must never become patch rejection."""
import importlib.util
from pathlib import Path
import subprocess
import sys
from types import ModuleType
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]


def unexpected_symbolic_call(*args, **kwargs):
    # These tests cover process classification, never symbolic correctness.
    # TypeError cannot satisfy the RuntimeError/AssertionError checks below.
    raise TypeError('Synthetic harness tests must not call SymPy')


def load(arm):
    spec = importlib.util.spec_from_file_location('generated_' + arm, ROOT / 'experiments/003-harness-correction' / arm / 'final_tests.py')
    module = importlib.util.module_from_spec(spec)
    sympy = ModuleType('sympy')
    for name in ('ccode', 'sinc', 'symbols'):
        setattr(sympy, name, unexpected_symbolic_call)
    # Supply only the three imported names, and undo the difference harness's
    # sys.path insertion. No installed SymPy or source checkout is consulted.
    with patch.dict(sys.modules, {'sympy': sympy}), patch.object(sys, 'path', list(sys.path)):
        spec.loader.exec_module(module)
    return module


class HarnessClassificationTests(unittest.TestCase):
    def call(self, arm, module):
        if arm == 'ordinary':
            return module._run_c('compiler', 'source')
        return module._build_and_run('compiler', 'source', [0.0])

    def test_compilation_timeout_is_inconclusive(self):
        for arm in ('ordinary', 'difference'):
            module = load(arm)
            with self.subTest(arm=arm), patch.object(module.subprocess, 'run', side_effect=subprocess.TimeoutExpired('compiler', 1)):
                with self.assertRaises(RuntimeError):
                    self.call(arm, module)

    def test_execution_timeout_is_inconclusive(self):
        for arm in ('ordinary', 'difference'):
            module = load(arm)
            results = [subprocess.CompletedProcess([], 0, '', ''), subprocess.TimeoutExpired('executable', 1)]
            with self.subTest(arm=arm), patch.object(module.subprocess, 'run', side_effect=results):
                with self.assertRaises(RuntimeError):
                    self.call(arm, module)

    def test_killed_compiler_is_inconclusive(self):
        for arm in ('ordinary', 'difference'):
            module = load(arm)
            with self.subTest(arm=arm), patch.object(module.subprocess, 'run', return_value=subprocess.CompletedProcess([], -9, '', '')):
                with self.assertRaises(RuntimeError):
                    self.call(arm, module)

    def test_generated_syntax_error_is_assertion_failure(self):
        for arm in ('ordinary', 'difference'):
            module = load(arm)
            with self.subTest(arm=arm), patch.object(module.subprocess, 'run', return_value=subprocess.CompletedProcess([], 1, '', "error: use of undeclared identifier")):
                with self.assertRaises(AssertionError):
                    self.call(arm, module)

    def test_compile_only_never_launches_program(self):
        module = load('difference')
        with patch.object(module.subprocess, 'run', return_value=subprocess.CompletedProcess([], 0, '', '')) as run:
            self.assertEqual(module._build_and_run('compiler', 'source', []), [])
            self.assertEqual(run.call_count, 1)

    def test_import_restores_existing_sympy_and_search_path(self):
        existing = ModuleType('sympy')
        original_path = sys.path
        path_entries = list(sys.path)
        with patch.dict(sys.modules, {'sympy': existing}):
            for arm in ('ordinary', 'difference'):
                with self.subTest(arm=arm):
                    load(arm)
                    self.assertIs(sys.modules['sympy'], existing)
                    self.assertIs(sys.path, original_path)
                    self.assertEqual(sys.path, path_entries)

    def test_symbolic_stub_cannot_satisfy_process_failure_assertions(self):
        for arm in ('ordinary', 'difference'):
            module = load(arm)
            for name in ('ccode', 'sinc', 'symbols'):
                with self.subTest(arm=arm, name=name), self.assertRaisesRegex(
                        TypeError, 'must not call SymPy'):
                    getattr(module, name)()

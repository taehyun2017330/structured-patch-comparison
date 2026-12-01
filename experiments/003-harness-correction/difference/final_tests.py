"""Issue-supported sinc C-printer checks.
Run each test in a fresh Python process with cwd set to the target checkout.
Compiler setup errors raise RuntimeError; generated-code failures assert.
No candidate output is used as an expected result.
"""
from functools import lru_cache
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.getcwd())
from sympy import ccode, sinc, symbols


_DRIVER = r"""
int main(int argc, char **argv) {
    int i;
    for (i = 1; i < argc; ++i) {
        double x = strtod(argv[i], 0);
        printf("%.17g\n", generated(x));
    }
    return 0;
}
"""


def _source(expression_code, declarations=""):
    return ("#include <math.h>\n#include <stdio.h>\n#include <stdlib.h>\n"
            "double generated(double x) {\n" + declarations +
            "return " + expression_code + ";\n}\n" + _DRIVER)


def _failure(message, control):
    if control:
        raise RuntimeError("Compiler/environment control failed: " + message)
    raise AssertionError(message)


def _build_and_run(compiler, source, inputs, control=False):
    with tempfile.TemporaryDirectory(prefix="sinc-final-") as temporary:
        path = Path(temporary)
        src, exe = path/"generated.c", path/"generated"
        src.write_text(source)
        try:
            build = subprocess.run(
                [compiler, "-std=c99", "-Werror=implicit-function-declaration",
                 str(src), "-lm", "-o", str(exe)],
                capture_output=True, text=True, timeout=20)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise RuntimeError("Compiler could not be run reliably: " + str(exc)) from exc
        if build.returncode < 0:
            raise RuntimeError("Compiler terminated by signal")
        if build.returncode:
            _failure("Generated C did not compile/link: " + build.stderr[:4000], control)
        if not inputs:
            return []  # Compile-only test does not execute the program.
        try:
            run = subprocess.run([str(exe)] + [repr(value) for value in inputs],
                                 capture_output=True, text=True, timeout=5)
        except OSError as exc:
            raise RuntimeError("Compiled executable could not be launched: " + str(exc)) from exc
        except subprocess.TimeoutExpired as exc:
            raise RuntimeError("Compiled program timed out; outcome is inconclusive: " + str(exc)) from exc
        if run.returncode:
            raise RuntimeError("Compiled program terminated abnormally; outcome is inconclusive: %s: %s" %
                               (run.returncode, run.stderr[:2000]))
        try:
            values = [float(line) for line in run.stdout.splitlines()]
        except ValueError:
            _failure("Program did not return parseable floating-point values", control)
        if len(values) != len(inputs):
            _failure("Program returned an unexpected number of values", control)
        return values


@lru_cache(maxsize=1)
def _checked_compiler():
    compiler = shutil.which("clang")
    if compiler is None:
        raise RuntimeError("clang is unavailable; C assertions cannot be evaluated")
    # Handwritten infrastructure control: independent of SymPy printers.
    inputs = [-2.0, 0.0, 1.0]
    values = _build_and_run(compiler, _source("x != 0.0 ? sin(x)/x : 1.0"),
                            inputs, control=True)
    expected = [math.sin(-2.0)/-2.0, 1.0, math.sin(1.0)]
    if any(not math.isfinite(actual) or
           not math.isclose(actual, wanted, rel_tol=1e-12, abs_tol=1e-12)
           for actual, wanted in zip(values, expected)):
        raise RuntimeError("Handwritten C control returned incorrect numeric values")
    return compiler


def _evaluate(expression, inputs):
    compiler = _checked_compiler()
    try:
        constants, unsupported, text = ccode(expression, human=False)
    except Exception as exc:
        raise AssertionError("ccode raised for a sinc expression: " + str(exc)) from exc
    # Honor the documented number-symbol declaration metadata without requiring
    # any specific expansion, token spelling, parentheses, or whitespace.
    declarations = "".join("const double %s = %s;\n" % (symbol, value)
                           for symbol, value in sorted(constants, key=lambda item: str(item[0])))
    return _build_and_run(compiler, _source(text, declarations), inputs)


def test_sinc_is_reported_supported():
    x = symbols("x")
    for expression in (sinc(x), sinc(x + 1)):
        try:
            _, unsupported, _ = ccode(expression, human=False)
        except Exception as exc:
            raise AssertionError("ccode raised for a sinc expression: " + str(exc)) from exc
        assert not unsupported, "sinc remained in the documented unsupported collection"


def test_sinc_emits_compilable_c():
    x = symbols("x")
    # Empty input list checks compilation/linking only, without claiming a
    # mathematical value from a failed build or an unexecuted function.
    _evaluate(sinc(x), [])


def test_sinc_runtime_zero_is_one():
    x = symbols("x")
    actual = _evaluate(sinc(x), [0.0])[0]
    assert math.isfinite(actual), "sinc at runtime zero must be finite"
    assert math.isclose(actual, 1.0, rel_tol=0.0, abs_tol=1e-12)


def test_sinc_runtime_arguments_match_definition():
    x = symbols("x")
    inputs = [-2.0, -1.0, 0.0, 1.0, 2.0]
    for expression, shift in ((sinc(x), 0.0), (sinc(x + 1), 1.0)):
        values = _evaluate(expression, inputs)
        for value, actual in zip(inputs, values):
            argument = value + shift
            expected = 1.0 if argument == 0.0 else math.sin(argument)/argument
            assert math.isfinite(actual), "sinc must be finite at these tested arguments"
            assert math.isclose(actual, expected, rel_tol=1e-12, abs_tol=1e-12), (
                "sinc argument %r produced %r instead of %r" % (argument, actual, expected))

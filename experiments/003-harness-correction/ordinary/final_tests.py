"""Issue-derived semantic C-printer tests; no candidate-specific expectations.

Run/import with the repository under test on sys.path. A hand-written C
control distinguishes compiler setup problems from generated-code failures.
"""
from functools import lru_cache
import math
from pathlib import Path
import shutil
import subprocess
import tempfile

from sympy import ccode, sinc, symbols


_SAMPLES = (0.0, -0.5, 0.25, -1.0, 2.0)


def _problem(message, setup):
    if setup:
        raise RuntimeError(message)
    raise AssertionError(message)


def _run_c(compiler, source, setup=False):
    try:
        with tempfile.TemporaryDirectory(prefix="sinc-semantic-test-") as directory:
            source_path = Path(directory) / "check.c"
            executable_path = Path(directory) / "check"
            source_path.write_text(source)
            try:
                built = subprocess.run(
                    [compiler, "-std=c99", "-Werror=implicit-function-declaration",
                     str(source_path), "-lm", "-o", str(executable_path)],
                    capture_output=True, text=True, timeout=8,
                )
            except subprocess.TimeoutExpired:
                raise RuntimeError("C compilation timed out; outcome is inconclusive")
            if built.returncode < 0:
                raise RuntimeError("Compiler terminated by signal")
            if built.returncode:
                _problem("C compilation failed:\n" + built.stderr +
                         "\nC source:\n" + source, setup)
            try:
                ran = subprocess.run(
                    [str(executable_path)], capture_output=True, text=True, timeout=2,
                )
            except subprocess.TimeoutExpired:
                raise RuntimeError("C execution timed out; outcome is inconclusive")
            if ran.returncode:
                raise RuntimeError("C execution terminated abnormally; outcome is inconclusive: " + ran.stderr)
            return ran.stdout
    except OSError as exc:
        raise RuntimeError("Compiler/filesystem/executable setup failed: " + str(exc))


def _program(body, samples, preamble=""):
    inputs = ", ".join(repr(value) for value in samples)
    return (
        "#include <math.h>\n#include <stdio.h>\n" + preamble + "\n"
        "static double generated(double x) {\n" + body + "\n}\n"
        "int main(void) {\n"
        "  double inputs[] = {" + inputs + "};\n"
        "  for (unsigned i = 0; i < sizeof(inputs)/sizeof(inputs[0]); ++i)\n"
        '    printf("%.17g\\n", generated(inputs[i]));\n'
        "  return 0;\n}\n"
    )


def _values(output, count, setup=False):
    try:
        values = [float(line) for line in output.splitlines()]
    except ValueError:
        _problem("C program did not emit numeric lines: " + repr(output), setup)
    if len(values) != count:
        _problem("C program emitted an unexpected number of values: " + repr(output), setup)
    return values


@lru_cache(maxsize=1)
def _compiler():
    compiler = shutil.which("clang")
    if compiler is None:
        raise RuntimeError("clang is required for these semantic C-printer tests")
    # This control is independent of all SymPy printers and relation handling.
    source = _program("return x == 0.0 ? 1.0 : sin(x)/x;", _SAMPLES)
    values = _values(_run_c(compiler, source, setup=True), len(_SAMPLES), setup=True)
    expected = [_sinc(value) for value in _SAMPLES]
    if not _close(values, expected):
        raise RuntimeError("Hand-written standard-C control produced incorrect values")
    return compiler


def _sinc(value):
    return 1.0 if value == 0.0 else math.sin(value) / value


def _close(actual, expected):
    return len(actual) == len(expected) and all(
        math.isfinite(got) and math.isclose(got, want, rel_tol=1e-12, abs_tol=1e-12)
        for got, want in zip(actual, expected)
    )


def _check_case(expression, expected, assignment=False, settings=None, preamble=""):
    compiler = _compiler()
    options = dict(settings or {})
    if assignment:
        options["assign_to"] = "result"
    constants, unsupported, printed = ccode(expression, human=False, **options)
    declarations = "".join("const double %s = %s;\n" % (symbol, value)
                           for symbol, value in sorted(constants, key=lambda item: str(item[0])))
    if assignment:
        body = declarations + "double result = NAN;\n" + printed + "\nreturn result;"
    else:
        body = declarations + "return " + printed + ";"
    output = _run_c(compiler, _program(body, _SAMPLES, preamble))
    values = _values(output, len(_SAMPLES))
    assert _close(values, expected), (
        "Generated C has incorrect sinc semantics", str(expression), values, expected
    )
    assert not unsupported, ("Supported sinc emission must not report unsupported expressions", unsupported)


def test_sinc_expression():
    x = symbols("x")
    _check_case(sinc(x), [_sinc(value) for value in _SAMPLES])


def test_sinc_argument_and_composition():
    x = symbols("x")
    _check_case(sinc(2*x + 1), [_sinc(2*value + 1) for value in _SAMPLES])
    _check_case(1 + sinc(x), [1 + _sinc(value) for value in _SAMPLES])


def test_sinc_assignment():
    x = symbols("x")
    _check_case(sinc(x), [_sinc(value) for value in _SAMPLES], assignment=True)


def test_sinc_custom_function_mapping():
    x = symbols("x")
    # A deliberately distinct implementation verifies that the requested C
    # function is actually called without requiring exact printer formatting.
    _check_case(
        sinc(x), [17.0 + 2.0*value for value in _SAMPLES],
        settings={"user_functions": {"sinc": "custom_sinc"}},
        preamble="static double custom_sinc(double x) { return 17.0 + 2.0*x; }",
    )

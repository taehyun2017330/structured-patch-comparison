SHARED NATIVE C EXECUTION HELPER v1
Public source_id: shared-c-execution-helper-v1

This helper is available identically to issue-only, candidate-aware, structured
generation, and their reviewers. It executes actual C11 with the frozen local
Clang toolchain. It contains no project-specific inputs, expected values, repair,
or correctness oracle. Use public issue/documentation evidence to justify every
expected result. Candidate agreement, a helper result, or successful compilation
does not by itself establish an expectation.

API available inside test_scenario(observe):
    from comparison_support import evaluate_c, run_c

evaluate_c(expression, rows, ctype='double') evaluates one scalar C expression
for 1..32 argument dictionaries in ONE compilation/program run. Dictionary keys
are C variable names and values are finite Python integers/floats. Every row must
have the same keys. ctype is 'double' or 'long double'. Inputs are converted to
round-tripping decimal floating literals and declared with that type. To study
long-double precision beyond Python-float inputs, put explicit C long-double
literals in the expression or use run_c. The expression is inserted unchanged,
not translated into Python. stdio.h, math.h, stdbool.h, float.h and stdint.h are
included; C math functions are linked. Compilation uses -std=c11 -O0
-fno-fast-math. Define no external file, network, or package dependencies.

The result is a dictionary with:
  ok: True only for successful compilation and zero program exit status.
  status: 'completed', 'compile_error', or 'program_error'.
  values: numeric observations, or None when compilation/execution failed.
    Non-finite observations remain strings such as 'inf', '-inf', or 'nan'.
  value_text: native %.21Lg output strings, preserving more precision than the
    convenience Python-float conversion. None when compilation/execution failed.
  stdout, stderr, exit_status: raw program observations (compiler diagnostics on
    compile_error). compile and run contain separate argv, status, source hash,
    output/log paths, timing and exit-status records.

Generic example, with a separately justified arithmetic expectation:
    import math
    from comparison_support import evaluate_c
    def test_scenario(observe):
        # In a real test, obtain expression from the public project operation.
        expression = 'x * x'
        result = evaluate_c(expression, [{'x': 3.0}, {'x': -2.0}])
        correct = result['ok'] and all(
            isinstance(actual, (int, float)) and
            math.isclose(actual, expected, rel_tol=1e-12, abs_tol=1e-12)
            for actual, expected in zip(result['values'], [9.0, 4.0]))
        observe('arithmetic', correct)
This is an API example, not an admissible project test by itself: an admitted
test must call and trace the relevant public project operation, and justify its
inputs, numeric tolerance and expected behavior from permitted public evidence.
Observe numeric behavior instead of comparing code formatting or requiring one
equivalent implementation structure. Test both branches of a C conditional by
putting different numeric argument rows into the same helper call.

run_c(source) compiles and runs one complete C11 program. Its result has the same
fields except values/value_text. The caller controls main, declarations and
printing, and is responsible for a valid supported fixture. source is limited to
64 KiB. evaluate_c expression is limited to 32 KiB. The helper never rewrites C.

Every helper call first compiles and executes a harmless fixed compiler control
with the same headers, compiler flags and math library. Only after this control
passes can a generated program's ordinary compiler diagnostic be returned as
compile_error. A review may justify observing ok=False as a supported-operation
failure; it must establish that the fixture itself is valid and the generated
C is the observed output of the relevant project operation. Control success
does not independently prove the scenario's semantics or its expected result.

Exactly ONE batched helper call is allowed per scenario. It has a maximum of four
nested subprocess launches: control compile/run, scenario compile/run. Together
with the Python worker this costs at most five process slots. Each compile has a
6-second timeout, each program a 2-second timeout, and each subprocess a 256-KiB
output limit. Raw sources, compiler/program outputs and process receipts are
retained under the worker's c-support directory. Writes remain in that worker's
output directory; external network access and private project/evaluator reads
are denied by the worker's OS sandbox.
Process slots count controlled worker/compiler-driver/program launch attempts;
compiler-internal descendants (for example its linker) are not separately
counted. They inherit the OS boundary and worker process group, which is killed
when the worker ends or times out. This is not a count of every OS descendant.

HelperEnvironmentError means missing/changed compiler, failed compiler control,
process startup failure, infrastructure diagnostics or signal termination with
unclassified cause. HelperLimitError means a time/output/process/call limit.
HelperInputError means malformed helper input or unexpected scalar output.
Let these exceptions propagate: the worker records UNKNOWN, never a candidate
failure, for all three classes. Do not catch them and convert them to False.
The worker also detects these exceptions when caught inside a scenario and
keeps the execution UNKNOWN.
Ordinary nonzero C program exits are returned as program_error; a supported
expectation is still required. C undefined behavior, unsupported language
constructs and a broken fixture cannot supply a justified candidate rejection.

Trace public function entry separately from any optional changed-operation
claim. Use a public entry function with empty trace-target lines for behavioral
reach when valid implementations may take different internal branches. Empty
lines claim function reach only, never execution of a particular changed line.
An operation target with explicit lines must actually execute its separately
mapped statement; failure to reach it remains UNKNOWN. The helper adds no trace
claims and weakens none of these observation requirements.

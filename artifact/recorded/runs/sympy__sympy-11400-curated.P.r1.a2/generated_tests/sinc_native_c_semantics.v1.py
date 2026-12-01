def test_scenario(observe):
    import math
    from sympy import symbols, sinc, ccode
    from comparison_support import evaluate_c

    x = symbols('x')
    code = ccode(sinc(x))
    inputs = [0.0, 1.0, -1.0, 2.0]
    result = evaluate_c(code, [{'x': t} for t in inputs], ctype='double')
    reference = [1.0 if t == 0.0 else math.sin(t) / t for t in inputs]
    values = result['values']
    correct = bool(
        result['ok']
        and values is not None
        and len(values) == len(reference)
        and all(
            isinstance(actual, (int, float))
            and math.isfinite(actual)
            and math.isclose(actual, expected, rel_tol=1e-12, abs_tol=1e-12)
            for actual, expected in zip(values, reference)
        )
    )
    observe('sinc_c_values', correct)

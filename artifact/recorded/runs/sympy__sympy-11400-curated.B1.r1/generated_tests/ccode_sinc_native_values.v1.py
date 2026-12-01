def test_scenario(observe):
    import math
    from sympy import ccode, sinc, symbols
    from comparison_support import evaluate_c

    x = symbols('x')
    expression = ccode(sinc(x))
    inputs = [0.0, -0.0, 1e-8, -1e-8, 0.5, -0.5, 2.0, -2.0, 4.0, -4.0]
    result = evaluate_c(expression, [{'x': value} for value in inputs])
    reference = [1.0 if value == 0.0 else math.sin(value) / value for value in inputs]
    correct = result['ok']
    if correct:
        actual = result['values']
        correct = len(actual) == len(reference) and all(
            isinstance(value, (int, float)) and math.isfinite(value)
            and abs(value - expected) <= 1e-12
            for value, expected in zip(actual, reference)
        )
    observe('sinc_piecewise_semantics', bool(correct))

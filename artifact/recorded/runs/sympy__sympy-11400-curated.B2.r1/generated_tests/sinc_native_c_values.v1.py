def test_scenario(observe):
    import math
    from sympy import ccode, sinc, symbols
    from comparison_support import evaluate_c

    x = symbols('x')
    expression = ccode(sinc(x))
    inputs = [0.0, 1.0, -2.0, 0.5]
    reference = [1.0 if value == 0.0 else math.sin(value) / value for value in inputs]
    result = evaluate_c(expression, [{'x': value} for value in inputs])
    correct = False
    if result['ok']:
        values = result['values']
        correct = len(values) == len(reference) and all(
            isinstance(actual, (int, float)) and math.isfinite(actual)
            and abs(actual - expected) <= 1e-12 * max(1.0, abs(expected))
            for actual, expected in zip(values, reference)
        )
    observe('sinc_numeric_semantics', correct)

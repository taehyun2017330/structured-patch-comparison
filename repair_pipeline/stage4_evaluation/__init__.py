"""Independent evaluation, invoked only after stage 3 locks a selection."""

from .comparison import aggregate, evaluate_comparison
from .evaluator import EvaluationError, evaluate

__all__ = ["EvaluationError", "evaluate", "aggregate", "evaluate_comparison"]

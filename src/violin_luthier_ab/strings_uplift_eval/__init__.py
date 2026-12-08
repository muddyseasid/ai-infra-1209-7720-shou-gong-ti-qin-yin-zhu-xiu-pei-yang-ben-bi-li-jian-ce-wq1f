"""Treatment uplift estimation with Welch confidence intervals and empty-arm guards."""

from violin_luthier_ab.strings_uplift_eval.contracts import (
    ArmOutcomeSeries,
    UpliftEvaluationResult,
)
from violin_luthier_ab.strings_uplift_eval.service import (
    compute_welch_uplift,
    evaluate_stratified_uplift,
    summarize_series_welford,
)

__all__ = [
    "ArmOutcomeSeries",
    "UpliftEvaluationResult",
    "compute_welch_uplift",
    "evaluate_stratified_uplift",
    "summarize_series_welford",
]

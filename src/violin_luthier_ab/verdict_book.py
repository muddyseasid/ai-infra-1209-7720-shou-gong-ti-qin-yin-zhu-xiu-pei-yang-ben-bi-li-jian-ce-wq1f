"""Compatibility alias for the consolidated verdict book package."""

from violin_luthier_ab.monitoring_verdict import (
    DISPOSITION_PENDING_REVIEW,
    DISPOSITION_RELEASE,
    DISPOSITION_STOP_REPAIR,
    VerdictBook,
    VerdictRecord,
    adjudicate_scope_verdict,
    evaluate_monitoring_fleet,
    load_verdict_book,
)

__all__ = [
    "DISPOSITION_PENDING_REVIEW",
    "DISPOSITION_RELEASE",
    "DISPOSITION_STOP_REPAIR",
    "VerdictBook",
    "VerdictRecord",
    "adjudicate_scope_verdict",
    "evaluate_monitoring_fleet",
    "load_verdict_book",
]

"""Quant-Harness DQC (Data Quality Control) deterministic issue governance.

Zero-coupling contract layer: this package MUST NOT import any module from
Quant-Platform. All communication with Quant-Platform happens strictly via
$QUANT_DATA_ROOT/dqc/issues.jsonl (read-only), issue_updates.jsonl (append-only),
and subprocess CLI invocations.
"""

from dqc.contract import (
    CATEGORIES,
    SEVERITIES,
    STATUSES,
    SUGGESTED_ACTIONS,
    TERMINAL_STATUSES,
    DQCIssue,
    DQCIssueUpdate,
    MonitorState,
    append_issue_update,
    load_dispatched_today,
    load_effective_issues,
    rebuild_monitor_state,
)
from dqc.dispatcher import DispatchSummary, dispatch_issues
from dqc.investigate import InvestigationResult, run_investigation
from dqc.refetch import RefetchResult, execute_refetch

__all__ = [
    "CATEGORIES",
    "SEVERITIES",
    "STATUSES",
    "SUGGESTED_ACTIONS",
    "TERMINAL_STATUSES",
    "DQCIssue",
    "DQCIssueUpdate",
    "MonitorState",
    "DispatchSummary",
    "InvestigationResult",
    "RefetchResult",
    "append_issue_update",
    "load_dispatched_today",
    "load_effective_issues",
    "rebuild_monitor_state",
    "dispatch_issues",
    "execute_refetch",
    "run_investigation",
]

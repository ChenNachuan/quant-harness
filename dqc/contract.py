"""Shared DQC file contract, schema validation, and append-only state merging.

Hard concurrency & zero-coupling invariants:
1. Quant-Platform is the SOLE writer of $QUANT_DATA_ROOT/dqc/issues.jsonl.
2. Quant-Harness is the SOLE writer of $QUANT_DATA_ROOT/dqc/issue_updates.jsonl
   (append-only, guarded by fcntl.flock).
3. monitor_state.json is a rebuildable derived cache, NOT a source of truth;
   if missing or corrupted it can be reconstructed from issues.jsonl history.
"""

from __future__ import annotations

import datetime as _dt
import fcntl
import json
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

CATEGORIES = ("data_repair", "quality_tracking", "caliber_review", "coverage_alert")
SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW")
SUGGESTED_ACTIONS = ("refetch", "backfill", "investigate", "monitor", "exempt")
STATUSES = ("open", "auto_resolved", "manually_resolved", "exempted")
TERMINAL_STATUSES = ("auto_resolved", "manually_resolved", "exempted")

REQUIRED_ISSUE_FIELDS = (
    "issue_id",
    "run_id",
    "created_at",
    "asset_type",
    "trade_date",
    "source",
    "category",
    "severity",
    "rule_id",
    "rule_name",
    "description",
    "suggested_action",
    "action_params",
    "status",
)


def dqc_dir(data_root: Path) -> Path:
    return data_root / "dqc"


def issues_path(data_root: Path) -> Path:
    return dqc_dir(data_root) / "issues.jsonl"


def updates_path(data_root: Path) -> Path:
    return dqc_dir(data_root) / "issue_updates.jsonl"


def monitor_state_path(data_root: Path) -> Path:
    return dqc_dir(data_root) / "monitor_state.json"


def exemptions_pending_path(data_root: Path) -> Path:
    return dqc_dir(data_root) / "exemptions_pending.jsonl"


@dataclass
class DQCIssue:
    issue_id: str
    run_id: str
    created_at: str
    asset_type: str
    trade_date: str
    source: str
    category: str
    severity: str
    rule_id: str
    rule_name: str
    description: str
    suggested_action: str
    action_params: dict[str, Any]
    status: str
    secondary_source: str | None = None
    failing_rate: float | None = None
    failing_count: int | None = None
    total_rows: int | None = None
    sample_tickers: list[str] = field(default_factory=list)
    max_abs_diff: float | None = None
    resolved_at: str | None = None
    resolution: str | None = None

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "DQCIssue":
        if not isinstance(raw, dict):
            raise ValueError("DQCIssue payload must be a JSON object")
        missing = [k for k in REQUIRED_ISSUE_FIELDS if k not in raw or raw[k] is None]
        if missing:
            raise ValueError(f"DQCIssue missing required fields: {missing}")

        category = str(raw["category"])
        if category not in CATEGORIES:
            raise ValueError(f"Invalid category {category!r}; expected one of {CATEGORIES}")

        severity = str(raw["severity"])
        if severity not in SEVERITIES:
            raise ValueError(f"Invalid severity {severity!r}; expected one of {SEVERITIES}")

        action = str(raw["suggested_action"])
        if action not in SUGGESTED_ACTIONS:
            raise ValueError(
                f"Invalid suggested_action {action!r}; expected one of {SUGGESTED_ACTIONS}"
            )

        status = str(raw["status"])
        if status not in STATUSES:
            raise ValueError(f"Invalid status {status!r}; expected one of {STATUSES}")

        action_params = raw["action_params"]
        if not isinstance(action_params, dict):
            raise ValueError("action_params must be a JSON object")

        sample_tickers = raw.get("sample_tickers")
        if sample_tickers is None:
            sample_tickers = []
        elif not isinstance(sample_tickers, list):
            raise ValueError("sample_tickers must be a list")

        return cls(
            issue_id=str(raw["issue_id"]),
            run_id=str(raw["run_id"]),
            created_at=str(raw["created_at"]),
            asset_type=str(raw["asset_type"]),
            trade_date=str(raw["trade_date"]),
            source=str(raw["source"]),
            secondary_source=raw.get("secondary_source"),
            category=category,
            severity=severity,
            rule_id=str(raw["rule_id"]),
            rule_name=str(raw["rule_name"]),
            description=str(raw["description"]),
            failing_rate=raw.get("failing_rate"),
            failing_count=raw.get("failing_count"),
            total_rows=raw.get("total_rows"),
            sample_tickers=[str(t) for t in sample_tickers],
            max_abs_diff=raw.get("max_abs_diff"),
            suggested_action=action,
            action_params=dict(action_params),
            status=status,
            resolved_at=raw.get("resolved_at"),
            resolution=raw.get("resolution"),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass
class DQCIssueUpdate:
    issue_id: str
    status: str
    updated_at: str
    resolved_at: str | None = None
    resolution: str | None = None
    dispatched_action: str | None = None
    dispatch_date: str | None = None
    detail: dict[str, Any] | None = None

    def __post_init__(self) -> None:
        if not self.issue_id:
            raise ValueError("issue_id is required")
        if self.status not in STATUSES:
            raise ValueError(f"Invalid status {self.status!r}; expected one of {STATUSES}")

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> "DQCIssueUpdate":
        if not isinstance(raw, dict):
            raise ValueError("DQCIssueUpdate payload must be a JSON object")
        return cls(
            issue_id=str(raw["issue_id"]),
            status=str(raw["status"]),
            updated_at=str(raw["updated_at"]),
            resolved_at=raw.get("resolved_at"),
            resolution=raw.get("resolution"),
            dispatched_action=raw.get("dispatched_action"),
            dispatch_date=raw.get("dispatch_date"),
            detail=raw.get("detail"),
        )

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _read_jsonl_lines(path: Path) -> tuple[list[dict[str, Any]], list[str]]:
    if not path.is_file():
        return [], []
    records: list[dict[str, Any]] = []
    warnings: list[str] = []
    with path.open("r", encoding="utf-8") as fh:
        for lineno, line in enumerate(fh, start=1):
            stripped = line.strip()
            if not stripped:
                continue
            try:
                obj = json.loads(stripped)
            except json.JSONDecodeError as exc:
                warnings.append(f"{path.name}:{lineno}: malformed JSON ({exc})")
                continue
            if not isinstance(obj, dict):
                warnings.append(f"{path.name}:{lineno}: expected JSON object")
                continue
            records.append(obj)
    return records, warnings


def load_effective_issues(data_root: Path) -> tuple[list[DQCIssue], list[str]]:
    """Read issues.jsonl and merge latest status per issue_id from issue_updates.jsonl."""
    raw_issues, warnings = _read_jsonl_lines(issues_path(data_root))
    raw_updates, update_warnings = _read_jsonl_lines(updates_path(data_root))
    warnings.extend(update_warnings)

    latest_updates: dict[str, DQCIssueUpdate] = {}
    for idx, raw in enumerate(raw_updates, start=1):
        try:
            upd = DQCIssueUpdate.from_dict(raw)
        except (KeyError, ValueError) as exc:
            warnings.append(f"issue_updates.jsonl#{idx}: invalid update ({exc})")
            continue
        latest_updates[upd.issue_id] = upd

    issues_by_id: dict[str, DQCIssue] = {}
    ordered_ids: list[str] = []
    for idx, raw in enumerate(raw_issues, start=1):
        try:
            issue = DQCIssue.from_dict(raw)
        except ValueError as exc:
            warnings.append(f"issues.jsonl#{idx}: invalid issue ({exc})")
            continue
        if issue.issue_id not in issues_by_id:
            ordered_ids.append(issue.issue_id)
        issues_by_id[issue.issue_id] = issue

    effective: list[DQCIssue] = []
    for iid in ordered_ids:
        issue = issues_by_id[iid]
        upd = latest_updates.get(iid)
        if upd is not None:
            issue.status = upd.status
            if upd.resolved_at is not None:
                issue.resolved_at = upd.resolved_at
            if upd.resolution is not None:
                issue.resolution = upd.resolution
        effective.append(issue)

    return effective, warnings


def load_dispatched_today(data_root: Path, today_str: str) -> set[str]:
    """Return issue_ids already dispatched on `today_str` (YYYY-MM-DD) for idempotency."""
    raw_updates, _ = _read_jsonl_lines(updates_path(data_root))
    dispatched: set[str] = set()
    for raw in raw_updates:
        try:
            upd = DQCIssueUpdate.from_dict(raw)
        except (KeyError, ValueError):
            continue
        if upd.dispatch_date == today_str and upd.dispatched_action:
            dispatched.add(upd.issue_id)
    return dispatched


def append_jsonl_locked(path: Path, payload: dict[str, Any]) -> None:
    """Append one JSON object line to `path` under an exclusive advisory flock."""
    path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(payload, ensure_ascii=False) + "\n"
    with path.open("a", encoding="utf-8") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            fh.write(line)
            fh.flush()
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


def append_issue_update(data_root: Path, update: DQCIssueUpdate) -> None:
    """Append a status/dispatch update to $QUANT_DATA_ROOT/dqc/issue_updates.jsonl."""
    append_jsonl_locked(updates_path(data_root), update.to_dict())


def rebuild_monitor_state(issues: list[DQCIssue]) -> dict[str, dict[str, Any]]:
    """Deterministically reconstruct monitor_state from issues.jsonl history.

    monitor_state.json is a derived cache, not a source of truth. Grouping is
    keyed by `f"{asset_type}:{rule_id}"` over issues with `suggested_action == "monitor"`.
    """
    grouped: dict[str, set[str]] = {}
    for issue in issues:
        if issue.suggested_action != "monitor":
            continue
        key = f"{issue.asset_type}:{issue.rule_id}"
        grouped.setdefault(key, set()).add(issue.trade_date)

    state: dict[str, dict[str, Any]] = {}
    for key, date_set in grouped.items():
        dates = sorted(date_set)
        streak = _compute_trailing_streak(dates)
        state[key] = {
            "dates": dates,
            "last_trade_date": dates[-1],
            "consecutive_days": streak,
        }
    return state


def _compute_trailing_streak(sorted_dates: list[str]) -> int:
    """Count trailing consecutive trigger days allowing up to 3-day weekend gaps."""
    if not sorted_dates:
        return 0
    streak = 1
    for i in range(len(sorted_dates) - 1, 0, -1):
        try:
            d_curr = _dt.date.fromisoformat(sorted_dates[i])
            d_prev = _dt.date.fromisoformat(sorted_dates[i - 1])
        except ValueError:
            break
        delta = (d_curr - d_prev).days
        # 1 = next calendar day; 2-3 = weekend gap (Fri -> Mon)
        if 1 <= delta <= 3:
            streak += 1
        else:
            break
    return streak


class MonitorState:
    """Derived cache tracking consecutive trigger days per (asset_type, rule_id)."""

    def __init__(self, data_root: Path, state: dict[str, dict[str, Any]] | None = None):
        self.data_root = data_root
        self.path = monitor_state_path(data_root)
        self.state: dict[str, dict[str, Any]] = state if state is not None else {}

    @classmethod
    def load_or_rebuild(
        cls, data_root: Path, issues: list[DQCIssue]
    ) -> "MonitorState":
        path = monitor_state_path(data_root)
        if path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    return cls(data_root, loaded)
            except (json.JSONDecodeError, OSError):
                pass
        return cls(data_root, rebuild_monitor_state(issues))

    def record_trigger(self, asset_type: str, rule_id: str, trade_date: str) -> int:
        key = f"{asset_type}:{rule_id}"
        entry = self.state.get(key) or {"dates": [], "consecutive_days": 0}
        dates = sorted(set(entry.get("dates") or []) | {trade_date})
        dates_up_to = [d for d in dates if d <= trade_date]
        streak_as_of = _compute_trailing_streak(dates_up_to)
        self.state[key] = {
            "dates": dates,
            "last_trade_date": dates[-1],
            "consecutive_days": _compute_trailing_streak(dates),
        }
        return streak_as_of

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(self.state, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        tmp.replace(self.path)

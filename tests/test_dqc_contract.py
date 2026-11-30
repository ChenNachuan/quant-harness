"""Unit tests for dqc.contract: schema validation, merge semantics, and derived monitor cache."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from dqc.contract import (
    DQCIssue,
    DQCIssueUpdate,
    MonitorState,
    append_issue_update,
    dqc_dir,
    issues_path,
    load_dispatched_today,
    load_effective_issues,
    monitor_state_path,
    rebuild_monitor_state,
)


def _sample_issue(**overrides) -> dict:
    base = {
        "issue_id": "DQC-20261130-bars_daily-L01-a3f2",
        "run_id": "run-20261130-01",
        "created_at": "2026-11-30T16:10:00+08:00",
        "asset_type": "bars_daily",
        "trade_date": "2026-11-30",
        "source": "straightflush",
        "secondary_source": "qdc",
        "category": "data_repair",
        "severity": "CRITICAL",
        "rule_id": "L01",
        "rule_name": "price_positive",
        "description": "negative price rows",
        "failing_rate": 0.15,
        "failing_count": 750,
        "total_rows": 5000,
        "sample_tickers": ["600519.SH"],
        "max_abs_diff": None,
        "suggested_action": "refetch",
        "action_params": {
            "asset_type": "bars_daily",
            "trade_date": "2026-11-30",
            "retry_source": "straightflush",
            "fallback_source": "qdc",
        },
        "status": "open",
        "resolved_at": None,
        "resolution": None,
    }
    base.update(overrides)
    return base


class TestDQCContract(unittest.TestCase):
    def test_valid_issue_roundtrip(self) -> None:
        raw = _sample_issue()
        issue = DQCIssue.from_dict(raw)
        self.assertEqual(issue.issue_id, raw["issue_id"])
        self.assertEqual(issue.to_dict()["suggested_action"], "refetch")

    def test_invalid_enum_rejected(self) -> None:
        with self.assertRaises(ValueError):
            DQCIssue.from_dict(_sample_issue(suggested_action="drop_table"))
        with self.assertRaises(ValueError):
            DQCIssue.from_dict(_sample_issue(category="unknown_cat"))
        with self.assertRaises(ValueError):
            DQCIssue.from_dict(_sample_issue(severity="WARN"))

    def test_merge_issue_updates_and_malformed_tolerance(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            ip = issues_path(root)
            ip.parent.mkdir(parents=True, exist_ok=True)
            ip.write_text(
                json.dumps(_sample_issue(issue_id="DQC-1"))
                + "\n"
                + "{bad json\n"
                + json.dumps(_sample_issue(issue_id="DQC-2"))
                + "\n",
                encoding="utf-8",
            )
            append_issue_update(
                root,
                DQCIssueUpdate(
                    issue_id="DQC-1",
                    status="auto_resolved",
                    updated_at="2026-11-30T16:16:00+08:00",
                    resolved_at="2026-11-30T16:16:00+08:00",
                    resolution="refetch_success",
                    dispatched_action="refetch",
                    dispatch_date="2026-11-30",
                ),
            )
            issues, warnings = load_effective_issues(root)
            self.assertEqual(len(warnings), 1)
            self.assertEqual(len(issues), 2)
            by_id = {i.issue_id: i for i in issues}
            self.assertEqual(by_id["DQC-1"].status, "auto_resolved")
            self.assertEqual(by_id["DQC-1"].resolution, "refetch_success")
            self.assertEqual(by_id["DQC-2"].status, "open")
            self.assertEqual(load_dispatched_today(root, "2026-11-30"), {"DQC-1"})

    def test_monitor_state_is_rebuildable_from_issues(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            dqc_dir(root).mkdir(parents=True, exist_ok=True)
            issues = [
                DQCIssue.from_dict(
                    _sample_issue(
                        issue_id=f"DQC-M-{idx}",
                        trade_date=dt,
                        category="coverage_alert",
                        severity="MEDIUM",
                        rule_id="cross_check",
                        suggested_action="monitor",
                    )
                )
                for idx, dt in enumerate(["2026-11-26", "2026-11-27", "2026-11-30"], 1)
            ]
            # Corrupt or delete monitor_state.json -> rebuilds deterministically
            monitor_state_path(root).write_text("{corrupt", encoding="utf-8")
            ms = MonitorState.load_or_rebuild(root, issues)
            self.assertEqual(ms.state["bars_daily:cross_check"]["consecutive_days"], 3)
            rebuilt = rebuild_monitor_state(issues)
            self.assertEqual(rebuilt, ms.state)


if __name__ == "__main__":
    unittest.main()

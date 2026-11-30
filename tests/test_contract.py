"""Unit tests for gates/contract.py trace_field writeback matching & actor scope."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

HARNESS = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(HARNESS))

from gates import contract  # noqa: E402


def _write_trace(ws: Path, events: list[dict]) -> None:
    task_dir = ws / ".multica" / "task"
    task_dir.mkdir(parents=True, exist_ok=True)
    lines = [json.dumps(e) for e in events]
    (task_dir / "execution_trace.jsonl").write_text("\n".join(lines) + "\n", encoding="utf-8")


class TestContractWritebackMatching(unittest.TestCase):
    def test_test_post_passes_when_comment_writeback_follows_ac_judgements(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            _write_trace(ws, [
                {"seq": 1, "phase": "P0", "actor": "test", "action": "task_started",
                 "data": {"issue_key": "Q-1", "agent": "test", "role": "test"}},
                {"seq": 2, "phase": "P0", "actor": "test", "action": "context_read",
                 "data": {"issue_key": "Q-1"}},
                {"seq": 3, "phase": "P3", "actor": "test", "action": "test_run",
                 "data": {"cmd": "pytest", "exit_code": 0, "log_path": "t.log",
                          "test_count": 1, "failed_count": 0}},
                {"seq": 4, "phase": "P3", "actor": "test", "action": "writeback",
                 "data": {"field": "ac_judgements", "value": "[]", "target": "metadata",
                          "issue_id": "Q-1"}},
                {"seq": 5, "phase": "P3", "actor": "test", "action": "handoff_enqueued",
                 "data": {"next_agent": "review", "reason": "ok"}},
                {"seq": 6, "phase": "P3", "actor": "test", "action": "writeback",
                 "data": {"field": "comment", "value": "c1", "target": "comment",
                          "issue_id": "Q-1"}},
            ])
            res = contract.check_contract("test", "post", workspace=ws, issue_key="Q-1")
            self.assertTrue(res["passed"], res["problems"])

    def test_test_post_rejects_ac_judgements_written_by_other_actor(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            _write_trace(ws, [
                {"seq": 1, "phase": "P0", "actor": "test", "action": "task_started",
                 "data": {"issue_key": "Q-1", "agent": "test", "role": "test"}},
                {"seq": 2, "phase": "P0", "actor": "test", "action": "context_read",
                 "data": {"issue_key": "Q-1"}},
                {"seq": 3, "phase": "P3", "actor": "test", "action": "test_run",
                 "data": {"cmd": "pytest", "exit_code": 0, "log_path": "t.log",
                          "test_count": 1, "failed_count": 0}},
                {"seq": 4, "phase": "P3", "actor": "review", "action": "writeback",
                 "data": {"field": "ac_judgements", "value": "[]", "target": "metadata",
                          "issue_id": "Q-1"}},
                {"seq": 5, "phase": "P3", "actor": "test", "action": "writeback",
                 "data": {"field": "comment", "value": "c1", "target": "comment",
                          "issue_id": "Q-1"}},
            ])
            res = contract.check_contract("test", "post", workspace=ws, issue_key="Q-1")
            self.assertFalse(res["passed"])
            self.assertTrue(any("ac_judgements" in p for p in res["problems"]), res["problems"])

    def test_non_writeback_trace_field_still_reads_latest_event(self):
        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            _write_trace(ws, [
                {"seq": 1, "phase": "P0", "actor": "review", "action": "task_started",
                 "data": {"issue_key": "Q-1", "agent": "review", "role": "review"}},
                {"seq": 2, "phase": "P0", "actor": "review", "action": "context_read",
                 "data": {"issue_key": "Q-1"}},
                {"seq": 3, "phase": "P4", "actor": "review", "action": "review_verdict",
                 "data": {"verdict": "needs_changes", "findings_count": 1, "must_fix_count": 0}},
                {"seq": 4, "phase": "P4", "actor": "review", "action": "review_verdict",
                 "data": {"verdict": "approved", "findings_count": 0, "must_fix_count": 0}},
            ])
            res = contract.check_contract("review", "post", workspace=ws, issue_key="Q-1")
            self.assertTrue(res["passed"], res["problems"])


if __name__ == "__main__":
    unittest.main()

"""Unit tests for tools/trace_writer.py — closed action set and required fields."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from tools.trace_writer import ACTION_SCHEMA  # noqa: E402


class TestActionSchema(unittest.TestCase):
    def test_closed_action_set(self):
        """Every action in the schema is a known event."""
        expected = {
            "task_started", "context_read",
            "plan_drafted", "plan_finalized", "plan_reviewed",
            "code_changed", "code_compiled", "test_run",
            "pr_created", "pr_merged", "branch_deleted",
            "handoff_enqueued", "writeback",
            "review_verdict",
            "phase_completed", "escalate_request", "retry_attempt",
            "iteration_completed", "blocked_set", "blocked_cleared",
            "gate_bypass_set", "gate_bypass_cleared",
            "prod_op_approved", "prod_op_executed",
            "hard_gates_run",
        }
        self.assertEqual(set(ACTION_SCHEMA.keys()), expected)

    def test_every_action_has_required_fields(self):
        for action, fields in ACTION_SCHEMA.items():
            self.assertIsInstance(fields, list, f"{action}: fields must be a list")
            self.assertGreater(len(fields), 0,
                               f"{action}: must declare at least one required field")

    def test_pr_created_carries_url_and_branch(self):
        self.assertIn("url", ACTION_SCHEMA["pr_created"])
        self.assertIn("source_branch", ACTION_SCHEMA["pr_created"])

    def test_gate_bypass_carries_expiry(self):
        self.assertIn("expires_at", ACTION_SCHEMA["gate_bypass_set"])


if __name__ == "__main__":
    unittest.main()

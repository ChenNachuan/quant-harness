"""Unit tests for tools/trace_writer.py — closed action set and required fields."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from tools.trace_writer import ACTION_SCHEMA, TraceError, emit_event  # noqa: E402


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


class TestHumanOnlyActions(unittest.TestCase):
    """`gate_bypass_*` and `prod_op_approved` are the human escape hatch and the
    human go-ahead. If an agent can emit either, it can waive a failing gate or
    authorise a production operation, and every gate downstream is decoration."""

    HUMAN_ONLY = ("gate_bypass_set", "gate_bypass_cleared", "prod_op_approved")

    def setUp(self):
        self.ws = tempfile.mkdtemp(prefix="tw-")
        self.data = {
            "gate": "G6", "reason": "a reason long enough to be one",
            "by": "someone", "evidence": "HUM-1", "expires_at": "2099-01-01",
        }
        self.prod = {
            "operation": "prod_ddl", "by": "someone", "reason": "a reason long enough",
            "ticket": "OPS-1", "expires_at": "2099-01-01",
        }

    def test_a_human_may_set_a_bypass(self):
        ev = emit_event(self.ws, "P7", "human", "gate_bypass_set", self.data)
        self.assertEqual(ev["actor"], "human")

    def test_an_agent_may_not_mint_a_bypass(self):
        for actor in ("dev", "dev-debug", "test", "review", "orchestrator", "plan"):
            for action in self.HUMAN_ONLY:
                with self.subTest(actor=actor, action=action):
                    with self.assertRaises(TraceError):
                        emit_event(self.ws, "P7", actor, action, self.data)

    def test_an_agent_may_not_approve_a_prod_op(self):
        with self.assertRaises(TraceError):
            emit_event(self.ws, "P7", "dev", "prod_op_approved", self.prod)

    def test_expires_at_must_be_a_date(self):
        for junk in ("zzz", "9999-99-99", "2099-13-45", "soon", "2099-1-1"):
            with self.subTest(expires_at=junk):
                with self.assertRaises(TraceError):
                    emit_event(self.ws, "P7", "human", "gate_bypass_set",
                               dict(self.data, expires_at=junk))

    def test_expires_at_must_not_be_in_the_past(self):
        with self.assertRaises(TraceError):
            emit_event(self.ws, "P7", "human", "gate_bypass_set",
                       dict(self.data, expires_at="2020-01-01"))
        with self.assertRaises(TraceError):
            emit_event(self.ws, "P7", "human", "prod_op_approved",
                       dict(self.prod, expires_at="2020-01-01"))

    def test_a_date_expiry_is_accepted(self):
        ev = emit_event(self.ws, "P7", "human", "prod_op_approved", self.prod)
        self.assertEqual(ev["data"]["expires_at"], "2099-01-01")


if __name__ == "__main__":
    unittest.main()

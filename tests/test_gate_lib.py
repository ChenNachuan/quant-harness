"""Unit tests for gates/_lib.py — GateResult, Case, and bounce-target declarations."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from gates._lib import BOUNCE_TARGETS, Case, GateResult, live_bypass  # noqa: E402


def _bypass_event(actor: str, gate: str = "G6", expires_at: str = "2099-01-01",
                  seq: int = 1, action: str = "gate_bypass_set") -> dict:
    data = {"gate": gate, "reason": "a reason long enough to be one",
            "by": "someone", "evidence": "HUM-1", "expires_at": expires_at}
    return {"action": action, "actor": actor, "phase": "P7", "seq": seq, "data": data}


class TestLiveBypass(unittest.TestCase):
    """A bypass is a human escape hatch. An agent that can mint one can turn
    any failing gate green, which is the failure this whole harness exists to
    refuse."""

    NOW = "2026-10-19"

    def test_a_human_bypass_is_live(self):
        self.assertIsNotNone(live_bypass([_bypass_event("human")], "G6", now=self.NOW))

    def test_an_agent_cannot_mint_a_bypass(self):
        for actor in ("dev", "dev-debug", "test", "review", "orchestrator", "plan"):
            with self.subTest(actor=actor):
                self.assertIsNone(
                    live_bypass([_bypass_event(actor)], "G6", now=self.NOW),
                    f"{actor} must not be able to waive a gate")

    def test_a_bypass_records_who_set_it(self):
        live = live_bypass([_bypass_event("human")], "G6", now=self.NOW)
        self.assertEqual(live["set_by"], "human")

    def test_a_past_date_is_history_not_permission(self):
        self.assertIsNone(
            live_bypass([_bypass_event("human", expires_at="2020-01-01")],
                        "G6", now=self.NOW))

    def test_a_garbage_date_does_not_live_forever(self):
        # `str(expires_at) < today` is lexicographic: "zzz" never sorts before
        # "2026-…", so a malformed date meant the waiver could never expire.
        for junk in ("zzz", "9999-99-99", "2099-13-45", "", "soon"):
            with self.subTest(expires_at=junk):
                self.assertIsNone(
                    live_bypass([_bypass_event("human", expires_at=junk)],
                                "G6", now=self.NOW),
                    f"expires_at={junk!r} must not be read as a live waiver")

    def test_it_does_not_leak_to_another_gate(self):
        self.assertIsNone(live_bypass([_bypass_event("human", gate="G7")], "G6", now=self.NOW))

    def test_a_clear_removes_the_waiver(self):
        events = [
            _bypass_event("human", seq=1),
            {"action": "gate_bypass_cleared", "actor": "human", "phase": "P7",
             "seq": 2, "data": {"gate": "G6", "by": "someone"}},
        ]
        self.assertIsNone(live_bypass(events, "G6", now=self.NOW))

    def test_an_agent_cannot_clear_a_humans_waiver(self):
        events = [
            _bypass_event("human", seq=1),
            {"action": "gate_bypass_cleared", "actor": "dev", "phase": "P7",
             "seq": 2, "data": {"gate": "G6", "by": "someone"}},
        ]
        self.assertIsNotNone(live_bypass(events, "G6", now=self.NOW),
                             "an agent must not be able to revoke a human waiver "
                             "any more than it can mint one")


class TestGateResult(unittest.TestCase):
    def test_pass_shape(self):
        r = GateResult(gate="G1", passed=True, evidence="ok")
        self.assertTrue(r.passed)
        self.assertEqual(r.gate, "G1")

    def test_fail_has_bounce(self):
        r = GateResult(gate="G1", passed=False, evidence="bad",
                       detail={"bounce_to": "dev", "reject_reason": "missing test_run"})
        self.assertFalse(r.passed)
        self.assertEqual(r.detail["bounce_to"], "dev")
        self.assertEqual(r.detail["reject_reason"], "missing test_run")


class TestCase(unittest.TestCase):
    def test_case_shape(self):
        c = Case("label", [], True, check_fn=lambda e, w: GateResult(gate="G9", passed=True))
        self.assertEqual(c.label, "label")
        self.assertTrue(c.expect_pass)

    def test_case_check_fn_returns_gate_result(self):
        c = Case("x", [], True,
                 check_fn=lambda e, w: GateResult(gate="G9", passed=True, evidence="ok"))
        result = c.check_fn([], None)
        self.assertIsInstance(result, GateResult)


class TestBounceTargets(unittest.TestCase):
    def test_bounce_targets_closed_set(self):
        self.assertIn("dev", BOUNCE_TARGETS)
        self.assertIn("orchestrator", BOUNCE_TARGETS)
        self.assertIn("human", BOUNCE_TARGETS)

    def test_bounce_targets_nonempty(self):
        self.assertGreater(len(BOUNCE_TARGETS), 3)


class TestImportPath(unittest.TestCase):
    def test_gates_package_resolves(self):
        import gates
        self.assertTrue(hasattr(gates, "__path__"))

    def test_lib_importable(self):
        from gates import _lib
        self.assertTrue(hasattr(_lib, "run_cli"))


if __name__ == "__main__":
    unittest.main()


class TestTaskStartedIsNotAGhost(unittest.TestCase):
    """`task_started` was the phantom requirement.

    Every verdict type needs one (`gates/verdict.py` MUST_HAVE), g04/g08 put
    it in P0, `gates/contract.py` calls `task_started.issue_key` the
    authoritative statement of which issue a run is on -- and no contract,
    brief or prompt ever named it. The gate graded an event nobody was asked
    to emit. These two hold the ends together so it cannot drift apart again.
    """

    def test_every_seat_contract_requires_task_started(self):
        seats = sorted(p for p in (REPO_ROOT / "agents").glob("*/contract.yaml"))
        self.assertGreater(len(seats), 3, "no seat contracts found")
        for c in seats:
            with self.subTest(seat=c.parent.name):
                text = c.read_text(encoding="utf-8")
                head, sep, tail = text.partition("produces_required:")
                self.assertTrue(sep, f"{c} declares no produces_required")
                # The block runs to the next top-level key.
                block = []
                for line in tail.splitlines()[1:]:
                    if line and not line[0].isspace():
                        break
                    block.append(line)
                self.assertIn(
                    "- key: task_started", "\n".join(block),
                    f"{c} demands no task_started -- the ghost is back")

    def test_every_verdict_must_have_action_can_be_emitted(self):
        """A MUST_HAVE naming an action ACTION_SCHEMA does not declare is a
        verdict that can never pass."""
        sys.path.insert(0, str(REPO_ROOT / "tools"))
        import trace_writer  # noqa: E402
        from gates import verdict  # noqa: E402

        known = set(trace_writer.ACTION_SCHEMA)
        for kind, actions in verdict.MUST_HAVE.items():
            for a in actions:
                with self.subTest(task_type=kind, action=a):
                    self.assertIn(a, known,
                                  f"verdict.{kind} requires {a!r}, which the "
                                  f"writer will not emit")

"""Unit tests for gates/_lib.py — GateResult, Case, and bounce-target declarations."""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from gates._lib import BOUNCE_TARGETS, Case, GateResult  # noqa: E402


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

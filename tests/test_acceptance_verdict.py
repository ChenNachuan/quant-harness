"""Unit tests for bin/acceptance_verdict.py — shape validation at write time.

The acceptance layer needs per-AC judgements in a shape Finalize can roll up.
This tool is the only write path for that record, so its validation is the
contract: malformed items must be refused at the door, not at close-out.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO_ROOT))

from bin.acceptance_verdict import (  # noqa: E402
    VerdictError,
    validate_item,
    validate_items,
)

GOOD_ITEM = {
    "ac_id": "AC-1",
    "verdict": "pass",
    "reason": "tool rejects bad items at write time",
    "evidence_ref": "task/test.log",
}


class TestValidateItem(unittest.TestCase):
    def test_good_item_passes(self):
        out = validate_item(GOOD_ITEM)
        self.assertEqual(out["ac_id"], "AC-1")
        self.assertEqual(out["verdict"], "pass")

    def test_verdict_is_case_insensitive(self):
        item = dict(GOOD_ITEM, verdict="PASS")
        self.assertEqual(validate_item(item)["verdict"], "pass")

    def test_missing_ac_id_refused(self):
        item = dict(GOOD_ITEM)
        del item["ac_id"]
        with self.assertRaises(VerdictError):
            validate_item(item)

    def test_empty_ac_id_refused(self):
        with self.assertRaises(VerdictError):
            validate_item(dict(GOOD_ITEM, ac_id=""))

    def test_bad_verdict_refused(self):
        for bad in ("", "maybe", "yes", "ok", "fail"):
            with self.subTest(verdict=bad):
                with self.assertRaises(VerdictError):
                    validate_item(dict(GOOD_ITEM, verdict=bad))

    def test_missing_reason_refused(self):
        item = dict(GOOD_ITEM)
        del item["reason"]
        with self.assertRaises(VerdictError):
            validate_item(item)

    def test_short_reason_refused(self):
        with self.assertRaises(VerdictError):
            validate_item(dict(GOOD_ITEM, reason="x"))

    def test_placeholder_evidence_ref_refused(self):
        for placeholder in ("", "see above", "n/a", "none", "见上文", "-", "TBD"):
            with self.subTest(ref=placeholder):
                with self.assertRaises(VerdictError):
                    validate_item(dict(GOOD_ITEM, evidence_ref=placeholder))

    def test_missing_evidence_ref_refused(self):
        item = dict(GOOD_ITEM)
        del item["evidence_ref"]
        with self.assertRaises(VerdictError):
            validate_item(item)

    def test_non_dict_refused(self):
        for bad in ("string", 42, None, ["list"]):
            with self.subTest(item=bad):
                with self.assertRaises(VerdictError):
                    validate_item(bad)


class TestValidateItems(unittest.TestCase):
    def test_good_list_passes(self):
        items = validate_items([GOOD_ITEM, dict(GOOD_ITEM, ac_id="AC-2", verdict="reject")])
        self.assertEqual(len(items), 2)

    def test_empty_list_refused(self):
        with self.assertRaises(VerdictError):
            validate_items([])

    def test_non_list_refused(self):
        for bad in ({}, "string", 42):
            with self.subTest(items=bad):
                with self.assertRaises(VerdictError):
                    validate_items(bad)

    def test_duplicate_ac_id_refused(self):
        with self.assertRaises(VerdictError):
            validate_items([GOOD_ITEM, GOOD_ITEM])

    def test_first_bad_item_refused(self):
        bad = dict(GOOD_ITEM, ac_id="AC-2", verdict="maybe")
        with self.assertRaises(VerdictError):
            validate_items([GOOD_ITEM, bad])


if __name__ == "__main__":
    unittest.main()

#!/usr/bin/env python3
"""The objective checks that stand between a run and 'done'.

Pure mechanics. No LLM is consulted for Layer 1: a hard-gate failure is a
reject, and asking a model whether a fact is a fact is how objective checks
get talked out of firing.

    python3 gates/finalize.py --workspace . [--json] [--no-gh]

exit 0 everything passes · exit 1 anything failed · exit 2 refused

  H1  check_pr_status        every PR targets a non-main branch, is not draft,
                             and is merged (or explicitly handed off)
  H2  check_review_verdict   review_verdict ∈ {approved, approved_with_caveats}
  H3  check_metadata_complete development work was written back to the issue
  H4  check_no_open_blocked  no blocked_set left without a blocked_cleared
  H5  check_loop_iteration   dev iteration rounds ≤ 3
  H6  check_kb_writeback_complete pre_dev/parallel KB todos closed
  H7  check_terminal_intent_consistency  no claiming "no code delivered"
                             while a merge is on the books

H1 reaches GitHub through `gh` when it can. Offline it validates the URL shape
and reports UNVERIFIED rather than passing on nothing. Analysis and operation
runs skip H1/H2/H4 — they have no MR and never had one, and running PR gates
against them is noise.

The report also states how hard the close-out is, derived rather than
asserted: `mode` (strict if it went through plan, legacy_reconcile if not) and
`verification_level` (`full` only when there is an approved review AND a
passing test run — `merge_only` or `description_only` otherwise). A `full`
that was not earned destroys the audit trail, so this tool will not produce
that claim.

Layer 2 is the AC judgement. `ac_rollup` applies `unclear = reject`: an AC
that could not be judged either way needs more evidence, not a pass. An AC
whose `evidence_ref` is missing or points at "see above" is the same failure.

Every failure carries `reject_reason` and `bounce_to` from
`HARD_GATE_TO_BOUNCE` — a check that fails and names nobody parks the run.
All checks are computed and kept; only the first one's routing is handed out,
because bouncing to seven places at once is not a plan.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates import _lib  # noqa: E402

PR_URL_RE = re.compile(r"https://github\.com/[^/\s]+/[^/\s]+/pull/\d+$")
APPROVED = {"approved", "approved_with_caveats"}
MAX_ROUNDS = 3

# Where each hard-gate failure goes, and what the reject is called. A check
# that fails and says nothing about the next step leaves the run parked — the
# gate stopped the close-out and nobody was told to pick the work up. The
# names here are the ones a runner and a report share; docs/features/finalize.md
# is a rendering of this, not the other way round.
HARD_GATE_TO_BOUNCE: dict[str, dict] = {
    "H1": {"name": "mr_status", "reject_reason": "mr_not_merged",
           "bounce_to": "orchestrator",
           "why": "an unmerged MR is the orchestration layer's to resolve"},
    "H2": {"name": "review_verdict", "reject_reason": "review_not_approved",
           "bounce_to": "review",
           "why": "the grade is the thing in dispute, so it goes back for re-grading"},
    "H3": {"name": "metadata_complete", "reject_reason": "metadata_missing",
           "bounce_to": "dev",
           "why": "the field that never reached the issue record is dev's to write"},
    "H4": {"name": "no_open_blocked", "reject_reason": "mr_violation",
           "bounce_to": "dev",
           "why": "an uncleared block on an MR is something dev has to clear"},
    "H5": {"name": "loop_iteration", "reject_reason": "loop_exhausted",
           "bounce_to": "orchestrator",
           "why": "after the cap this is a decision, not another attempt"},
    "H6": {"name": "kb_writeback_complete", "reject_reason": "kb_writeback_missing",
           "bounce_to": "dev",
           "why": "the knowledge that never got written back is the writer's to write"},
    "H7": {"name": "terminal_intent_consistency", "reject_reason": "other",
           "bounce_to": "orchestrator",
           "why": "closing on the no-code track while code merged is a routing "
                  "decision gone wrong, not a development defect"},
}

# A close-out that claims no code was ever delivered while a merge is on the
# books is the wash-trade this platform has to refuse: it skips review, skips
# the AC judgement, and leaves a merged change that nobody signed for.
NO_DELIVERY_INTENTS = {
    "cancelled", "no_code_delivery", "no_code", "analysis_only", "wont_fix",
}
TERMINAL_INTENT_FIELDS = {"contract_terminal_intent", "terminal_intent"}

# Analysis and operations have no MR and never had one. Running the PR gates
# against them produces noise that trains everyone to ignore the output.
TASK_TYPE_SKIP = {
    "analysis": {"H1", "H2", "H4"},
    "operation": {"H1", "H2", "H4"},
}

# KB writeback todos come in phases; only these have to be closed before a
# close-out. Later-phase todos are the next run's work, not this one's debt.
KB_PHASES_REQUIRING_CLOSE = {"pre_dev", "parallel"}

# Which failure best explains what went wrong, when several fired at once.
# Lower sorts first. H7 leads because a channel contradiction is not a
# completeness gap — sending it to `review` with "go look again" would be
# answering the wrong question. The evidence still lists every failure.
FIRST_FAIL_RANK = {
    "H7": 0,   # the two facts cannot both be true
    "H4": 1,   # work left blocked
    "H2": 2,   # the grade
    "H1": 3,   # the merge
    "H3": 4,   # the write-back
    "H6": 5,   # the knowledge
    "H5": 6,   # the loop cap
}


def first_failure(failed: list[dict]) -> dict | None:
    """The failure whose routing is handed out. None if there is nothing to bounce."""
    if not failed:
        return None
    return min(failed, key=lambda r: FIRST_FAIL_RANK.get(r.get("name", ""), 99))

for _hid, _row in HARD_GATE_TO_BOUNCE.items():
    if _row["bounce_to"] not in _lib.BOUNCE_TARGETS:
        raise RuntimeError(
            f"HARD_GATE_TO_BOUNCE[{_hid}] bounce_to {_row['bounce_to']!r} "
            f"is not one of {list(_lib.BOUNCE_TARGETS)}"
        )


def _gh_pr(url: str) -> dict | None:
    if not shutil.which("gh"):
        return None
    m = re.match(r"https://github\.com/([^/]+)/([^/]+)/pull/(\d+)", (url or "").strip())
    if not m:
        return None
    owner, repo, num = m.groups()
    try:
        out = subprocess.run(
            ["gh", "pr", "view", num, "--repo", f"{owner}/{repo}",
             "--json", "baseRefName,headRefName,isDraft,state,mergeCommit"],
            capture_output=True, text=True, timeout=20, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode != 0:
        return None
    try:
        return json.loads(out.stdout)
    except json.JSONDecodeError:
        return None


def _branch_exists(owner: str, repo: str, branch: str) -> bool | None:
    """True / False for a known answer, None when the lookup could not run.

    `gh api` 404s on a missing ref and exits non-zero, same as an auth
    failure — so None is reported as unverified rather than guessed.
    """
    if not (shutil.which("gh") and branch):
        return None
    try:
        out = subprocess.run(
            ["gh", "api", f"repos/{owner}/{repo}/branches/{branch}"],
            capture_output=True, text=True, timeout=20, check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if out.returncode == 0:
        return True
    # Only a genuine 404 means the ref is gone. `gh api` exits 1 for 401/403,
    # rate limits and 5xx too, and treating those as "branch absent" made
    # H1's live cleanup cross-check pass on a request that never answered.
    if "Not Found" in (out.stderr or ""):
        return False
    return None


def check_pr_status(events: list[dict], use_gh: bool = True) -> dict:
    prs = _lib.events_with(events, "pr_created")
    if not prs:
        return {"name": "H1", "passed": True,
                "evidence": "no PR opened in this run"}
    merged = {str((e.get("data") or {}).get("url", "")) for e in _lib.events_with(events, "pr_merged")}
    # A handoff covers a PR iff it *names* that PR. It used to be a global
    # `has(events, "handoff_enqueued")` boolean, and since a routing event
    # fires on every dispatch, almost any real trace made it True -- which
    # exempted every unmerged PR in the run and quietly closed H1. See
    # `_lib.handoff_covers_pr` for the matching rule.
    handoffs = _lib.events_with(events, "handoff_enqueued")
    cleaned = {str((e.get("data") or {}).get("branch", "")).strip()
               for e in _lib.events_with(events, "branch_deleted")}
    cleaned.discard("")
    problems, notes = [], []

    for e in prs:
        d = e.get("data") or {}
        url = str(d.get("url", ""))
        target = str(d.get("target_branch", "")).strip()
        source = str(d.get("source_branch", "")).strip()

        if not PR_URL_RE.match(url):
            problems.append(f"PR url {url!r} is not a GitHub pull request URL")
            continue
        if not _lib.base_is_deliverable(target):
            problems.append(f"PR {url} targets {target!r}")

        # One decision per PR: merged, or handed off *by name*. Both the live
        # cross-check and the trace check then read the same answer.
        covered = url in merged or any(
            _lib.handoff_covers_pr(h, e) for h in handoffs)

        live = _gh_pr(url) if use_gh else None
        if live is None:
            notes.append(f"{url}: UNVERIFIED (gh unavailable or unreachable)")
        else:
            head = str(live.get("headRefName", "")).strip()
            notes.append(f"{url}: verified state={live.get('state')} "
                         f"base={live.get('baseRefName')} head={head or '?'} "
                         f"draft={live.get('isDraft')}")
            if live.get("isDraft"):
                problems.append(f"PR {url} is still a draft")
            if not _lib.base_is_deliverable(str(live.get("baseRefName", ""))):
                problems.append(
                    f"PR {url} really targets {live.get('baseRefName')!r}, "
                    f"not {_lib.INTEGRATION_BRANCH} or a release/* branch")
            if str(live.get("state", "")).lower() != "merged" and not covered:
                problems.append(
                    f"PR {url} is not merged and no handoff names it")

            # A merged PR's source branch should be gone. G27 checks the trace;
            # this is the live cross-check that the ref really disappeared.
            if str(live.get("state", "")).lower() == "merged":
                ref = head or source
                if ref and ref not in cleaned:
                    owner_repo = re.match(
                        r"https://github\.com/([^/]+)/([^/]+)/pull/", url)
                    if owner_repo:
                        still = _branch_exists(owner_repo.group(1),
                                               owner_repo.group(2), ref)
                        if still:
                            problems.append(
                                f"PR {url} is merged but branch {ref!r} still "
                                f"exists and no branch_deleted is on record")

        if url not in merged and not covered:
            problems.append(
                f"PR {url} has no pr_merged event and no handoff names it")

    return {"name": "H1", "passed": not problems,
            "evidence": "; ".join(problems) if problems else "; ".join(notes),
            "detail": {"notes": notes}}


def _latest_review_verdicts(events: list[dict]) -> dict[str, str]:
    """Latest verdict per reviewer source. The one such rule in this module.

    Trace order is seq order, so the last event seen for a source is its
    standing grade. A reviewer who said `needs_changes` and then `approved`
    after the fixes has given a net pass; the superseded grade is history, not
    a standing block. H2 asks for two sources; `verification_level` asks
    whether any of them approved -- but they must agree on *which* grade is
    current, or an overturned review can still read as `full`.
    """
    latest: dict[str, str] = {}
    for e in _lib.events_with(events, "review_verdict"):
        d = e.get("data") or {}
        src = str(d.get("reviewer") or d.get("source") or e.get("actor") or "")
        latest[src] = str(d.get("verdict", "")).lower()
    return latest


def check_review_verdict(events: list[dict], use_gh: bool = True) -> dict:
    """H2 — two independent approvals, not one opinion counted twice.

    PAS-848: a reviewer that can see its own earlier reasoning will not
    overturn it. So the close-out wants two sources — the `review` agent's
    grade and `ocr`'s — and both of them approved. Missing evidence is not
    counter-evidence: a run that never had code to review is not a rejected
    one. But a development run with only one opinion is incomplete.

    Each source counts once, at its **latest** verdict. A reviewer who said
    `needs_changes` and then `approved` after the fixes has given a net pass;
    the superseded grade is history, not a standing block. The two-source rule
    is unchanged — two sources still have to both approve, and one source
    twice is still one opinion counted twice.
    """
    del use_gh
    reviews = _lib.events_with(events, "review_verdict")
    if not reviews:
        if _lib.has(events, "code_changed") or _lib.has(events, "pr_created"):
            return {"name": "H2", "passed": False,
                    "evidence": "development work with no review_verdict event",
                    "detail": {"bounce_to": "review"}}
        return {"name": "H2", "passed": True, "evidence": "nothing to review"}

    # Latest verdict per reviewer -- `_latest_review_verdicts`, the same rule
    # `verification_level` uses, so an overturned grade reads the same way in
    # both places.
    latest: dict[str, str] = _latest_review_verdicts(events)

    for src, v in latest.items():
        if v not in APPROVED:
            # A reviewer who found defects is not the person who fixes them.
            # `needs_changes` with real must-fix findings goes to the code;
            # a missing or merely negative grade goes back for re-grading.
            src_evs = [e for e in reviews
                       if str((e.get("data") or {}).get("reviewer")
                              or (e.get("data") or {}).get("source")
                              or e.get("actor") or "") == src]
            d = (src_evs[-1].get("data") or {}) if src_evs else {}
            try:
                must_fix = int(d.get("must_fix_count") or 0)
            except (TypeError, ValueError):
                must_fix = 0
            target = "dev" if (v == "needs_changes" and must_fix > 0) else "review"
            return {"name": "H2", "passed": False,
                    "evidence": f"latest review_verdict from {src} is {v!r}, "
                                f"not one of {sorted(APPROVED)}",
                    "detail": {"bounce_to": target, "verdict": v,
                               "must_fix_count": must_fix, "source": src}}

    # Both halves of the second-opinion arrangement have to be present.
    # One source twice is one opinion counted twice.
    need = {"review", "ocr"}
    have = set(latest) & need
    if have != need:
        missing = sorted(need - have)
        return {"name": "H2", "passed": False,
                "evidence": f"approved, but only by {sorted(have)} — "
                            f"missing an independent verdict from {missing}",
                "detail": {"bounce_to": "review", "missing_sources": missing}}
    return {"name": "H2", "passed": True,
            "evidence": f"{len(reviews)} review_verdict event(s) from "
                        f"{len(latest)} source(s); latest per source, "
                        f"two independent sources, all approved"}


def check_metadata_complete(events: list[dict], use_gh: bool = True) -> dict:
    del use_gh
    if not (_lib.has(events, "code_changed") or _lib.has(events, "pr_created")):
        return {"name": "H3", "passed": True, "evidence": "not a development run"}
    writes = _lib.events_with(events, "writeback")
    if not writes:
        return {"name": "H3", "passed": False,
                "evidence": "development run wrote nothing back to the issue"}
    prs = _lib.events_with(events, "pr_created")
    if prs:
        # One predicate with g03, not two copies of the same rule. H3 is a
        # hard gate: a false green here is a close-out that leaves through the
        # last gate with its PR URL never on the issue record.
        if not _lib.pr_url_written_back(prs, writes):
            return {"name": "H3", "passed": False,
                    "evidence": "PR opened but no writeback carries its URL"}
    return {"name": "H3", "passed": True,
            "evidence": f"{len(writes)} writeback(s) recorded"}


def check_no_open_blocked(events: list[dict], use_gh: bool = True) -> dict:
    del use_gh
    opened = _lib.events_with(events, "blocked_set")
    cleared = {str((e.get("data") or {}).get("reason_code", ""))
               for e in _lib.events_with(events, "blocked_cleared")}
    open_ones = []
    for e in opened:
        reason = str((e.get("data") or {}).get("reason_code", ""))
        seq = e.get("seq")
        if reason in cleared and any(
            isinstance(x.get("seq"), int) and x["seq"] > (seq or 0)
            for x in _lib.events_with(events, "blocked_cleared")
            if str((x.get("data") or {}).get("reason_code", "")) == reason
        ):
            continue
        open_ones.append(f"{reason}@seq={seq}")
    if open_ones:
        return {"name": "H4", "passed": False,
                "evidence": "still blocked: " + ", ".join(open_ones)}
    return {"name": "H4", "passed": True,
            "evidence": f"{len(open_ones)} open block(s)" if opened else "no blocks"}


def check_loop_iteration(events: list[dict], use_gh: bool = True, workspace=None, issue_key=None) -> dict:
    del use_gh
    rounds = _lib.events_with(events, "iteration_completed")
    claimed = 0
    for e in rounds:
        try:
            claimed = max(claimed, int((e.get("data") or {}).get("round") or 0))
        except (TypeError, ValueError):
            pass
    n = max(len(rounds), claimed)
    if n > MAX_ROUNDS:
        # The count is the fact; the decision is what it forces. Both belong in
        # the sentence a runner reads, because "4 rounds exceeds 3" tells
        # nobody what happens next.
        route = HARD_GATE_TO_BOUNCE["H5"]
        return {"name": "H5", "passed": False,
                "evidence": f"{n} iteration rounds exceeds {MAX_ROUNDS} — "
                            f"escalate_request now, do not attempt again",
                "detail": {"bounce_to": route["bounce_to"],
                           "why": route["why"]}}
    return {"name": "H5", "passed": True, "evidence": f"{n} iteration round(s)"}


def _writebacks(events: list[dict], field: str) -> list:
    out = []
    for e in _lib.events_with(events, "writeback"):
        d = e.get("data") or {}
        if str(d.get("field", "")) == field:
            out.append(d.get("value"))
    return out


def check_kb_writeback_complete(events: list[dict], use_gh: bool = True) -> dict:
    """H6 — what the run learned got written back.

    KB-first work leaves a `kb_writeback_todo` behind it. The `pre_dev` and
    `parallel` items are debts of *this* close-out; later phases are the next
    run's work. An item still missing `actual_path` is a thing nobody did.
    """
    del use_gh
    raw = _writebacks(events, "kb_writeback_todo")
    if not raw:
        return {"name": "H6", "passed": True,
                "evidence": "no KB writeback todo on record",
                "detail": {"items": 0}}

    # Latest writeback wins, the way `gates/contract.py` reads metadata. The
    # plan records the todo open before dev runs and the only way to close an
    # item is a later writeback whose items carry `actual_path`; unioning every
    # historical value left the earlier open copy standing, so H6 could never
    # pass once a pre_dev/parallel todo existed at all.
    raw = raw[-1:]

    items: list[dict] = []
    for v in raw:
        try:
            parsed = json.loads(v) if isinstance(v, str) else v
        except (TypeError, json.JSONDecodeError):
            parsed = None
        if isinstance(parsed, dict):
            parsed = parsed.get("items")
        if isinstance(parsed, list):
            items.extend(i for i in parsed if isinstance(i, dict))

    open_items = [
        i for i in items
        if str(i.get("phase", "")) in KB_PHASES_REQUIRING_CLOSE
        and not str(i.get("actual_path") or "").strip()
    ]
    if open_items:
        names = ", ".join(str(i.get("topic") or i.get("id") or "?") for i in open_items)
        return {"name": "H6", "passed": False,
                "evidence": f"{len(open_items)} KB writeback item(s) still open: {names}",
                "detail": {"items": len(items), "open": len(open_items)}}
    return {"name": "H6", "passed": True,
            "evidence": f"{len(items)} KB item(s), pre_dev/parallel all closed",
            "detail": {"items": len(items), "open": 0}}


def check_terminal_intent_consistency(events: list[dict], use_gh: bool = True) -> dict:
    """H7 — the anti-wash-trade check.

    Closing on the "no code was ever meant to be delivered" track is how an
    analysis or an operation finishes without a review or an AC judgement.
    That is legitimate — until there is a merge on the books. Then the track
    is a way around the gates, and the two facts cannot both be true.
    """
    del use_gh
    intents = []
    for field in sorted(TERMINAL_INTENT_FIELDS):
        intents.extend(_writebacks(events, field))
    claims_none = any(str(v or "").strip().lower() in NO_DELIVERY_INTENTS for v in intents)

    has_code = (_lib.has(events, "code_changed")
                or _lib.has(events, "pr_created")
                or _lib.has(events, "pr_merged"))
    merged = _lib.events_with(events, "pr_merged")
    merged_sha = [e for e in merged
                  if str((e.get("data") or {}).get("merge_commit_sha") or "").strip()]

    if claims_none and (merged or merged_sha):
        return {"name": "H7", "passed": False,
                "evidence": "terminal intent claims no code delivery, but "
                            f"{len(merged or merged_sha)} merge(s) are on the books",
                "detail": {"intents": [str(v) for v in intents],
                           "merges": len(merged or merged_sha)}}
    if claims_none and has_code:
        return {"name": "H7", "passed": False,
                "evidence": "terminal intent claims no code delivery, but the "
                            "trace shows code changed or a PR was opened",
                "detail": {"intents": [str(v) for v in intents]}}
    if not intents:
        return {"name": "H7", "passed": True,
                "evidence": "no terminal intent declared"}
    return {"name": "H7", "passed": True,
            "evidence": f"terminal intent {intents[-1]!r} consistent with the trace"}


def mode_of(events: list[dict]) -> str:
    """`strict` if the work went through plan, `legacy_reconcile` if not.

    The mode is not a preference and not a flag someone sets. It is what the
    trace shows: a planned delivery and a direct dispatch are not the same
    amount of evidence, and a close-out that does not say which it was is
    hiding the difference.
    """
    if _lib.events_with(events, "plan_finalized") or _lib.events_with(events, "plan_drafted"):
        return "strict"
    for v in _writebacks(events, "mr_iteration_plan"):
        try:
            parsed = json.loads(v) if isinstance(v, str) else v
        except (TypeError, json.JSONDecodeError):
            continue
        if parsed:
            return "strict"
    return "legacy_reconcile"


def verification_level(events: list[dict]) -> tuple[str, str]:
    """How strong the evidence behind this close-out actually is.

    Derived, never assumed. `full` has to be earned by an approved review
    **and** a passing test run; claiming it without both is the thing that
    destroys the audit trail, so the code refuses to produce that claim.

    Returns (level, note). The note says what was missing, so a `merge_only`
    or `description_only` close-out cannot quietly read as a full one.
    """
    # Latest verdict per source, the same rule H2 applies. Reading every
    # historical verdict let a review that was approved and later overturned
    # still earn `full` -- the unearned level this function exists to refuse.
    standing = list(_latest_review_verdicts(events).values())
    approved = [v for v in standing if v in APPROVED]
    tests = _lib.events_with(events, "test_run")
    passing_tests = []
    for e in tests:
        d = e.get("data") or {}
        # Read the numbers as given. `x or 1` would turn a legitimate exit 0
        # into a failure, which is how a passing test run would never earn a
        # `full` no matter what it did.
        try:
            failed = d.get("failed_count")
            code = d.get("exit_code")
            if failed is not None and code is not None \
               and int(failed) == 0 and int(code) == 0:
                passing_tests.append(e)
        except (TypeError, ValueError):
            continue

    if approved and passing_tests:
        return "full", f"{len(approved)} approved review(s) and {len(passing_tests)} passing test run(s)"
    if _lib.events_with(events, "pr_merged") and not standing:
        return "merge_only", "merged with no review verdict on record"
    if approved and not passing_tests:
        return "merge_only", "approved review but no passing test run"
    if passing_tests and not approved:
        return "merge_only", "passing test run but no approved review"
    return "description_only", "neither an approved review nor a passing test run"


def layer2_needed(events: list[dict]) -> bool:
    """Does this run have an AC layer to judge? Delivery work does."""
    return bool(_lib.has(events, "code_changed") or _lib.has(events, "pr_created"))


def layer2_verdict(events: list[dict], workspace=None, issue_key=None) -> dict | None:
    """Layer 2's verdict, or None when this run has no AC layer to judge.

    A development close-out is graded against its acceptance criteria. The
    old shape was `ac = ac_rollup(ac_items) if ac_items else None`, so a run
    that never judged a single AC got `ac_failed = False` and Layer 2 looked
    like it had passed: the layer was never asked. Silence is not a pass.
    `ac_rollup([])` already refuses ("no AC judgement on record"); the empty
    case just never reached it.

    Not development work — an operation, a pure doc change — has no AC layer
    and is not held to one.
    """
    if not layer2_needed(events):
        return None
    items: list[dict] = []
    for v in _writebacks(events, "ac_judgements"):
        try:
            parsed = json.loads(v) if isinstance(v, str) else v
        except (TypeError, json.JSONDecodeError):
            continue
        if isinstance(parsed, list):
            items.extend(i for i in parsed if isinstance(i, dict))
    return ac_rollup(items)


def ac_rollup(items: list[dict]) -> dict:
    """Roll a set of per-AC judgements into one verdict.

    `unclear = reject`. This is the last gate before `done`, and the point of
    a last gate is not to wave through the things nobody could work out. An
    AC that could not be judged either way needs more evidence; it does not
    need a pass.

    Each item: {ac_id, verdict: pass|reject|unclear, reason, evidence_ref}.

    Latest-per-ac_id: a corrected judgement supersedes the earlier one. When
    the same ac_id appears multiple times (e.g. an initial reject followed by
    a pass after fixes), only the last entry counts.
    """
    items = [i for i in items if isinstance(i, dict)]
    # Deduplicate by ac_id, keeping the latest (last) entry for each.
    deduped: dict[str, dict] = {}
    for i in items:
        ac = str(i.get("ac_id") or "?")
        deduped[ac] = i
    items = list(deduped.values())
    if not items:
        return {"passed": False, "verdict": "reject",
                "reason": "no AC judgement on record",
                "unclear": [], "rejected": []}

    unclear, rejected, missing_ref = [], [], []
    for i in items:
        v = str(i.get("verdict", "")).lower()
        ac = str(i.get("ac_id") or "?")
        ref = str(i.get("evidence_ref") or "").strip()
        if not ref or ref in {"见上文", "see above", "n/a", "none"}:
            missing_ref.append(ac)
        if v == "unclear":
            unclear.append(ac)
        elif v != "pass":
            rejected.append(ac)

    if unclear or rejected or missing_ref:
        parts = []
        if unclear:
            parts.append("unclear: " + ", ".join(unclear))
        if rejected:
            parts.append("rejected: " + ", ".join(rejected))
        if missing_ref:
            parts.append("no usable evidence_ref: " + ", ".join(missing_ref))
        return {"passed": False, "verdict": "reject", "reason": "; ".join(parts),
                "unclear": unclear, "rejected": rejected}
    return {"passed": True, "verdict": "pass",
            "reason": f"{len(items)} AC(s) judged pass with evidence",
            "unclear": [], "rejected": []}


CHECKS = (
    check_pr_status,
    check_review_verdict,
    check_metadata_complete,
    check_no_open_blocked,
    check_loop_iteration,
    check_kb_writeback_complete,
    check_terminal_intent_consistency,
)


def run_all(events: list[dict], use_gh: bool = True, workspace=None, issue_key=None) -> list[dict]:
    """Run every hard check and attach the routing to each result.

    A failure that carries `bounce_to` and `reject_reason` can be acted on by
    a runner; one that only carries "FAIL" has to be read by a person first.

    Analysis and operation runs skip the PR-shaped checks. Running H1 against
    a run that never had an MR produces noise, and noise is what trains people
    to ignore the output.
    """
    skip = TASK_TYPE_SKIP.get(_infer_task_type(events), set())
    out = []
    for c in CHECKS:
        if c is check_loop_iteration:
            r = c(events, use_gh, workspace=workspace, issue_key=issue_key)
        else:
            r = c(events, use_gh)
        name = r.get("name", "")
        route = HARD_GATE_TO_BOUNCE.get(name, {})
        if route:
            r["check_name"] = route["name"]
            r["reject_reason"] = route["reject_reason"]
            # A check that knows better than its table overrides the target —
            # H2 sends a defect to dev and a missing grade to review. The
            # table is the default, not the last word.
            r["bounce_to"] = (r.get("detail") or {}).get("bounce_to") or route["bounce_to"]
            # `why` is the sentence that says what the bounce is for. It lived
            # only in this table, so nothing a runner printed ever carried it —
            # G15 rendered `name: evidence` and the reasoning went nowhere.
            r["why"] = (r.get("detail") or {}).get("why") or route.get("why", "")
        if name in skip:
            r["passed"] = True
            r["skipped"] = True
            r["evidence"] = f"skipped for this task type: {r['evidence']}"
        # The escape hatch: a human may have overridden this hard check. The
        # check's own verdict is not rewritten — the override rides alongside,
        # so the record shows both what the gate said and what a person said.
        by = _lib.live_bypass(events, name)
        if by is None and route:
            by = _lib.live_bypass(events, route.get("name", ""))
        if by:
            r["bypassed"] = by
        out.append(r)
    return out


def _infer_task_type(events: list[dict]) -> str:
    """What kind of work this was, from the events — never from a claim.

    One implementation, over in G1 (`gates/verdict.py` reads it from there
    too). Three copies of this inference drifted, and a skip-table keyed on a
    type the infer never returned -- `operation` -- was a dead row.
    """
    from gates.g01_task_type import infer_task_type
    kind = infer_task_type(events)
    # An operation is production work with no code to review: it carries the
    # prod_op events and none of the delivery ones.
    if (kind == "unknown"
            and (_lib.has(events, "prod_op_executed")
                 or _lib.has(events, "prod_op_approved"))):
        return "operation"
    return kind


def live_bypasses(events: list[dict]) -> list[dict]:
    """Every override currently in force, however it was addressed.

    Bypasses may name a hard check (`H3`) or its route name
    (`metadata_complete`); both are accepted, so both are searched. The id
    list is derived from `HARD_GATE_TO_BOUNCE` — hardcoding H1..H5 meant a
    waiver set under `--gate H6` or `--gate H7` was honoured by run_all and
    never surfaced here. `_lib.live_bypasses_for` owns the date/actor half.
    """
    names = list(HARD_GATE_TO_BOUNCE)
    names += [r["name"] for r in HARD_GATE_TO_BOUNCE.values()]
    return _lib.live_bypasses_for(names, events)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="gates/finalize")
    p.add_argument("--workspace")
    p.add_argument("--issue", help="issue key for this run (or set QUANT_ISSUE_KEY)")
    p.add_argument("--trace")
    p.add_argument("--json", action="store_true")
    p.add_argument("--no-gh", action="store_true",
                   help="do not call gh; report UNVERIFIED instead")
    a = p.parse_args(argv)

    if not a.workspace and not a.trace:
        print("finalize: need --workspace or --trace", file=sys.stderr)
        return 2

    issue_key = a.issue or os.environ.get("QUANT_ISSUE_KEY") or None
    events = _lib.read_events(a.workspace, a.trace, issue_key=issue_key)
    # Derive key from events when not set — the documented invocation
    # (gates/finalize.py --workspace .) must still scope to one issue.
    if issue_key is None and a.workspace and not a.trace:
        derived = _lib._issue_key_of(events)
        if derived:
            derived = _lib._ctx_alias_map(a.workspace).get(derived, derived)
            per_issue = _lib.read_events(a.workspace, issue_key=derived)
            if per_issue:
                events = per_issue
                issue_key = derived
    results = run_all(events, use_gh=not a.no_gh, workspace=a.workspace, issue_key=issue_key)

    # A check a human overrode is still a failure the gate found. It is not
    # counted as one to bounce, because there is nobody left to bounce to —
    # the person has already decided. It is reported loudly either way.
    hard_failed = [r for r in results if not r["passed"] and "bypassed" not in r]
    bypassed = [r for r in results if "bypassed" in r]
    first = first_failure(hard_failed)
    overrides = live_bypasses(events)

    # How hard this close-out actually is. Derived from the trace, never
    # asserted: a `full` that was not earned is the thing that destroys the
    # audit trail, so the tool refuses to produce that claim.
    mode = mode_of(events)
    level, level_note = verification_level(events)

    # Layer 2 is asked every time it applies. It used to be skipped in
    # silence when no ac_judgements were on record -- see layer2_verdict.
    ac = layer2_verdict(events, workspace=a.workspace)

    # Layer 2 only counts once Layer 1 is clean. An AC pass cannot rescue a
    # hard-gate failure, and a clean hard-gate run does not excuse missing ACs.
    hard_ok = not hard_failed
    ac_failed = ac is not None and not ac["passed"]
    passed = hard_ok and not ac_failed

    if a.json:
        print(json.dumps({
            "passed": passed,
            "checks": results,
            "mode": mode,
            "verification_level": level,
            "verification_note": level_note,
            "ac": ac,
            # A null `ac` means "this run has no AC layer"; a marker means
            # "this run needed one and never ran it". Collapsing the two is
            # how a close-out that never judged an AC looked like one that
            # needed no AC.
            "ac_missing": ac is None and layer2_needed(events),
            "first_fail": first.get("name") if first else None,
            "reject_reason": first.get("reject_reason") if first else None,
            "bounce_to": first.get("bounce_to") if first else None,
            "bypassed_checks": [r.get("name") for r in bypassed],
            "live_bypasses": overrides,
        }, ensure_ascii=False, indent=2))
    else:
        for r in results:
            if "bypassed" in r:
                print(f"BYPASS {r['name']} {r['evidence']}")
                print(f"        overridden by {r['bypassed'].get('by')} — "
                      f"{r['bypassed'].get('reason')}")
            elif r.get("skipped"):
                print(f"skip  {r['name']} {r['evidence']}")
            else:
                mark = "ok  " if r["passed"] else "FAIL"
                print(f"{mark} {r['name']} {r['evidence']}")
        print(f"     mode: {mode}")
        print(f"     verification_level: {level} ({level_note})")
        if ac:
            mark = "ok  " if ac["passed"] else "FAIL"
            print(f"{mark} AC  {ac['reason']}")
        if first:
            print(f"     reject_reason: {first.get('reject_reason', 'other')}")
            print(f"     bounce_to: {first.get('bounce_to', _lib.DEFAULT_BOUNCE_TARGET)}")
        for b in overrides:
            print(f"     live bypass: {b.get('gate')} by {b.get('by')} — "
                  f"{b.get('reason')} (expires {b.get('expires_at')})")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(main())

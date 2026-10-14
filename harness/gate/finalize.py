#!/usr/bin/env python3
"""The five objective checks that stand between a run and 'done'.

Pure mechanics. No LLM is consulted: a hard-gate failure is a reject, and
asking a model whether a fact is a fact is how objective checks get talked out
of firing.

    python3 gate/finalize.py --workspace . [--json] [--gh]

exit 0 all five pass · exit 1 any failed · exit 2 refused

  H1  check_pr_status        every PR targets a non-main branch, is not draft,
                             and is merged (or explicitly handed off)
  H2  check_review_verdict   review_verdict ∈ {approved, approved_with_caveats}
  H3  check_metadata_complete development work was written back to the issue
  H4  check_no_open_blocked  no blocked_set left without a blocked_cleared
  H5  check_loop_iteration   dev iteration rounds ≤ 3

H1 reaches GitHub through `gh` when it can. Offline it validates the URL shape
and reports UNVERIFIED rather than passing on nothing.

Every failure carries `reject_reason` and `bounce_to` from
`HARD_GATE_TO_BOUNCE` — a check that fails and names nobody parks the run.
All five are computed and kept; only the first one's routing is handed out,
because bouncing to five places at once is not a plan.
"""

from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gate import _lib  # noqa: E402

PR_URL_RE = re.compile(r"https://github\.com/[^/\s]+/[^/\s]+/pull/\d+$")
FORBIDDEN = {"main", "master"}
APPROVED = {"approved", "approved_with_caveats"}
MAX_ROUNDS = 3

# Where each hard-gate failure goes, and what the reject is called. A check
# that fails and says nothing about the next step leaves the run parked — the
# gate stopped the close-out and nobody was told to pick the work up. The
# names here are the ones a runner and a report share; the README table is a
# rendering of this, not the other way round.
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
}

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
             "--json", "baseRefName,isDraft,state,mergeCommit"],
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


def check_pr_status(events: list[dict], use_gh: bool = True) -> dict:
    prs = _lib.events_with(events, "pr_created")
    if not prs:
        return {"name": "H1", "passed": True,
                "evidence": "no PR opened in this run"}
    merged = {str((e.get("data") or {}).get("url", "")) for e in _lib.events_with(events, "pr_merged")}
    handed = _lib.has(events, "handoff_enqueued")
    problems, notes = [], []

    for e in prs:
        d = e.get("data") or {}
        url = str(d.get("url", ""))
        target = str(d.get("target_branch", "")).strip()

        if not PR_URL_RE.match(url):
            problems.append(f"PR url {url!r} is not a GitHub pull request URL")
            continue
        if target.lower() in FORBIDDEN:
            problems.append(f"PR {url} targets {target!r}")

        live = _gh_pr(url) if use_gh else None
        if live is None:
            notes.append(f"{url}: UNVERIFIED (gh unavailable or unreachable)")
        else:
            notes.append(f"{url}: verified state={live.get('state')} "
                         f"base={live.get('baseRefName')} draft={live.get('isDraft')}")
            if live.get("isDraft"):
                problems.append(f"PR {url} is still a draft")
            if str(live.get("baseRefName", "")).lower() in FORBIDDEN:
                problems.append(f"PR {url} really targets {live.get('baseRefName')!r}")
            if str(live.get("state", "")).lower() != "merged" and not handed:
                problems.append(f"PR {url} is not merged and nothing was handed off")

        if url not in merged and not handed:
            problems.append(f"PR {url} has no pr_merged event and no handoff")

    return {"name": "H1", "passed": not problems,
            "evidence": "; ".join(problems) if problems else "; ".join(notes),
            "detail": {"notes": notes}}


def check_review_verdict(events: list[dict], use_gh: bool = True) -> dict:
    del use_gh
    reviews = _lib.events_with(events, "review_verdict")
    if not reviews:
        if _lib.has(events, "code_changed") or _lib.has(events, "pr_created"):
            return {"name": "H2", "passed": False,
                    "evidence": "development work with no review_verdict event"}
        return {"name": "H2", "passed": True, "evidence": "nothing to review"}
    for e in reviews:
        v = str((e.get("data") or {}).get("verdict", "")).lower()
        if v not in APPROVED:
            return {"name": "H2", "passed": False,
                    "evidence": f"review_verdict is {v!r}, not one of {sorted(APPROVED)}"}
    return {"name": "H2", "passed": True,
            "evidence": f"{len(reviews)} review_verdict event(s), all approved"}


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
        urls = {str((e.get("data") or {}).get("url", "")) for e in prs}
        blob = " ".join(f"{(e.get('data') or {}).get('field','')}="
                        f"{(e.get('data') or {}).get('value','')}" for e in writes)
        if not any(u and u in blob for u in urls):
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


def check_loop_iteration(events: list[dict], use_gh: bool = True) -> dict:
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
        return {"name": "H5", "passed": False,
                "evidence": f"{n} iteration rounds exceeds {MAX_ROUNDS}"}
    return {"name": "H5", "passed": True, "evidence": f"{n} iteration round(s)"}


CHECKS = (
    check_pr_status,
    check_review_verdict,
    check_metadata_complete,
    check_no_open_blocked,
    check_loop_iteration,
)


def run_all(events: list[dict], use_gh: bool = True) -> list[dict]:
    """Run every hard check and attach the routing to each result.

    A failure that carries `bounce_to` and `reject_reason` can be acted on by
    a runner; one that only carries "FAIL" has to be read by a person first.
    """
    out = []
    for c in CHECKS:
        r = c(events, use_gh)
        route = HARD_GATE_TO_BOUNCE.get(r.get("name", ""), {})
        if route:
            r["check_name"] = route["name"]
            r["reject_reason"] = route["reject_reason"]
            r["bounce_to"] = route["bounce_to"]
        # The escape hatch: a human may have overridden this hard check. The
        # check's own verdict is not rewritten — the override rides alongside,
        # so the record shows both what the gate said and what a person said.
        by = _lib.live_bypass(events, r.get("name", ""))
        if by is None and route:
            by = _lib.live_bypass(events, route.get("name", ""))
        if by:
            r["bypassed"] = by
        out.append(r)
    return out


def live_bypasses(events: list[dict]) -> list[dict]:
    """Every override currently in force, however it was addressed.

    Bypasses may name a hard check (`H3`) or its route name
    (`metadata_complete`); both are accepted, so both are searched. This is
    the list a close-out has to surface — an override nobody sees is a hole.
    """
    names = ["H1", "H2", "H3", "H4", "H5"]
    names += [r["name"] for r in HARD_GATE_TO_BOUNCE.values()]
    found: dict[str, dict] = {}
    for n in names:
        b = _lib.live_bypass(events, n)
        if b:
            found[n] = b
    return list(found.values())


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="gate/finalize")
    p.add_argument("--workspace")
    p.add_argument("--trace")
    p.add_argument("--json", action="store_true")
    p.add_argument("--no-gh", action="store_true",
                   help="do not call gh; report UNVERIFIED instead")
    a = p.parse_args(argv)

    if not a.workspace and not a.trace:
        print("finalize: need --workspace or --trace", file=sys.stderr)
        return 2

    events = _lib.read_events(a.workspace, a.trace)
    results = run_all(events, use_gh=not a.no_gh)

    # A check a human overrode is still a failure the gate found. It is not
    # counted as one to bounce, because there is nobody left to bounce to —
    # the person has already decided. It is reported loudly either way.
    hard_failed = [r for r in results if not r["passed"] and "bypassed" not in r]
    bypassed = [r for r in results if "bypassed" in r]
    first = hard_failed[0] if hard_failed else None
    overrides = live_bypasses(events)

    if a.json:
        print(json.dumps({
            "passed": not hard_failed,
            "checks": results,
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
            else:
                mark = "ok  " if r["passed"] else "FAIL"
                print(f"{mark} {r['name']} {r['evidence']}")
        if first:
            print(f"     reject_reason: {first.get('reject_reason', 'other')}")
            print(f"     bounce_to: {first.get('bounce_to', _lib.DEFAULT_BOUNCE_TARGET)}")
        for b in overrides:
            print(f"     live bypass: {b.get('gate')} by {b.get('by')} — "
                  f"{b.get('reason')} (expires {b.get('expires_at')})")
    return 1 if hard_failed else 0


if __name__ == "__main__":
    sys.exit(main())

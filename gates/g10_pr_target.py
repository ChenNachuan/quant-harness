#!/usr/bin/env python3
"""G10 — a PR does not land on main.

The delivery route is a working branch into the team's integration branch.
Opening a PR straight at `main` skips the review and integration stages that
everything else assumes. The rule is checked against the real PR when `gh` can
reach it; offline, the trace's own `target_branch` is used and the result is
marked UNVERIFIED rather than silently trusted.

Refuses: target_branch in {main, master} · a real PR whose target is main when
it can be checked.
"""

from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import (  # noqa: E402
    Case, GateResult, INTEGRATION_BRANCH, base_is_deliverable, events_with,
    filter_issue_events, run_cli, _issue_key_of,
)

GATE_ID = "G10"
GATE_NAME = "pr_target_branch"
GATE_OWNERS = ("orchestrator", "dev", "dev-debug")
GATE_STOPS = "a pull request aimed at main instead of the integration branch"
BOUNCE_TARGET = "dev"
PR_URL_RE = re.compile(r"https://github\.com/([^/]+)/([^/]+)/pull/(\d+)")


def _live_target(url: str) -> tuple[str | None, str]:
    """Return (target_branch, how). `how` is verified | unverified:<why>."""
    if not shutil.which("gh"):
        return None, "unverified: gh not on PATH"
    m = PR_URL_RE.match(url.strip())
    if not m:
        return None, "unverified: not a GitHub PR url"
    owner, repo, num = m.groups()
    try:
        out = subprocess.run(
            ["gh", "pr", "view", num, "--repo", f"{owner}/{repo}",
             "--json", "baseRefName,isDraft,state"],
            capture_output=True, text=True, timeout=20, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, f"unverified: {exc}"
    if out.returncode != 0:
        return None, f"unverified: gh exited {out.returncode}"
    try:
        d = json.loads(out.stdout)
    except json.JSONDecodeError:
        return None, "unverified: gh returned non-JSON"
    return d.get("baseRefName"), "verified"


def check(events: list[dict], workspace=None, issue_key=None, live=None) -> GateResult:
    """`live` is a test seam. The self-test must not put a GitHub PR url in
    front of `gh` with the CLI on PATH — that is a real network request from
    the gate's own test suite. Live runs use `_live_target`.
    """
    events = filter_issue_events(events, issue_key=issue_key or _issue_key_of(events), workspace=workspace)
    live = live if live is not None else _live_target
    prs = events_with(events, "pr_created")
    if not prs:
        return GateResult(gate=GATE_ID, passed=True,
                          evidence="no PR opened in this run")

    problems: list[str] = []
    notes: list[str] = []

    for e in prs:
        d = e.get("data") or {}
        url = str(d.get("url", ""))
        claimed = str(d.get("target_branch", "")).strip()
        if not base_is_deliverable(claimed):
            problems.append(
                f"PR {url or '(no url)'} targets {claimed!r}, not "
                f"{INTEGRATION_BRANCH} or a release/* branch"
            )

        live_target, how = live(url)
        notes.append(f"{url or '(no url)'}: {how}")
        if live_target and not base_is_deliverable(live_target):
            problems.append(f"PR {url} really targets {live_target!r} ({how})")
        elif live_target and claimed and live_target != claimed:
            problems.append(
                f"PR {url} targets {live_target!r} but the trace claims {claimed!r}"
            )

    if problems:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="; ".join(problems),
            hint=f"retarget the PR at {INTEGRATION_BRANCH}; main is not a delivery route",
            detail={"problems": problems, "checks": notes},
        )
    return GateResult(gate=GATE_ID, passed=True,
                      evidence="; ".join(notes) if notes else "targets ok",
                      detail={"checks": notes})


def self_test() -> list[Case]:
    def pr(url: str, target: str) -> dict:
        return {"action": "pr_created", "actor": "dev", "phase": "P6",
                "data": {"url": url, "target_branch": target,
                         "source_branch": "f", "sha": "abc"}}

    # A GitHub-shaped url with `gh` on PATH makes the gate issue a real
    # `gh pr view` — from the self-test. The seam keeps the suite hermetic.
    def offline(_url):
        return None, "unverified: fixture"

    def make(label, events, expect_pass):
        def probe(_events, _ws, _e=events, _ok=expect_pass):
            return check(_e, live=offline)
        return Case(label, [], expect_pass, check_fn=probe)

    U = "https://github.com/o/r/pull/1"
    U2 = "https://github.com/o/r/pull/2"
    return [
        make("no-pr", [], True),
        make("target-develop", [pr(U, "develop")], True),
        make("target-release", [pr(U, "release/2026.10")], True),
        make("target-main", [pr(U, "main")], False),
        make("target-master", [pr(U, "master")], False),
        make("target-blank", [pr(U, "")], False),
        make("target-anything-else", [pr(U, "my-branch")], False),
        make("multi-pr-no-crash", [pr(U, "develop"), pr(U2, "develop")], True),
        make("multi-pr-second-bad", [pr(U, "develop"), pr(U2, "main")], False),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))

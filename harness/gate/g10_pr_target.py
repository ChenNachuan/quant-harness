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

from gate._lib import Case, GateResult, events_with, run_cli  # noqa: E402

GATE_ID = "G10"
GATE_NAME = "pr_target_branch"
GATE_OWNERS = ("orchestrator", "dev", "dev-debug")
GATE_STOPS = "a pull request aimed at main"
BOUNCE_TARGET = "dev"

FORBIDDEN = {"main", "master"}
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


def check(events: list[dict], workspace=None) -> GateResult:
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
        if claimed.lower() in FORBIDDEN:
            problems.append(f"PR {url or '(no url)'} targets {claimed!r}")

        live, how = _live_target(url)
        notes.append(f"{url or '(no url)'}: {how}")
        if live and live.lower() in FORBIDDEN:
            problems.append(f"PR {url} really targets {live!r} ({how})")
        elif live and claimed and live != claimed:
            problems.append(
                f"PR {url} targets {live!r} but the trace claims {claimed!r}"
            )

    if problems:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="; ".join(problems),
            hint="retarget the PR at the integration branch; main is not a delivery route",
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

    # Offline self-test: gh is not asked to resolve these fake urls, so the
    # verdict comes from the claimed target_branch alone.
    return [
        Case("target-develop", [pr("https://example.invalid/pr/1", "develop")], True),
        Case("target-main", [pr("https://example.invalid/pr/1", "main")], False),
        Case("target-master", [pr("https://example.invalid/pr/1", "master")], False),
        Case("no-pr", [], True),
    ]


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))

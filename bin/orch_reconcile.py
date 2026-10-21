#!/usr/bin/env python3
"""Orchestration reconcile — a stateless scan-decide-act CLI, not a scheduler.

The orchestrator is woken by a mention, runs this, and goes back to sleep.
There is no `while` loop anywhere in here. Each subcommand scans current
state, works out what is due right now, does it, and exits. State lives in
issue metadata, never in process memory, which is what makes this idempotent
and safe to re-run at any time.

Design rules, in order of how much they matter:

  1. Python reads data and executes actions. It makes **no LLM judgment**.
     The interesting decisions are the pure functions at the top; everything
     below them is plumbing.
  2. Failures degrade to a log line, they do not raise. A reconcile that
     crashes takes the orchestration with it.
  3. Refuse silent failure. The most dangerous bug in this kind of code is
     not an exception — it is "looked like it ran, did nothing, said nothing".
     Every branch that finds nothing to do distinguishes "query failed" from
     "genuinely nothing", and every action that defers says so in a comment.
  4. `--dry-run` prints and touches nothing.

Subcommands map to the orchestrator's wake checklist:

    reconcile-mr-merged      an MR merged out there -> write the sha back,
                             dispatch finalize. The workhorse.
    compute-next-iteration    dependency topology -> the next iteration to wake
    maybe-dispatch-finalize  everything merged -> dispatch finalize
    stuck-scan               an in-flight run went quiet -> poke it
    finalize-stale-scan      finalize kept failing -> make it visible

    compute-next-iteration   the pure function, exposed for tests and for
                             humans asking "who is next?"

    --self-test              fixtures for every pure function
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import tempfile
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent

# ── tuning knobs ─────────────────────────────────────────────────────────────
# A run with no visible progress for this long is stuck, not slow. Thirty
# minutes is long enough to cover a real code change and short enough that a
# dead run does not sit silent for a working afternoon.
STUCK_AFTER_SEC = 30 * 60

# How many finalize dispatches one reconcile pass will start. Backlog is
# drained over successive wakes rather than stampeding the finalize runtime.
MAX_FINALIZE_DISPATCH = 5

# After this many failed dispatch attempts the issue is escalated to a human
# instead of being retried forever. Success latches, failure does not.
FINALIZE_STALE_ATTEMPTS = 3

# The server returns at most 100 issues per `issue list` request and rejects
# anything larger, so a single `--limit 200` is a hard failure on every call
# and every subcommand dies at the same place. Asking for 200 and quietly
# keeping the first 100 would be worse: a reconcile that runs on a partial
# set looks exactly like one that ran on all of it.
PAGE_SIZE = 100

# A review verdict counts as "done" only in one of these states. Anything
# else — including a missing verdict — is not done.
APPROVED = ("APPROVED", "APPROVED_WITH_CAVEATS", "APPROVED_WITH_HUMAN_QUESTIONS")

# Terminal states we scan for merge writeback.
REVIEW_STATE = "in_review"
INFLIGHT_STATE = "in_progress"

# Metadata keys. Kept together because several of them are a latch: writing
# the right one is what stops a second dispatch.
META_PR_URL = "pr_url"
META_MERGE_SHA = "merge_commit_sha"
META_MR_ENTRIES = "mr_entries"
META_ITER_PLAN = "mr_iteration_plan"
META_FINALIZE_DISPATCH_SHA = "finalize_dispatch_sha"
#: What the latch holds when the dispatch had no merge sha to name.
NO_SHA_SENTINEL = "(no-sha)"
META_FINALIZE_ATTEMPTS = "finalize_dispatch_attempts"
META_FINALIZE_STALE_LATCH = "finalize_stale_escalated_attempts"
META_TASK_TYPE = "task_type"

# Long-form mention is the only thing that wakes a worker. A bare @name posts
# as text and wakes nobody.
MENTION_RE = re.compile(r"\[@([^\]]*)\]\(mention://(agent|squad)/([0-9a-fA-F-]+)\)")

# Multica's own subprocess must never surprise us with a locale-dependent
# error string; we only ever look at return codes and JSON.
_MULTICA_TIMEOUT = 60


class ReconcileError(Exception):
    """A failure that must be reported, not swallowed."""


# ═══════════════════════════════════════════════════════════════════════════
# Pure functions. No I/O, no globals, no clock reads. Everything below this
# line is plumbing; everything above it is the part worth unit-testing.
# ═══════════════════════════════════════════════════════════════════════════


def filter_candidates_needing_merge_writeback(issues: list[dict]) -> list[dict]:
    """Issues that have a PR recorded but no merge sha yet.

    This filter *is* the primary idempotency latch: once the sha is written
    the issue stops matching and drops out of the candidate set on the next
    pass. No flag to get wrong, no timestamp to skew.
    """
    out = []
    for i in issues:
        meta = i.get("metadata") or {}
        if meta.get(META_PR_URL) and not meta.get(META_MERGE_SHA):
            out.append(i)
    return out


def finalize_already_dispatched(meta: dict, sha: str) -> bool:
    """Has finalize already been dispatched for *this* merge?

    Compared by sha rather than by a boolean, deliberately: if a branch is
    merged, amended, and merged again, the new sha is a new merge and must be
    dispatched again. A boolean latch would swallow that.
    """
    # An empty sha is a real case, not an absent one: the `terminal_intent`
    # track (analysis/operation, no merge) and a legacy issue whose sha never
    # came back both dispatch with nothing to name. Returning False there --
    # and writing the latch only `if sha:` -- meant that track re-dispatched
    # finalize on every pass forever. Sentinel it.
    key = str(sha) if sha else NO_SHA_SENTINEL
    return str(meta.get(META_FINALIZE_DISPATCH_SHA) or "") == key


def compute_next_iteration(iter_plan: list[dict], mr_entries: list[dict]) -> dict | None:
    """The next iteration whose dependencies are satisfied, or None.

    "done" is two facts, not a claim: the review passed **and** the merge
    actually landed. Both, always. A review that passed on an unmerged MR is
    not done, because the whole point is the code being in the tree.

    Returns the first *pending* iteration whose `depends_on_mr` is empty or
    already done. "First satisfied", not "all satisfied" — one dispatch at a
    time keeps the chain legible. Returns None both when everything is done
    and when something is pending but blocked; callers must not treat None as
    an error, it is the "sit quietly" answer.
    """
    approved = set(APPROVED)
    done_iters = {
        e.get("iteration")
        for e in mr_entries
        if e.get("iteration") is not None
        and e.get("review_verdict") in approved
        and e.get(META_MERGE_SHA)
    }
    pending = [p for p in iter_plan if p.get("iteration") not in done_iters]
    if not pending:
        return None
    for p in pending:
        dep = p.get("depends_on_mr")
        if dep is None or dep in done_iters:
            return p
    return None


def compute_finalize_dispatch_reason(
    iter_plan: list[dict],
    mr_entries: list[dict],
    task_type: str | None,
    has_merged_code: bool,
) -> str | None:
    """Should finalize be dispatched, and on which track? None means no.

    Three tracks, because the fleet is not homogeneous:

      all_iterations_merged  went through plan, and every planned iteration
                             is merged. The strict path.
      legacy_mr_merged       no iteration plan at all, but a merge landed.
                             Old shape, still in flight, still has to close.
      terminal_intent        no code was ever meant to be delivered — an
                             analysis or an operation. Closes as cancelled.

    The tracks are named in the output on purpose. "Why did we think this was
    ready" has to be answerable after the fact.
    """
    if iter_plan:
        planned = {p.get("iteration") for p in iter_plan if p.get("iteration") is not None}
        merged = {
            e.get("iteration")
            for e in mr_entries
            if e.get("iteration") is not None and e.get(META_MERGE_SHA)
        }
        if planned and planned <= merged:
            return "all_iterations_merged"
        return None

    if has_merged_code:
        return "legacy_mr_merged"

    if task_type in ("analysis", "operation"):
        return "terminal_intent"
    return None


def is_stuck(updated_at_epoch: float | None, now_epoch: float, threshold_sec: int) -> bool:
    """No visible progress for longer than the threshold."""
    if updated_at_epoch is None:
        return True
    return (now_epoch - float(updated_at_epoch)) >= threshold_sec


def _as_int(raw) -> int:
    """metadata 值可能是 None / "" / "3" / 3。拿不到干净整数一律当 0。"""
    if raw in (None, ""):
        return 0
    try:
        return int(raw)
    except (TypeError, ValueError):
        return 0


def next_attempts(metadata: dict) -> int:
    """派单失败后 attempts 的下一个值。脏值当 0 起算，绝不抛。"""
    return _as_int(metadata.get(META_FINALIZE_ATTEMPTS)) + 1


def find_finalize_stale(issues: list[dict], attempts_limit: int) -> list[dict]:
    """从 issues 里找「派 finalize 反复失败、已烂在 in_review」的单。

    判据(三个全真才需升人):
      1. status == "in_review"           只有卡在收口的才算
      2. attempts >= threshold           偶发一次失败不升人
      3. 首次升人(already==0) 或持续恶化(attempts >= already + threshold)

    第 3 条用 threshold 间隔而非严格大于:attempts 每次 wake +1,
    严格大于会在稳态下每个 wake 都触发一次升人——闩起不到去重作用。
    用 threshold 间隔,升一次后要再积满一轮失败才二次升。

    Returns: [{"issue_id", "attempts", "already_at", "need_escalate"}, ...]
    """
    out = []
    for i in issues:
        # 防御式 status 过滤:key 存在且不匹配才拒;key 缺失时信调用方
        # (list_issues 已按 REVIEW_STATE 过滤,冗余判断若遇到 key 改名会静默扫零)
        _st = i.get("status") or i.get("state") or ""
        if _st and _st != REVIEW_STATE:
            continue
        meta = i.get("metadata") or {}
        attempts = _as_int(meta.get(META_FINALIZE_ATTEMPTS))
        if attempts < attempts_limit:
            continue
        already = _as_int(meta.get(META_FINALIZE_STALE_LATCH))
        out.append({
            "issue_id": i.get("id"),
            "attempts": attempts,
            "already_at": already,
            "need_escalate": already == 0 or attempts >= already + attempts_limit,
        })
    return [x for x in out if x["issue_id"]]


def find_upstream_pin(mr_entries: list[dict], iteration: int | None) -> str | None:
    """HEAD sha of the upstream MR this iteration depends on.

    Injected into the dispatch comment so a dev can pin an unmerged upstream
    branch and still compile. A parallelism accelerator, not a correctness
    mechanism — the dependency gate still holds.
    """
    if iteration is None:
        return None
    for e in mr_entries:
        if e.get("iteration") == iteration:
            return e.get("linked_submodule_mr_pin") or e.get(META_MERGE_SHA) or None
    return None


def validate_dispatch_mention(body: str, allowed_ids: set[str]) -> list[str]:
    """Problems with a dispatch comment's mention, empty when it is good.

    A dispatch without a long-form mention wakes nobody and the chain stops
    dead with no error anywhere. Two mentions wake two agents in parallel off
    one comment. A mention of someone outside the hand-off set is a routing
    bug. All three have happened in production; all three are cheap to catch
    before posting.
    """
    problems: list[str] = []
    found = MENTION_RE.findall(body)
    if not found:
        problems.append("no long-form mention: nothing will wake")
        return problems
    if len(found) > 1:
        problems.append(f"{len(found)} mentions in one comment: would wake {len(found)} agents")
    for _label, kind, uuid in found:
        if kind != "agent":
            problems.append(f"dispatch must mention an agent, found {kind}")
        if allowed_ids and uuid not in allowed_ids:
            problems.append(f"target {uuid} is not in the hand-off set")
    return problems


def pick_merged_pull_request(prs: list[dict]) -> dict | None:
    """The first PR whose state is merged.

    Deliberately keyed on `state`, not on a merge sha being present: PR
    snapshots frequently do not carry the sha at all, and "no sha in the
    snapshot" is not the same thing as "not merged".
    """
    for pr in prs:
        if str(pr.get("state") or "").lower() == "merged":
            return pr
    return None


# ═══════════════════════════════════════════════════════════════════════════
# Plumbing. Multica and GitHub access. Every call distinguishes "the query
# failed" from "the query succeeded and found nothing" — that distinction is
# the whole difference between a reconcile that works and one that silently
# pretends to.
# ═══════════════════════════════════════════════════════════════════════════


def find_multica() -> str:
    env = os.environ.get("MULTICA_BIN")
    if env and Path(env).is_file():
        return env
    from shutil import which

    hit = which("multica")
    if hit:
        return hit
    raise ReconcileError("multica CLI not found; set MULTICA_BIN or add it to PATH")


def run_json(cmd: list[str]) -> tuple[int, object]:
    """Run a command and parse stdout as JSON. (rc, parsed-or-None)."""
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, timeout=_MULTICA_TIMEOUT, check=False
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ReconcileError(f"{' '.join(cmd[:3])}… did not run: {exc}") from exc
    if proc.returncode != 0:
        return proc.returncode, None
    text = (proc.stdout or "").strip()
    if not text:
        return 0, None
    try:
        return 0, json.loads(text)
    except json.JSONDecodeError:
        return proc.returncode, None


def collect_pages(fetch, page_size: int = PAGE_SIZE) -> list[dict]:
    """Walk every page of a paginated list until it is exhausted.

    `fetch(offset)` returns a list, or `(list, has_more)` when the server
    says which it is. It must raise on failure. With `has_more` the signal is
    authoritative; without it, a page shorter than `page_size` ends the walk
    and a full page asks for the next one. Rows are de-duplicated by id,
    because a concurrent edit between two pages can shift the window and hand
    back the same issue twice — a duplicate would make the reconcile act on
    one issue twice, which is its own bug.

    Pure apart from `fetch`, so the paging rule is testable without a CLI.
    """
    rows: list[dict] = []
    seen: set[str] = set()
    offset = 0
    while True:
        got = fetch(offset)
        if isinstance(got, tuple):
            batch, has_more = got
        else:
            batch, has_more = got, None
        batch = list(batch or [])
        for r in batch:
            key = str(r.get("id") or r.get("identifier") or r.get("key") or id(r))
            if key in seen:
                continue
            seen.add(key)
            rows.append(r)
        if has_more is False:
            return rows
        if has_more is not True and len(batch) < page_size:
            return rows
        offset += page_size


def list_issues(status: str) -> list[dict]:
    """All issues in a status. Raises on query failure — never returns []."""
    mc = find_multica()

    def fetch(offset: int):
        rc, data = run_json([mc, "issue", "list", "--status", status,
                             "--limit", str(PAGE_SIZE), "--offset", str(offset),
                             "--output", "json"])
        if rc != 0:
            # The single most dangerous line to get wrong: an rc!=0 here that
            # returned [] would look exactly like "nothing to do", and the
            # whole reconcile would pretend to have run. That is why a failed
            # page raises even when earlier pages already returned rows.
            raise ReconcileError(
                f"issue list --status {status} offset {offset} failed rc={rc}")
        if data is None:
            return [], False
        if isinstance(data, dict):
            rows = list(data.get("issues") or [])
            return rows, data.get("has_more")
        return list(data or []), None

    return collect_pages(fetch)


def get_metadata(issue_id: str) -> dict:
    mc = find_multica()
    rc, data = run_json([mc, "issue", "metadata", "list", issue_id, "--output", "json"])
    if rc != 0:
        raise ReconcileError(f"metadata list {issue_id} failed rc={rc}")
    if isinstance(data, dict):
        rows = data.get("metadata") or data.get("items") or []
        if isinstance(rows, dict):
            return {str(k): (v.get("value") if isinstance(v, dict) else v) for k, v in rows.items()}
        return {
            str(r.get("key")): r.get("value")
            for r in rows
            if isinstance(r, dict) and r.get("key")
        }
    return {}


def set_metadata(issue_id: str, key: str, value: str) -> None:
    mc = find_multica()
    rc, _ = run_json([mc, "issue", "metadata", "set", issue_id,
                      "--key", key, "--value", str(value)])
    if rc != 0:
        raise ReconcileError(f"metadata set {issue_id}.{key} failed rc={rc}")


def get_pr_status(url: str) -> dict | None:
    """Live PR state, or None when gh is unavailable. None is not 'closed'."""
    from shutil import which

    if not which("gh"):
        return None
    m = re.match(r"https://github\.com/([^/]+)/([^/]+)/pull/(\d+)", (url or "").strip())
    if not m:
        return None
    owner, repo, num = m.groups()
    rc, data = run_json(
        ["gh", "pr", "view", num, "--repo", f"{owner}/{repo}",
         "--json", "state,baseRefName,mergeCommit,isDraft"]
    )
    return data if rc == 0 and isinstance(data, dict) else None


INTEGRATION_BRANCH = "develop"
RELEASE_PREFIX = "release/"
FORBIDDEN_BASES = {"main", "master"}


def _deliverable_base(base: str) -> bool:
    b = (base or "").strip().lower()
    if not b or b in FORBIDDEN_BASES:
        return False
    return b == INTEGRATION_BRANCH or b.startswith(RELEASE_PREFIX)


def _post_comment_path() -> str | None:
    for cand in (Path(__file__).resolve().parent / "post-comment",
                 Path(__file__).resolve().parent.parent / "bin" / "post-comment"):
        if cand.is_file():
            return str(cand)
    return None


def add_comment(issue_id: str, body: str, *, terminal: bool = False,
                action: str = "updated", agent: str = "orchestrator",
                summary: str = "") -> bool:
    """Post a comment through the one sanctioned path. True when it landed.

    This used to shell `multica issue comment add` directly, which made it the
    only route around every comment gate — the length caps, the language rule
    and the mention check never saw a word of it. Going through post-comment
    is not tidiness; it is the difference between a rule and a suggestion.

    Failure here must never abort the reconcile — but the caller gets the
    truth: a comment that did not land is not the same as one that did.
    """
    pc = _post_comment_path()
    if not pc:
        return False
    try:
        with tempfile.NamedTemporaryFile("w", suffix=".md", delete=False,
                                         encoding="utf-8") as fh:
            fh.write(body if body.endswith("\n") else body + "\n")
            path = fh.name
    except OSError:
        return False
    ok = False
    try:
        cmd = ["bash", pc, issue_id, "--content-file", path,
               "--agent", agent, "--action", action]
        if terminal:
            cmd.append("--terminal")
        if summary:
            cmd += ["--summary", summary]
        proc = subprocess.run(cmd, capture_output=True, text=True,
                              timeout=_MULTICA_TIMEOUT, check=False)
        ok = proc.returncode == 0
    except (OSError, subprocess.TimeoutExpired):
        ok = False
    finally:
        try:
            os.unlink(path)
        except OSError:
            pass
    return ok


def add_escalation(issue_id: str, body: str, summary: str) -> bool:
    """A terminal ask: Chinese, opens with a 结论, goes to a human. True when it landed."""
    return add_comment(issue_id, body, terminal=True, action="escalated",
                       agent="orchestrator", summary=summary)


# ═══════════════════════════════════════════════════════════════════════════
# Actions. Each is scan -> decide -> act, and each returns a report dict so
# the caller can print what happened instead of inferring it from silence.
# ═══════════════════════════════════════════════════════════════════════════


def action_reconcile_mr_merged(dry: bool) -> dict:
    """A merge landed out there. Record the fact and call finalize.

    Records the fact; does **not** close the issue. Closing is finalize's
    job and nobody else's — the historical bug this replaces is a reconcile
    that wrote `status=done` straight into the issue and walked past every
    gate we have.
    """
    report: dict = {"action": "reconcile-mr-merged", "scanned": 0,
                    "candidates": 0, "merged": 0, "dispatched": 0,
                    "deferred": 0, "errors": []}

    issues = list_issues(REVIEW_STATE)          # raises on failure
    report["scanned"] = len(issues)
    candidates = filter_candidates_needing_merge_writeback(issues)
    report["candidates"] = len(candidates)

    dispatched = 0
    for iss in candidates:
        if dispatched >= MAX_FINALIZE_DISPATCH:
            # Deferring is fine. Deferring *silently* is not: the issue sits
            # in in_review and a human would have no idea why nothing moved.
            report["deferred"] += 1
            if not dry:
                add_comment(iss.get("id", ""),
                            "Reconcile: this issue is ready for finalize but "
                            f"reached this pass's dispatch cap ({MAX_FINALIZE_DISPATCH}). "
                            "It will be dispatched on the next wake.")
            continue

        meta = get_metadata(iss["id"])
        url = meta.get(META_PR_URL) or ""
        live = get_pr_status(url)
        if live is None:
            # Unreachable is not "not merged". Say so rather than skip.
            report["errors"].append(
                f"{iss.get('identifier') or iss['id']}: cannot read PR state for {url}; "
                "check gh auth and the URL")
            continue
        if str(live.get("state") or "").lower() != "merged":
            continue

        # A merge into main is not a delivery, it is a violation. Recording
        # its sha would launder it into the evidence the gates read, and the
        # close-out would then look clean. Escalate and leave the record
        # untouched so the human can see what happened.
        base = str(live.get("baseRefName") or "").strip()
        if not _deliverable_base(base):
            ident = iss.get("identifier") or iss.get("id")
            report["errors"].append(
                f"{ident}: PR {url} was merged into {base!r} — main is not a "
                "delivery route; no merge_commit_sha recorded")
            # Every other write in this path checks `dry` first. This one did
            # not, so `reconcile-mr-merged --dry-run` still posted a real
            # Chinese escalation and woke a human to look at a rehearsal.
            if dry:
                continue
            add_escalation(
                iss["id"],
                "## 结论\n"
                f"PR {url} 合入了 `{base or 'unknown'}`，而不是 `{INTEGRATION_BRANCH}`。"
                "这是违规合并，我没有写入 merge_commit_sha。\n\n"
                "**需要你决定**：回滚该合并，或确认接受并让我按例外记录。",
                f"PR merged into {base!r}, not the integration branch",
            )
            continue

        sha = str((live.get("mergeCommit") or {}).get("oid") or "") if live.get("mergeCommit") else ""
        if not sha:
            # PR says merged but the sha did not come back. Writing a blank
            # sha would make the issue look merged-but-unverifiable forever;
            # skipping it silently would do the same. Surface it.
            report["errors"].append(
                f"{iss.get('identifier') or iss['id']}: PR {url} is merged but no "
                "merge commit sha came back; needs a human with token rights")
            continue

        report["merged"] += 1
        if finalize_already_dispatched(meta, sha):
            continue

        if dry:
            report["dispatched"] += 1
            continue

        try:
            set_metadata(iss["id"], META_MERGE_SHA, sha)
            entries = meta.get(META_MR_ENTRIES)
            if isinstance(entries, str):
                try:
                    entries = json.loads(entries)
                except json.JSONDecodeError:
                    entries = []
            entries = list(entries or [])
            entries.append({"mr_url": url, META_MERGE_SHA: sha})
            set_metadata(iss["id"], META_MR_ENTRIES, json.dumps(entries))
        except ReconcileError as exc:
            report["errors"].append(f"{iss.get('identifier') or iss['id']}: writeback failed: {exc}")
            continue

        # Dispatch via the shared single point — 幂等/清零/累加只有一处.
        outcome = dispatch_finalize(iss["id"], sha, meta,
                                    reason="mr_merged", dry=False)
        if outcome == "dispatched":
            dispatched += 1
            report["dispatched"] += 1
        elif outcome == "failed":
            attempts = next_attempts(meta)
            add_comment(iss.get("id", ""),
                        f"Reconcile: finalize dispatch FAILED (attempt {attempts}); "
                        "will escalate if it keeps failing")
            report["errors"].append(
                f"{iss.get('identifier') or iss['id']}: finalize dispatch failed")
        # outcome == "already": 幂等跳过,不留噪声

    return report


def dispatch_finalize(iid: str, sha: str, metadata: dict, reason: str,
                      dry: bool = False) -> str:
    """派 finalize 收口。单点，被两个入口共用。

    幂等:同一 sha 已派过就不再派(finalize_dispatch_sha 闩)
    成功:记 sha + del 清零 attempts(本单不再算滞留)
    失败:累加 finalize_dispatch_attempts —— finalize-stale-scan 的数据源

    Returns "dispatched" / "already" / "failed".
    """
    if dry:
        print(f"[dry-run] would dispatch finalize for {iid} "
              f"(sha={sha[:12] or 'EMPTY'})", file=sys.stderr)
        return "dispatched"

    if finalize_already_dispatched(metadata, sha):
        return "already"

    ok = _dispatch_finalize_by_id(iid, sha, reason)
    if ok:
        try:
            set_metadata(iid, META_FINALIZE_DISPATCH_SHA,
                         str(sha) if sha else NO_SHA_SENTINEL)
        except ReconcileError as exc:
            print(f"[dispatch-finalize] sha latch write failed for {iid}: {exc}",
                  file=sys.stderr)
        # del 清零而非 set 0 —— 让 find_finalize_stale 的 _as_int 直接拿到 0,
        # 也使 metadata 不残留历史噪声。闩和 counter 一起清,
        # 否则残留的 latch 会推迟下一轮升人一个周期。
        try:
            set_metadata(iid, META_FINALIZE_ATTEMPTS, "")
            set_metadata(iid, META_FINALIZE_STALE_LATCH, "")
        except ReconcileError as exc:
            print(f"[dispatch-finalize] clear failed for {iid}: {exc}",
                  file=sys.stderr)
        return "dispatched"

    # 失败:累加 attempts。这是 finalize-stale-scan 唯一的数据源。
    # 不累加,滞留单永远扫不出来,整条兜底链是死的。
    attempts = next_attempts(metadata)
    try:
        set_metadata(iid, META_FINALIZE_ATTEMPTS, str(attempts))
    except ReconcileError as exc:
        print(f"[dispatch-finalize] attempts write failed for {iid}: {exc}",
              file=sys.stderr)
    return "failed"


def build_finalize_dispatch(sha: str, reason: str, uuid: str) -> tuple[str, list[str]]:
    """The close-out dispatch body, and what is wrong with its mention.

    Pure, so the shape can be tested without a roster. `_dispatch_finalize_by_id`
    used to build the body and probe it with `MENTION_RE.search`, which only
    answers "is there a mention" — it would happily post a comment carrying
    TWO mentions (waking two agents in parallel off one dispatch) or one
    naming a squad (waking nobody a dispatch can talk to). The body goes
    through `validate_dispatch_mention`, the function written for exactly this
    and previously called from nowhere but its own self-test.
    """
    body = (
        f"Merge recorded (`{sha[:12] or 'N/A'}`). Ready for close-out.\n\n"
        f"Reason: {reason}\n\n"
        f"[@Finalize](mention://agent/{uuid}) please run the hard gates "
        "and the AC judgement."
    )
    return body, validate_dispatch_mention(body, set())


def _dispatch_finalize_by_id(iid: str, sha: str, reason: str) -> bool:
    """发 mention 派 finalize。True = 派成功。"""
    body, problems = build_finalize_dispatch(sha, reason,
                                             _resolve_agent_uuid("Finalize") or "")
    if problems:
        add_escalation(
            iid,
            "## 结论\n"
            "收口派单失败：mention 形状不对，发出去也叫不醒人。\n\n"
            f"**问题**：{'; '.join(problems)}\n\n"
            "**需要你决定**：手工收口，或修正 roster 后重跑 reconcile。",
            "finalize dispatch mention is unusable: " + "; ".join(problems),
        )
        return False
        add_escalation(
            iid,
            "## 结论\n"
            "收口派单失败：找不到名为 `Finalize` 的 agent，mention 发不出去。\n\n"
            "**需要你决定**：在 Multica 建一条 `Finalize` 记录，或由你手工收口。",
            "finalize dispatch could not resolve a roster uuid",
        )
        return False
    try:
        return add_comment(iid, body)
    except Exception:  # noqa: BLE001
        return False


def _resolve_agent_uuid(name: str) -> str | None:
    """Agent uuid from the live roster, never a name fuzzy-match.

    Name matching across workspaces is how one team's orchestrator wakes
    another team's. Exact uuid or nothing.
    """
    try:
        mc = find_multica()
        rc, data = run_json([mc, "agent", "list", "--output", "json"])
    except ReconcileError:
        return None
    if rc != 0 or not isinstance(data, list):
        return None
    # Collect before deciding. Returning the first case-insensitive match woke
    # whichever record happened to be listed first when a workspace held two
    # agents under one name, and an archived record -- one no agent runs -- was
    # a valid target. `bin/mention.find_entry` and `scripts/sync-agents.py`'s
    # `_index` refuse the same two shapes for the same reason: a name that is
    # not a name must not resolve.
    hits = [
        a for a in data
        if str(a.get("name") or "").lower() == name.lower() and not a.get("archived_at")
    ]
    if len(hits) != 1:
        return None
    return hits[0].get("id")


def action_stuck_scan(dry: bool, now: float | None = None) -> dict:
    """Poke runs that went quiet. A silent run is the worst kind of broken."""
    report: dict = {"action": "stuck-scan", "scanned": 0, "stuck": 0, "poked": 0}
    now = time.time() if now is None else now
    issues = list_issues(INFLIGHT_STATE)
    report["scanned"] = len(issues)

    for iss in issues:
        raw = iss.get("updated_at") or iss.get("updatedAt")
        ts = _parse_ts(raw)
        if not is_stuck(ts, now, STUCK_AFTER_SEC):
            continue
        report["stuck"] += 1
        if dry:
            report["poked"] += 1
            continue
        target = iss.get("assignee_name") or iss.get("assignee") or ""
        uuid = _resolve_agent_uuid(target) if target else None
        if not uuid:
            # A poke with no real mention is a comment nobody sees. Rather
            # than post noise, record why we did not.
            report.setdefault("skipped", []).append(
                f"{iss.get('identifier') or iss['id']}: no agent uuid for {target!r}")
            continue
        # A poke that did not land is not a poke. `add_comment` returning
        # False was ignored and the counter went up anyway -- the very
        # "looked like it ran, did nothing" failure this module exists to
        # prevent.
        if add_comment(
            iss.get("id", ""),
            f"Reconcile: no progress for over {STUCK_AFTER_SEC // 60} minutes. "
            f"[@{target}](mention://agent/{uuid}) please report status or hand off.",
        ):
            report["poked"] += 1
        else:
            report.setdefault("errors", []).append(
                f"{iss.get('identifier') or iss['id']}: poke did not land")
    return report


def action_finalize_stale_scan(dry: bool) -> dict:
    """扫 in_review 里派 finalize 反复失败的滞留单 → 升人(G24 兜底)。"""
    report: dict = {"action": "finalize-stale-scan", "scanned": 0,
                    "stale": 0, "escalated": 0, "ids": []}
    issues = list_issues(REVIEW_STATE)
    report["scanned"] = len(issues)
    stale = find_finalize_stale(issues, FINALIZE_STALE_ATTEMPTS)
    report["stale"] = len(stale)
    report["ids"] = [s["issue_id"] for s in stale]

    to_escalate = [s for s in stale if s["need_escalate"]]
    if not to_escalate:
        return report  # 没有新恶化的单。已升过且未再恶化的被幂等门挡住,不重发

    for s in to_escalate:
        iid, attempts = s["issue_id"], s["attempts"]
        if dry:
            report["escalated"] += 1
            continue
        # 终局评论:读者是要排查的人 → 中文 + ## 结论,走唯一合法评论路径
        body = (
            "## 结论\n"
            f"本单派 finalize 已连续失败 {attempts} 次，卡在 in_review 无法收口，需人工排查。\n\n"
            "**最可能原因**：`finalize` 不在本 squad roster 内，或其 runtime offline，"
            "派单请求无人可唤醒。\n\n"
            "**人工三步**：\n"
            "1. 确认 `finalize` 在 roster 内且 runtime online\n"
            "2. 修好后本单会在下次对账自动重派；或用 `bin/gate-bypass` 带证据人工放行\n"
            "3. 升级原因：G24 把收口收成 finalize 独占后，派不动会静默滞留，本告警把它暴露出来"
        )
        posted = add_escalation(iid, body,
                                f"finalize dispatch failed {attempts}x, unreachable")
        if posted:
            report["escalated"] += 1
            # 落门:记下"在 attempts=几 时升过人",下次同值不再发,涨了才再发。
            # 只在 escalation 确实落地后才写 —— add_comment 失败是静默的,
            # 写了闩就等于告诉自己"升过了",human 永远收不到。
            try:
                set_metadata(iid, META_FINALIZE_STALE_LATCH, str(attempts))
            except ReconcileError as exc:
                print(f"[finalize-stale] latch write failed for {iid}: {exc}",
                      file=sys.stderr)
        else:
            report.setdefault("errors", []).append(
                f"{iid}: escalation comment did not land; will retry")
    return report


SNAPSHOT_FIELD = "roadmap_children"
TRACKER_TYPE_FIELD = "task_type"
TRACKER_TYPE = "roadmap"
EXTENT_FIELD = "roadmap_stages"


def g28_stage_gaps(stages: dict, known: int) -> list[str]:
    """G28's own gap rule, not a second copy of it.

    A snapshot producer that re-implements the consumer's predicate is how
    the two drift: the feed starts writing something the gate cannot judge,
    and both sides stay green. Borrow the predicate; there is one.
    """
    root = Path(__file__).resolve().parent.parent
    if str(root) not in sys.path:
        sys.path.insert(0, str(root))
    from gates.g28_roadmap_advanced import stage_gaps  # noqa: PLC0415
    return stage_gaps(stages, known)


def roadmap_snapshot(children: dict, known: int | None) -> tuple[dict | None, str | None]:
    """Pure: `multica issue children` JSON -> the one shape G28 reads.

    Returns `(snapshot, skip_reason)`; exactly one of the two is None.

    The snapshot is `{"stages": {n: [status, ...]}, "known_stages": N}` --
    the values are child **status** strings, because `stage_gaps` compares
    them against `DONE_STATUSES`. A snapshot carrying identifiers cannot be
    judged complete, and the tracker's old hand-written metadata did exactly
    that (`{"1": [["QUANT-4","done"]], ..., "known": 13}`), which is why the
    feed could be alive and still unreadable.

    `known` is the highest stage the roadmap defines. It is **not** guessable:
    `max(observed stages)` would call the highest stage the legitimate end,
    which is the precise shape that hid QUANT-3 (roadmap defined 13 stages,
    the chain stopped after S3, nothing looked wrong). An unknown extent is
    therefore a reason to write nothing, not a number to invent.
    """
    if not isinstance(children, dict):
        return None, "children payload is not an object"
    if not isinstance(known, int) or isinstance(known, bool) or known < 1:
        return None, (
            f"{EXTENT_FIELD} is not a positive integer — the roadmap's extent "
            f"is a recorded fact, not a guess"
        )
    rows = children.get("stages")
    if not isinstance(rows, list):
        return None, "children payload has no stages list"
    stages: dict[int, list[str]] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            n = int(row.get("stage"))
        except (TypeError, ValueError):
            continue
        statuses: list[str] = []
        for iss in row.get("issues") or []:
            if isinstance(iss, dict):
                statuses.append(str(iss.get("status") or "unknown"))
        stages[n] = statuses
    return {"stages": stages, "known_stages": known}, None


def _trackers(limit_to: str | None) -> list[dict]:
    """Roadmap trackers: a parent with `task_type=roadmap`, or one named key."""
    if limit_to:
        return [{"id": limit_to, "identifier": limit_to}]
    found: list[dict] = []
    for state in ("in_progress", "in_review", "todo", "backlog", "open", "done"):
        try:
            found.extend(list_issues(state))
        except ReconcileError:
            continue
    out = []
    for iss in found:
        meta = iss.get("metadata") or {}
        if str(meta.get(TRACKER_TYPE_FIELD) or "") == TRACKER_TYPE:
            out.append(iss)
    return out


def _extent_for(iss: dict, override: int | None) -> int | None:
    """Where the roadmap's stage count comes from. Never inferred."""
    if isinstance(override, int) and not isinstance(override, bool) and override >= 1:
        return override
    meta = iss.get("metadata") or {}
    raw = meta.get(EXTENT_FIELD)
    try:
        n = int(str(raw).strip())
    except (TypeError, ValueError):
        return None
    return n if n >= 1 else None


def action_roadmap_scan(dry: bool, tracker: str | None = None,
                        known_stages: int | None = None) -> dict:
    """Emit a `roadmap_children` snapshot so G28 has something to read.

    G28 was a dead gate: its docstring admitted no producer wrote
    `roadmap_children`, so every real run took "no snapshot on record" and
    passed. A gate that can never fail gives "all green" false confidence.

    The write goes through `bin/mc metadata set`, the one path that lands the
    fact in both layers at once -- the tracker record and the trace the gates
    read. Calling `multica issue metadata set` directly, the way this file's
    other `set_metadata` does, would store the value where G28 never looks.
    """
    report = {"action": "roadmap-scan", "trackers": 0, "snapshots": 0,
              "skipped": 0, "errors": []}
    for iss in _trackers(tracker):
        ident = str(iss.get("identifier") or iss.get("id") or "")
        iid = str(iss.get("id") or ident)
        known = _extent_for(iss, known_stages)
        if known is None:
            report["skipped"] += 1
            report["errors"].append(
                f"{ident}: no {EXTENT_FIELD} on record — write "
                f"`bin/mc metadata set {ident} --key {EXTENT_FIELD} "
                f"--value <N>` from docs/ROADMAP.md's stage table first"
            )
            continue
        report["trackers"] += 1
        try:
            rc, data = run_json([find_multica(), "issue", "children", iid,
                                 "--output", "json"])
        except ReconcileError as exc:
            report["errors"].append(f"{ident}: {exc}")
            continue
        if rc != 0 or not isinstance(data, dict):
            report["errors"].append(f"{ident}: issue children failed rc={rc}")
            continue
        snap, skip = roadmap_snapshot(data, known)
        if snap is None:
            report["skipped"] += 1
            report["errors"].append(f"{ident}: {skip}")
            continue
        payload = json.dumps(snap, ensure_ascii=False, sort_keys=True)
        if dry:
            report["snapshots"] += 1
            continue
        if not _mc_metadata_set(iid, SNAPSHOT_FIELD, payload):
            report["errors"].append(f"{ident}: snapshot write failed")
            continue
        report["snapshots"] += 1
    return report


def _mc_metadata_set(issue_id: str, key: str, value: str) -> bool:
    """Write through bin/mc, so the dual-write sees it. False when it did not land."""
    for cand in (Path(__file__).resolve().parent / "mc",
                 Path(__file__).resolve().parent.parent / "bin" / "mc"):
        if not cand.is_file():
            continue
        try:
            proc = subprocess.run(
                [sys.executable, "-I", str(cand), "metadata", issue_id,
                 "set", key, value],
                capture_output=True, text=True, timeout=_MULTICA_TIMEOUT,
                check=False,
            )
            return proc.returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False
    return False


def action_maybe_dispatch_finalize(dry: bool) -> dict:
    """Everything that should be closed out, on whichever track applies."""
    report: dict = {"action": "maybe-dispatch-finalize", "scanned": 0,
                    "ready": 0, "tracks": {}, "dispatched": 0}
    issues = list_issues(REVIEW_STATE)
    report["scanned"] = len(issues)

    for iss in issues:
        meta = get_metadata(iss["id"])
        entries = _as_list(meta.get(META_MR_ENTRIES))
        plan = _as_list(meta.get(META_ITER_PLAN))
        merged = any(e.get(META_MERGE_SHA) for e in entries) or bool(meta.get(META_MERGE_SHA))
        reason = compute_finalize_dispatch_reason(
            plan, entries, meta.get(META_TASK_TYPE), merged
        )
        if not reason:
            continue
        report["ready"] += 1
        report["tracks"][reason] = report["tracks"].get(reason, 0) + 1
        # The per-pass cap the reconcile path already honours. Without it one
        # pass over a large `in_review` backlog started an unbounded number of
        # finalize runs.
        if report["dispatched"] >= MAX_FINALIZE_DISPATCH:
            report.setdefault("deferred", []).append(iss.get("identifier") or iss["id"])
            continue
        sha = meta.get(META_MERGE_SHA) or ""
        if finalize_already_dispatched(meta, sha):
            continue
        # 与 reconcile-mr-merged 共用同一派单单点,幂等/累加/清零逻辑只有一处
        outcome = dispatch_finalize(iss["id"], str(sha), meta,
                                    reason=reason, dry=dry)
        if outcome == "dispatched":
            report["dispatched"] += 1
        elif outcome == "failed":
            report.setdefault("errors", []).append(
                f"{iss.get('identifier') or iss['id']}: finalize dispatch failed")
    return report


def action_compute_next(issue_id: str) -> dict:
    """Answer "who is next" without dispatching anything."""
    meta = get_metadata(issue_id)
    entries = _as_list(meta.get(META_MR_ENTRIES))
    plan = _as_list(meta.get(META_ITER_PLAN))
    nxt = compute_next_iteration(plan, entries)
    return {"action": "compute-next-iteration", "next": nxt,
            "planned": len(plan), "entries": len(entries)}


def _as_list(raw) -> list:
    """Metadata may hold a JSON string or a list. Accept both."""
    if isinstance(raw, list):
        return raw
    if isinstance(raw, str) and raw.strip():
        try:
            parsed = json.loads(raw)
        except json.JSONDecodeError:
            return []
        return parsed if isinstance(parsed, list) else []
    return []


def _parse_ts(raw) -> float | None:
    """RFC3339 or epoch -> epoch seconds. None when unparseable."""
    if raw is None:
        return None
    if isinstance(raw, (int, float)):
        return float(raw)
    s = str(raw).strip()
    if not s:
        return None
    if re.fullmatch(r"\d+(\.\d+)?", s):
        return float(s)
    try:
        from datetime import datetime, timezone

        dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        return dt.timestamp()
    except ValueError:
        return None


# ═══════════════════════════════════════════════════════════════════════════
# Self-test. Fixtures for the pure functions only — the plumbing is exercised
# against the real CLI or not at all, and a unit test that fakes subprocess
# proves nothing about the thing that actually breaks.
# ═══════════════════════════════════════════════════════════════════════════


def self_test() -> int:
    failed = 0

    def check(label: str, got, want) -> None:
        nonlocal failed
        if got == want:
            print(f"ok   {label}")
        else:
            failed += 1
            print(f"FAIL {label}: got {got!r} want {want!r}")

    # filter: the primary idempotency latch
    issues = [
        {"id": "a", "metadata": {"pr_url": "u", "merge_commit_sha": ""}},
        {"id": "b", "metadata": {"pr_url": "u", "merge_commit_sha": "dead"}},
        {"id": "c", "metadata": {"pr_url": "", "merge_commit_sha": ""}},
    ]
    check("filter keeps only sha-less PRs",
          [i["id"] for i in filter_candidates_needing_merge_writeback(issues)], ["a"])

    # latch: keyed on sha, so a re-merge dispatches again
    check("latch off on empty sha", finalize_already_dispatched({"x": 1}, ""), False)
    check("latch on same sha",
          finalize_already_dispatched({META_FINALIZE_DISPATCH_SHA: "abc"}, "abc"), True)
    check("latch off on new sha (re-merge)",
          finalize_already_dispatched({META_FINALIZE_DISPATCH_SHA: "abc"}, "def"), False)

    # next iteration: done is review-approved AND merged, never either alone
    plan = [
        {"iteration": 1, "depends_on_mr": None},
        {"iteration": 2, "depends_on_mr": 1},
        {"iteration": 3, "depends_on_mr": 2},
    ]
    check("empty entries -> iter 1",
          (compute_next_iteration(plan, []) or {}).get("iteration"), 1)
    check("review approved but unmerged is NOT done",
          (compute_next_iteration(plan, [
              {"iteration": 1, "review_verdict": "APPROVED", "merge_commit_sha": ""}
          ]) or {}).get("iteration"), 1)
    check("merged but not approved is NOT done",
          (compute_next_iteration(plan, [
              {"iteration": 1, "review_verdict": "MUST_FIX", "merge_commit_sha": "s"}
          ]) or {}).get("iteration"), 1)
    check("approved and merged unlocks the dependent",
          (compute_next_iteration(plan, [
              {"iteration": 1, "review_verdict": "APPROVED", "merge_commit_sha": "s"}
          ]) or {}).get("iteration"), 2)
    # `check(..., compute_next_iteration(plan, X), compute_next_iteration(plan, X))`
    # compared a call to itself and could not fail. It also tested the wrong
    # thing: the label said "blocked dependency" but iteration 1 has
    # `depends_on_mr: None`, so it is never blocked and IS the answer.
    # Expectations are hand-written literals -- if the implementation drifts,
    # these go red.
    check("approved-but-unmerged is still the next thing",
          compute_next_iteration(plan, [
              {"iteration": 1, "review_verdict": "APPROVED", "merge_commit_sha": ""},
          ]),
          {"iteration": 1, "depends_on_mr": None})
    # A dependency that never completes blocks its successor.
    check("blocked dependency -> None, not an error",
          compute_next_iteration([{"iteration": 1, "depends_on_mr": 99}], []), None)
    check("a completed dependency unblocks its successor",
          compute_next_iteration(
              [{"iteration": 1, "depends_on_mr": None},
               {"iteration": 2, "depends_on_mr": 1}],
              [{"iteration": 1, "review_verdict": "APPROVED",
                "merge_commit_sha": "s"}]),
          {"iteration": 2, "depends_on_mr": 1})
    check("all done -> None",
          compute_next_iteration(plan, [
              {"iteration": 1, "review_verdict": "APPROVED", "merge_commit_sha": "a"},
              {"iteration": 2, "review_verdict": "APPROVED_WITH_CAVEATS", "merge_commit_sha": "b"},
              {"iteration": 3, "review_verdict": "APPROVED", "merge_commit_sha": "c"},
          ]), None)

    # finalize dispatch reason: three tracks
    merged_entry = [{"iteration": 1, "merge_commit_sha": "s"}]
    check("strict: all merged",
          compute_finalize_dispatch_reason([{"iteration": 1}], merged_entry, "development", True),
          "all_iterations_merged")
    check("strict: not all merged yet",
          compute_finalize_dispatch_reason(
              [{"iteration": 1}, {"iteration": 2}],
              [{"iteration": 1, "merge_commit_sha": "s"}], "development", True), None)
    check("legacy: no plan but merged",
          compute_finalize_dispatch_reason([], merged_entry, "development", True),
          "legacy_mr_merged")
    check("terminal: analysis with no code",
          compute_finalize_dispatch_reason([], [], "analysis", False),
          "terminal_intent")
    check("terminal: development with nothing merged is not ready",
          compute_finalize_dispatch_reason([], [], "development", False), None)

    # stuck
    check("no timestamp counts as stuck", is_stuck(None, 10_000, 60), True)
    check("fresh is not stuck", is_stuck(9_990, 10_000, 60), False)
    check("stale is stuck", is_stuck(9_000, 10_000, 60), True)

    # stale finalize — three conditions: in_review + over threshold + not yet escalated
    def _child(iid, status, attempts=None, latch=None):
        meta = {}
        if attempts is not None:
            meta[META_FINALIZE_ATTEMPTS] = attempts
        if latch is not None:
            meta[META_FINALIZE_STALE_LATCH] = latch
        return {"id": iid, "status": status, "metadata": meta}

    T = FINALIZE_STALE_ATTEMPTS
    # finalize-unreachable-rots-in-review: 过阈值且从未升过 → 必须被抓
    r = find_finalize_stale([_child("QU-1", "in_review", attempts=T)], T)
    check("stale in_review is caught",
          len(r) == 1 and r[0]["need_escalate"], True)
    # below-threshold-not-escalated: 偶发一次失败不升人
    check("below threshold is not stale",
          find_finalize_stale([_child("QU-2", "in_review", attempts=T - 1)], T), [])
    # not-in-review-is-not-stale: in_progress 归 stuck-scan 管
    check("non in_review is not stale",
          find_finalize_stale([_child("QU-3", "in_progress", attempts=T + 5)], T), [])
    # already-escalated-same-attempts-no-refire: 同一 attempts 值只升一次
    r = find_finalize_stale([_child("QU-4", "in_review", attempts=T, latch=T)], T)
    check("already escalated same value is latched",
          len(r) == 1 and not r[0]["need_escalate"], True)
    # attempts-increased-but-below-gap: 涨了但不到 threshold 间隔,不复升
    r = find_finalize_stale([_child("QU-5", "in_review", attempts=T + 2, latch=T)], T)
    check("small growth does not re-escalate",
          len(r) == 1 and not r[0]["need_escalate"], True)
    # attempts-grew-by-full-threshold: 持续恶化(积满一轮)必须二次升
    r = find_finalize_stale([_child("QU-5b", "in_review", attempts=T * 2, latch=T)], T)
    check("escalation refires after full threshold gap",
          len(r) == 1 and r[0]["need_escalate"], True)
    # garbage-attempts-value-is-zero: 脏值当 0,不炸、不误升
    check("garbage attempts is zero",
          find_finalize_stale([_child("QU-6", "in_review", attempts="oops")], T), [])

    # next_attempts / _as_int
    check("next_attempts from empty is 1", next_attempts({}), 1)
    check("next_attempts from garbage is 1", next_attempts({META_FINALIZE_ATTEMPTS: "oops"}), 1)
    check("next_attempts increments", next_attempts({META_FINALIZE_ATTEMPTS: "2"}), 3)

    # dispatch mention: three failure modes that all look fine in review
    good = "go [@Dev](mention://agent/aaaaaaaa-1111-1111-1111-111111111111) please"
    allowed = {"aaaaaaaa-1111-1111-1111-111111111111"}
    check("a good dispatch mention passes", validate_dispatch_mention(good, allowed), [])
    check("bare @name is refused",
          bool(validate_dispatch_mention("go @Dev please", allowed)), True)
    check("two mentions are refused",
          bool(validate_dispatch_mention(
              "[@Dev](mention://agent/aaaaaaaa-1111-1111-1111-111111111111) "
              "[@Test](mention://agent/bbbbbbbb-2222-2222-2222-222222222222)", allowed)), True)
    check("out-of-set target is refused",
          bool(validate_dispatch_mention(
              "[@X](mention://agent/bbbbbbbb-2222-2222-2222-222222222222)", allowed)), True)

    # #88 — the dispatch path must use the same validator. `MENTION_RE.search`
    # only asks "is there a mention", so a body with two of them (waking two
    # agents in parallel) or one naming nobody went out.
    ok_body, ok_probs = build_finalize_dispatch(
        "deadbeefcafe", "all merged", "aaaaaaaa-1111-1111-1111-111111111111")
    check("a well-formed close-out dispatch is accepted", ok_probs, [])
    check("it carries exactly one agent mention", len(MENTION_RE.findall(ok_body)), 1)
    _, two_probs = build_finalize_dispatch(
        "deadbeefcafe",
        "go [@A](mention://agent/aaaaaaaa-1111-1111-1111-111111111111)",
        "bbbbbbbb-2222-2222-2222-222222222222")
    check("a second mention in the reason is refused", bool(two_probs), True)
    _, none_probs = build_finalize_dispatch("deadbeefcafe", "all merged", "")
    check("a dispatch with no resolvable uuid is refused", bool(none_probs), True)

    # roadmap snapshot — the one shape G28 reads. The values are child
    # STATUS strings (what `stage_gaps` compares against DONE_STATUSES), not
    # identifiers; a snapshot that carries keys can never be judged complete.
    def _kids(stage, *statuses):
        return {"stage": stage, "total": len(statuses), "done": 0,
                "issues": [{"identifier": f"K-{stage}-{i}", "status": s}
                           for i, s in enumerate(statuses)]}

    real_children = {
        "stages": [_kids(1, "done", "done"), _kids(2, "done"),
                   _kids(3, "done", "done", "done")],
        "total": 6, "unstaged": [],
    }
    snap, skip = roadmap_snapshot(real_children, 13)
    check("snapshot is emitted when the extent is known", skip is None, True)
    check("values are statuses, not identifiers",
          (snap or {}).get("stages"),
          {1: ["done", "done"], 2: ["done"], 3: ["done", "done", "done"]})
    check("known_stages rides through",
          (snap or {}).get("known_stages"), 13)

    # The extent is not guessable. `known_stages = max(observed)` would make
    # `stage_gaps` treat the highest observed stage as the legitimate end --
    # the exact shape that hid QUANT-3, where the roadmap defined 13 stages
    # and the chain stopped dead after S3.
    snap, skip = roadmap_snapshot(real_children, None)
    check("an unknown extent is not guessed",
          snap is None and bool(skip), True)

    # QUANT-3's failure shape must land as a gap once the feed is live.
    qu3 = {"stages": [_kids(1, "done", "done", "done"), _kids(2, "done"),
                      _kids(3, "done", "done", "done")],
           "total": 6, "unstaged": []}
    snap, skip = roadmap_snapshot(qu3, 13)
    gaps = g28_stage_gaps((snap or {}).get("stages") or {},
                          (snap or {}).get("known_stages") or 0)
    check("a finished stage with no successor is a gap", bool(gaps), True)

    # The last stage completing is a legitimate end, not a gap.
    snap, _ = roadmap_snapshot(real_children, 3)
    check("the last stage is a legitimate end",
          g28_stage_gaps((snap or {}).get("stages") or {},
                         (snap or {}).get("known_stages") or 0), [])

    # merged PR picker keys on state, not on a sha being present
    check("picks the merged one regardless of sha",
          (pick_merged_pull_request([
              {"state": "open", "mergeCommit": None},
              {"state": "merged", "mergeCommit": None},
          ]) or {}).get("state"), "merged")
    check("nothing merged -> None",
          pick_merged_pull_request([{"state": "open"}]), None)

    # upstream pin
    check("pin comes from the matching entry",
          find_upstream_pin([{"iteration": 2, "linked_submodule_mr_pin": "pin"}], 2), "pin")
    check("no entry -> no pin", find_upstream_pin([], 2), None)

    # delivery route. A merge into main is a violation, not a delivery, and
    # recording its sha would launder it into the evidence the gates read.
    check("develop is a delivery route", _deliverable_base("develop"), True)
    check("a release branch is a delivery route",
          _deliverable_base("release/2026.10"), True)
    check("main is not", _deliverable_base("main"), False)
    check("master is not", _deliverable_base("MASTER"), False)
    check("empty is not", _deliverable_base(""), False)
    check("a feature branch is not the integration route",
          _deliverable_base("agent/dev/QUANT-17"), False)

    # paging. The server caps a request at PAGE_SIZE, so the walk has to ask
    # again on a full page and stop on a short one — and a failure on any page
    # has to raise rather than hand back what was collected so far.
    def pages(*tables):
        calls = []

        def fetch(offset):
            calls.append(offset)
            i = offset // 2
            if i >= len(tables):
                raise AssertionError(f"ran past the end at offset {offset}")
            return tables[i]

        return fetch, calls

    # one short page: done, and only one request
    f, calls = pages([{"id": "a"}])
    check("a short first page ends the walk",
          [r["id"] for r in collect_pages(f, page_size=2)], ["a"])
    check("a short first page asks only once", calls, [0])

    # a full page means there may be more
    f, calls = pages([{"id": "a"}, {"id": "b"}], [{"id": "c"}])
    check("a full page asks for the next one",
          [r["id"] for r in collect_pages(f, page_size=2)], ["a", "b", "c"])
    check("the second request is offset past the first", calls, [0, 2])

    # a concurrent edit can shift the window and re-deliver a row
    f, _ = pages([{"id": "a"}, {"id": "b"}], [{"id": "b"}])
    check("a shifted window does not duplicate an issue",
          [r["id"] for r in collect_pages(f, page_size=2)], ["a", "b"])

    # empty is a real answer; a failed page is not
    f, _ = pages([])
    check("an empty first page is an empty result",
          collect_pages(f, page_size=2), [])

    # the server says has_more, and that is authoritative: a last page that
    # happens to be full must not cost another round trip.
    def with_flag(pages_out):
        calls = []

        def fetch(offset):
            calls.append(offset)
            batch, more = pages_out[offset // 2]
            return batch, more

        return fetch, calls

    f, calls = with_flag([([{"id": "a"}, {"id": "b"}], False)])
    check("has_more=false ends a full page",
          [r["id"] for r in collect_pages(f, page_size=2)], ["a", "b"])
    check("has_more=false costs one request", calls, [0])

    f, calls = with_flag([([{"id": "a"}], True), ([{"id": "b"}], False)])
    check("has_more=true continues past a short page",
          [r["id"] for r in collect_pages(f, page_size=2)], ["a", "b"])
    check("and the next offset is the page size", calls, [0, 2])

    def explode(offset):
        if offset == 0:
            return [{"id": "a"}, {"id": "b"}]
        raise ReconcileError("issue list --status in_review offset 2 failed rc=1")

    try:
        collect_pages(explode, page_size=2)
        check("a failed later page raises", "no exception", "ReconcileError")
    except ReconcileError as exc:
        # `check(..., "ReconcileError", "ReconcileError")` compared a literal
        # to itself and could not fail. The `except` clause already proves the
        # type; what is worth asserting is the message.
        check("and says which offset died", "offset 2" in str(exc), True)
    except Exception as exc:  # noqa: BLE001
        check("a failed later page raises", type(exc).__name__, "ReconcileError")

    print(f"\n{'ok' if failed == 0 else 'FAIL'}: {failed} failing fixture(s)")
    return 1 if failed else 0


# ═══════════════════════════════════════════════════════════════════════════
# CLI
# ═══════════════════════════════════════════════════════════════════════════


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="bin/orch-reconcile", description=__doc__.splitlines()[0])
    p.add_argument(
        "command",
        nargs="?",
        choices=[
            "reconcile-mr-merged", "maybe-dispatch-finalize",
            "stuck-scan", "finalize-stale-scan", "compute-next-iteration",
            "roadmap-scan",
        ],
    )
    p.add_argument("--issue", help="issue id or key (required for compute-next-iteration)")
    p.add_argument("--known-stages", type=int, dest="known_stages",
                   help="how many stages docs/ROADMAP.md defines (roadmap-scan; "
                        "otherwise read from the tracker's roadmap_stages)")
    p.add_argument("--dry-run", action="store_true", help="print what would happen, touch nothing")
    p.add_argument("--json", action="store_true", help="machine-readable report")
    p.add_argument("--self-test", action="store_true", help="run the pure-function fixtures")
    a = p.parse_args(argv)

    if a.self_test:
        return self_test()

    if not a.command:
        print("orch-reconcile: a command is required (or --self-test)", file=sys.stderr)
        return 2

    try:
        if a.command == "reconcile-mr-merged":
            rep = action_reconcile_mr_merged(a.dry_run)
        elif a.command == "maybe-dispatch-finalize":
            rep = action_maybe_dispatch_finalize(a.dry_run)
        elif a.command == "compute-next-iteration":
            if not a.issue:
                raise ReconcileError("compute-next-iteration needs --issue")
            rep = action_compute_next(a.issue)
        elif a.command == "roadmap-scan":
            rep = action_roadmap_scan(a.dry_run, a.issue, a.known_stages)
        elif a.command == "stuck-scan":
            rep = action_stuck_scan(a.dry_run)
        elif a.command == "finalize-stale-scan":
            rep = action_finalize_stale_scan(a.dry_run)
        else:  # pragma: no cover - argparse already constrained this
            raise ReconcileError(f"unknown command {a.command}")
    except ReconcileError as exc:
        # Query failures are exit 1 and say what broke. Treating them as
        # "nothing to do" is exactly the silent failure this file exists to
        # prevent.
        print(f"orch-reconcile: {exc}", file=sys.stderr)
        return 1

    if a.json:
        print(json.dumps(rep, ensure_ascii=False, indent=2, default=str))
    else:
        print(f"{rep.get('action')}: " + ", ".join(
            f"{k}={v}" for k, v in rep.items()
            if k != "action" and not isinstance(v, (list, dict))
        ))
        for e in rep.get("errors") or []:
            print(f"  ! {e}")
        for s in rep.get("skipped") or []:
            print(f"  - {s}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

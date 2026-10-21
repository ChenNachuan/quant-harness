#!/usr/bin/env python3
"""Mention generation and gate checking for the quant platform harness.

A Multica mention is an action, not decoration: the markdown must carry the
exact UUID or it silently does nothing. Models routinely write a bare @Name
instead, which renders as text and never wakes anyone. So the model never
assembles mention markdown by hand — it asks this program.

    mention agent <name>      → [@Dev](mention://agent/<uuid>)
    mention squad <name>      → [@Dev Team](mention://squad/<uuid>)
    mention roster            → every agent and squad, paste-ready
    mention refresh           → re-read multica agent/squad list
    mention check <file>      → exit 1 if the body carries a bare @Name
    mention uuid <name>       → just the UUID (agent wins over squad)

Roster is cached in the context directory for ROSTER_TTL seconds so a
delegation loop does not hit the CLI once per mention.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROSTER_TTL = 300  # seconds
MAX_OUTPUT = 200

# One UUID shape, shared. A mention markdown whose id is not a UUID is not
# mention markdown at all -- it renders as text and wakes nobody -- so it must
# not be stripped before bare-@ detection, and it must not count as a target.
# Two independent notions of "looks like a mention" is exactly how the two
# disagreed: `targets` sent `0d4f0f3e` to Multica as an agent id while `check`
# waved through anything inside `mention://`.
UUID = r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}"

VALID_MENTION = re.compile(
    r"\[@[^\]]*\]\(mention://(?:[a-z]+/(?:%s)|[a-z]+/all)\)" % UUID
)
# A mention that actually enqueues work: agent and squad. issue/project are
# inert links and member/all are notifications, so they do not count as a
# delegation target.
WORKING_MENTION = re.compile(
    r"\[@([^\]]*)\]\(mention://(agent|squad)/(%s|all)\)" % UUID
)
# @ preceded by something that is not a word char, a slash, or another @.
# ASCII word chars only: `\w` is Unicode, so a CJK character before @ made the
# lookbehind fail and the mention invisible. Comments in this repo are Chinese.
BARE_AT = re.compile(r"(?<![A-Za-z0-9_@/])@")
# An agent/squad name we have not got in the roster: a capitalized token, or a
# run of CJK. Lowercase prose (@param, @example) is deliberately not matched.
NAME_TOKEN = re.compile(r"[A-Za-z0-9_-]+|[一-鿿]+")
CJK = re.compile(r"[一-鿿]")


class MentionError(Exception):
    pass


# ── locations ────────────────────────────────────────────────────────────────


def context_dir() -> Path:
    env = os.environ.get("QUANT_CONTEXT_DIR")
    if env:
        return Path(env).expanduser()
    envfile = Path(__file__).resolve().parent.parent / "quant-context.env"
    if envfile.is_file():
        for line in envfile.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            if k.strip() == "QUANT_CONTEXT_DIR":
                return Path(v.strip().strip("'\"")).expanduser()
    return Path.home() / "multica-issue-context"


def roster_path() -> Path:
    return context_dir() / "roster.json"


def find_multica() -> str:
    env = os.environ.get("MULTICA_BIN")
    if env and Path(env).is_file():
        return env

    envfile = Path(__file__).resolve().parent.parent / "quant-context.env"
    if envfile.is_file():
        for line in envfile.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, _, v = line.partition("=")
            if k.strip() == "MULTICA_BIN":
                cand = v.strip().strip("'\"")
                if cand and Path(cand).is_file():
                    return cand

    from shutil import which

    hit = which("multica")
    if hit:
        return hit
    raise MentionError(
        "multica CLI not found; set MULTICA_BIN or add it to PATH"
    )


# ── roster ───────────────────────────────────────────────────────────────────


def run_multica(args: list[str]) -> list | dict:
    cmd = [find_multica(), *args]
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise MentionError(f"multica {' '.join(args)} failed: {exc}") from exc
    if proc.returncode != 0:
        raise MentionError(
            f"multica {' '.join(args)} exited {proc.returncode}: "
            f"{(proc.stderr or proc.stdout).strip()[:MAX_OUTPUT]}"
        )
    try:
        return json.loads(proc.stdout)
    except json.JSONDecodeError as exc:
        raise MentionError(
            f"multica {' '.join(args)} did not return JSON: {exc}"
        ) from exc


def load_roster(force: bool = False, cached_only: bool = False) -> dict:
    """Read the roster cache, refreshing it when stale.

    cached_only is what the PreToolUse gate uses: a gate must never stall on a
    CLI call, so it takes whatever is on disk (even stale) and, failing that,
    an empty roster that still catches @all and any name we can see.
    """
    path = roster_path()
    if path.is_file():
        try:
            cached = json.loads(path.read_text(encoding="utf-8"))
        except json.JSONDecodeError:
            cached = None
        if isinstance(cached, dict) and "agents" in cached:
            if cached_only:
                cached.setdefault("squads", [])
                return cached
            if not force:
                age = time.time() - float(cached.get("fetched_at", 0))
                if 0 <= age < ROSTER_TTL:
                    return cached

    if cached_only:
        return {"fetched_at": 0.0, "agents": [], "squads": []}
    try:
        return refresh_roster()
    except MentionError:
        # A gate must not go dark because the CLI is missing or the network is
        # down. Fall back to whatever roster we have — stale is better than
        # none — and let the name-shape heuristic cover the rest. The comment
        # always said this; the body returned an empty roster and threw the
        # cached one away.
        try:
            stale = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            stale = None
        if isinstance(stale, dict) and "agents" in stale:
            stale.setdefault("squads", [])
            return stale
        return {
            "fetched_at": 0.0,
            "agents": [],
            "squads": [],
        }


def refresh_roster() -> dict:
    agents_raw = run_multica(["agent", "list", "--output", "json"])
    squads_raw = run_multica(["squad", "list", "--output", "json"])
    if not isinstance(agents_raw, list) or not isinstance(squads_raw, list):
        raise MentionError("unexpected multica list output shape")

    agents = [
        {
            "name": a.get("name") or "",
            "id": a.get("id") or "",
            "archived": bool(a.get("archived_at")),
            "description": (a.get("description") or "")[:120],
        }
        for a in agents_raw
        if a.get("id") and a.get("name")
    ]

    squads = []
    for s in squads_raw:
        if not (s.get("id") and s.get("name")):
            continue
        members = []
        for m in s.get("member_preview") or []:
            members.append(
                {
                    "id": m.get("member_id") or "",
                    "type": m.get("member_type") or "",
                    "role": m.get("role") or "",
                }
            )
        squads.append(
            {
                "name": s.get("name") or "",
                "id": s.get("id") or "",
                "leader_id": s.get("leader_id") or "",
                "members": members,
                "member_count": s.get("member_count") or len(members),
                "description": (s.get("description") or "")[:120],
            }
        )

    roster = {
        "fetched_at": time.time(),
        "agents": sorted(agents, key=lambda a: a["name"].lower()),
        "squads": sorted(squads, key=lambda s: s["name"].lower()),
    }

    path = roster_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(roster, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    os.replace(tmp, path)
    return roster


def all_names(roster: dict) -> list[str]:
    names = [a["name"] for a in roster.get("agents", []) if not a.get("archived")]
    names += [s["name"] for s in roster.get("squads", [])]
    return names


def find_entry(roster: dict, kind: str | None, name: str) -> tuple[str, dict]:
    """Resolve a name to ("agent"|"squad", entry).

    Exact match first, then case-insensitive. `kind` narrows the search;
    when it is None, agents win over squads (a delegation is more likely).
    """
    want = name.strip()
    if not want:
        raise MentionError("empty name")

    pools: list[tuple[str, list[dict]]] = []
    if kind in (None, "agent"):
        pools.append(("agent", [a for a in roster.get("agents", []) if not a.get("archived")]))
    if kind in (None, "squad"):
        pools.append(("squad", list(roster.get("squads", []))))

    # Collect every candidate before deciding, exact or not. Returning the
    # first exact match meant two live records sharing a name resolved to
    # whichever the server listed first: `mention agent Dev` handed out one
    # UUID, `post-comment --delegate Dev` accepted a body naming the other,
    # and nothing said the name was not unique. `scripts/sync-agents.py`
    # refuses a duplicated live name for the same reason.
    exact: list[tuple[str, dict]] = []
    loose: list[tuple[str, dict]] = []
    for k, pool in pools:
        for e in pool:
            if e["name"] == want:
                exact.append((k, e))
            elif e["name"].lower() == want.lower():
                loose.append((k, e))

    matches = exact or loose
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        listing = ", ".join(f"{k}:{e['name']}={e.get('id', '?')}" for k, e in matches)
        raise MentionError(f"name {want!r} is ambiguous ({listing})")

    known = ", ".join(all_names(roster)) or "(none)"
    raise MentionError(f"no agent or squad named {want!r}; known: {known}")


def markdown(kind: str, entry: dict) -> str:
    scheme = "agent" if kind == "agent" else "squad"
    return f"[@{entry['name']}](mention://{scheme}/{entry['id']})"


# ── check ────────────────────────────────────────────────────────────────────


def _boundary(rest_after: str) -> bool:
    """True when a candidate name actually ends here.

    A trailing `.` is a sentence stop only when it is not followed by a word
    char, so `@Dev.` is a bare mention while `@Example.com` is a domain. A `/`
    is never a boundary: `@scope/name` is a package specifier, not a person.
    """
    if not rest_after:
        return True
    c = rest_after[0]
    # ASCII only. `isalnum()` is True for CJK, which made `@Dev中文` read as one
    # long name that no roster holds -- reported by nobody. A CJK character
    # ends an ASCII name; a CJK name is matched as its own run by NAME_TOKEN.
    if (c.isascii() and c.isalnum()) or c in "_-":
        return False
    if c == "/":
        return False
    if c == ".":
        nxt = rest_after[1:2]
        return not (nxt.isalnum() or nxt == "_")
    return True


def find_bare_mentions(text: str, names: list[str]) -> list[str]:
    """Return every @Name in the body that is not inside valid mention markdown.

    Two tiers. First the roster's own names, longest first, so `@Dev Team` is
    not reported as `@Dev`. Then anything name-shaped, because the gate must
    still work when the roster cache is empty or the model mistyped a name —
    a gate that goes quiet without a network is not a gate.
    """
    stripped = VALID_MENTION.sub(" ", text)
    ordered = sorted({n for n in names if n}, key=len, reverse=True)
    hits: list[str] = []
    claimed: list[tuple[int, int]] = []

    for m in BARE_AT.finditer(stripped):
        if any(s < m.end() and m.start() < e for s, e in claimed):
            continue
        rest = stripped[m.end() :]

        matched = None
        mlen = 0

        for name in ordered:
            nl = name.lower()
            if rest.lower().startswith(nl) and _boundary(rest[len(name) :]):
                matched, mlen = name, len(name)
                break

        if matched is None and rest.lower().startswith("all") and _boundary(rest[3:]):
            matched, mlen = "@all", 3

        if matched is None:
            tm = NAME_TOKEN.match(rest)
            if tm and _boundary(rest[tm.end() :]):
                tok = tm.group(0)
                if tok[:1].isupper() or CJK.match(tok[:1]):
                    matched, mlen = tok, len(tok)

        if matched:
            hits.append(matched)
            claimed.append((m.start(), m.end() + mlen))

    return hits


def cmd_check(args: list[str]) -> int:
    cached = False
    rest: list[str] = []
    for a in args:
        if a == "--cached":
            cached = True
        else:
            rest.append(a)

    if not rest:
        raise MentionError("check needs a file path or '-' for stdin")
    src = rest[0]
    if src == "-":
        text = sys.stdin.read()
    else:
        p = Path(src)
        if not p.is_file():
            raise MentionError(f"no such file: {src}")
        text = p.read_text(encoding="utf-8")

    roster = load_roster(cached_only=cached)
    names = all_names(roster)
    hits = find_bare_mentions(text, names)
    if hits:
        uniq = ", ".join(sorted(set(hits)))
        print(
            f"bare mention(s): {uniq}\n"
            f"Each mention must be exact markdown. Generate one with:\n"
            f"  mention agent <name>   or   mention squad <name>\n"
            f"then paste the [@Name](mention://...) line it prints.",
            file=sys.stderr,
        )
        return 1

    print("mentions ok")
    return 0


def cmd_targets(args: list[str]) -> int:
    """Print the agent/squad targets a body would enqueue, one per line.

    post-comment gates on this: Multica's queue is thread-scoped, so one comment
    carrying two agent mentions is two parallel runs on the same issue. A
    delegation is one task, one agent, one comment.
    """
    if not args:
        raise MentionError("targets needs a file path or '-' for stdin")
    src = args[0]
    if src == "-":
        text = sys.stdin.read()
    else:
        p = Path(src)
        if not p.is_file():
            raise MentionError(f"no such file: {src}")
        text = p.read_text(encoding="utf-8")

    seen: list[tuple[str, str, str]] = []
    for m in WORKING_MENTION.finditer(text):
        key = (m.group(2), m.group(3), m.group(1).strip())
        if (key[0], key[1]) not in [(k, i) for k, i, _ in seen]:
            seen.append(key)
    for kind, ident, label in seen:
        print(f"{kind}\t{ident}\t{label}")
    return 0


# ── cli ──────────────────────────────────────────────────────────────────────


def usage() -> str:
    return (
        "usage:\n"
        "  mention agent <name>       print agent mention markdown\n"
        "  mention squad <name>       print squad mention markdown\n"
        "  mention roster             print every agent and squad, paste-ready\n"
        "  mention refresh            re-read the multica roster\n"
        "  mention check <file|->     fail if the body has a bare @Name\n"
        "  mention check --cached F   same, never touching the multica CLI\n"
        "  mention targets <file|->   agent/squad targets a body would enqueue\n"
        "  mention uuid [--cached] <name>  print just the UUID\n"
        "  mention json               print the cached roster as JSON"
    )


def main(argv: list[str]) -> int:
    if not argv:
        print(usage(), file=sys.stderr)
        return 2
    op, rest = argv[0], argv[1:]

    try:
        if op in ("-h", "--help", "help"):
            print(usage())
            return 0

        if op == "refresh":
            roster = refresh_roster()
            print(
                f"roster refreshed: {len(roster['agents'])} agents, "
                f"{len(roster['squads'])} squads → {roster_path()}"
            )
            return 0

        if op == "roster":
            roster = load_roster()
            if not roster["agents"] and not roster["squads"]:
                print("(roster empty)", file=sys.stderr)
                return 1
            print("agents")
            for a in roster["agents"]:
                mark = " (archived)" if a.get("archived") else ""
                print(f"  {a['name']}{mark}\n    {markdown('agent', a)}")
            print("squads")
            for s in roster["squads"]:
                print(f"  {s['name']}  ({s['member_count']} members)")
                print(f"    {markdown('squad', s)}")
            return 0

        if op == "json":
            print(json.dumps(load_roster(), indent=2, ensure_ascii=False))
            return 0

        if op in ("agent", "squad", "uuid"):
            # `--cached` keeps a caller offline: resolve from whatever roster is
            # on disk rather than paying a CLI round trip. post-comment's
            # identity gate runs before every delegation and must not stall on
            # the network -- and an identity check that needs a login is an
            # identity check that does not run.
            cached_only = False
            while rest and rest[0] == "--cached":
                cached_only = True
                rest = rest[1:]
            if not rest:
                raise MentionError(f"{op} needs a name")
            kind = None if op == "uuid" else op
            k, entry = find_entry(load_roster(cached_only=cached_only), kind, " ".join(rest))
            print(entry["id"] if op == "uuid" else markdown(k, entry))
            return 0

        if op == "check":
            return cmd_check(rest)

        if op == "targets":
            return cmd_targets(rest)

        print(usage(), file=sys.stderr)
        return 2

    except MentionError as exc:
        print(f"mention: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

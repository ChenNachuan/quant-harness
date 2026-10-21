#!/usr/bin/env python3
"""Push harness agent and squad templates to the Multica server.

The harness is the reviewed source of truth for what each agent is for.
Multica holds the live record that actually runs. Multica does not read
agents/ or squads/ — those directories are templates — so this
script is what makes a reviewed change take effect.

    scripts/sync-agents.py --dry-run     # show what would change
    scripts/sync-agents.py               # apply
    scripts/sync-agents.py --only dev    # one agent

Names, never UUIDs, live in the templates. Every id is resolved here at rollout
time, so a template can be reviewed and copied without leaking a workspace
identity into git.

**This script never creates a record.** It updates agents and squads that must
already exist and raises `create it first` when one does not. That is the
contract with `harness/daemon/daemon-harness.sh`, which assembles files and
must never provision a skill, an agent or a squad either: a record that setup
conjured into being has no review behind it. `scripts/verify.sh` §16 enforces
both halves.

Lives in scripts/ and is deliberately not copied into the assembled workspaces
root: an agent that could rewrite its own instructions is not a gate.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
AGENTS_DIR = REPO_ROOT / "agents"
SQUADS_DIR = REPO_ROOT / "squads"
PROMPTS_DIR = REPO_ROOT / "prompts"

# Prompt tiering: each agent declares the prefixes it loads, in order, and the
# agent's own instructions.md is appended after them. Tiers are a closed set so
# a typo in AGENT_PREFIX_TIERS cannot silently drop a prefix.
KNOWN_TIERS = ("core", "worker", "dev")

# Nothing is resolved from a UUID in the templates; see resolve_ids().


class SyncError(Exception):
    pass


# ── a deliberately narrow YAML reader ────────────────────────────────────────
# These templates are written in a fixed shape: maps of scalars, plus lists of
# scalars, nested to the depth `multica.skills` needs. Anything outside that is
# a hard error. A template that escapes the shape has escaped review, and
# parsing half of it silently would be worse than refusing it.
#
# There is no PyYAML on the daemon image and we are not adding a dependency to
# read six files we author ourselves.


def _scalar(raw: str):
    """A scalar, or an inline flow list like `[core, worker, dev]`.

    Flow lists are the form `AGENT_PREFIX_TIERS: [core, worker]` — one line,
    no block. Supported because that is how a short tier list wants to be
    written; anything more elaborate belongs in block style.
    """
    v = raw.strip()
    if len(v) >= 2 and v[0] == "[" and v[-1] == "]":
        inner = v[1:-1].strip()
        if not inner:
            return []
        return [_scalar(part) for part in inner.split(",")]
    if len(v) >= 2 and v[0] == v[-1] and v[0] in "\"'":
        return v[1:-1]
    return v


def _is_list_item(body: str) -> bool:
    return body == "-" or body.startswith("- ")


_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_-]*$")


def _looks_like_map_entry(payload: str) -> bool:
    """`- key: value` starts a map item; `- see: docs` is a sentence.

    Only a bare identifier before the colon counts as a key. Without that
    guard a prose list item containing a colon would be half-parsed into a
    map, which is exactly the silent partial parse this reader exists to
    refuse.
    """
    if ":" not in payload:
        return False
    key, _, val = payload.partition(":")
    key = key.strip()
    val = val.strip()
    if not _KEY_RE.match(key):
        return False
    # A value that looks like a URL or a time is a scalar in prose, not a key.
    # The guard tested `key`, which never starts with "http" -- it was
    # measuring the wrong side of the colon and never refused anything.
    return not val.startswith("http")


def parse_template(text: str, path: str) -> dict:
    rows: list[tuple[int, int, str]] = []
    for lineno, raw in enumerate(text.splitlines(), 1):
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip())
        if raw[:indent].strip():
            raise SyncError(f"{path}:{lineno}: leading whitespace is not pure indentation")
        rows.append((lineno, indent, raw.strip()))

    def parse_run(idx: int, indent: int):
        """Parse every row at exactly `indent` starting at idx.

        Returns (value, next_idx). The first row decides map vs list; a run
        that mixes the two is refused rather than half-parsed.
        """
        if idx >= len(rows):
            return {}, idx

        if _is_list_item(rows[idx][2]):
            out: list = []
            while idx < len(rows) and rows[idx][1] == indent:
                lineno, _, body = rows[idx]
                if not _is_list_item(body):
                    raise SyncError(f"{path}:{lineno}: map entry mixed into a list")
                payload = body[1:].strip()
                idx += 1
                # `- key: value` starts a map item — the shape contract.yaml
                # uses. The rest of that map is the rows indented past the
                # dash, and they may nest (when/then, items:). A payload whose
                # prefix is not an identifier stays a scalar: `- see: docs` is
                # a sentence, not a key.
                if _looks_like_map_entry(payload):
                    key, _, val = payload.partition(":")
                    item: dict = {key.strip(): _scalar(val)}
                    if (idx < len(rows) and rows[idx][1] > indent
                            and not _is_list_item(rows[idx][2])):
                        rest, idx = parse_run(idx, rows[idx][1])
                        if not isinstance(rest, dict):
                            raise SyncError(
                                f"{path}:{lineno}: a list item's continuation "
                                f"must be a map")
                        for k, v in rest.items():
                            if k in item:
                                raise SyncError(
                                    f"{path}:{lineno}: duplicate key {k!r} in a list item")
                            item[k] = v
                    out.append(item)
                else:
                    out.append(_scalar(payload))
            return out, idx

        out_map: dict = {}
        while idx < len(rows) and rows[idx][1] == indent:
            lineno, _, body = rows[idx]
            if _is_list_item(body):
                raise SyncError(f"{path}:{lineno}: list item mixed into a map")
            if ":" not in body:
                raise SyncError(f"{path}:{lineno}: cannot parse {body!r}")
            key, _, val = body.partition(":")
            key, val = key.strip(), val.strip()
            if not key:
                raise SyncError(f"{path}:{lineno}: empty key")
            if key in out_map:
                raise SyncError(f"{path}:{lineno}: duplicate key {key!r}")
            idx += 1
            if val:
                out_map[key] = _scalar(val)
            elif idx < len(rows) and rows[idx][1] > indent:
                child, idx = parse_run(idx, rows[idx][1])
                out_map[key] = child
            else:
                out_map[key] = ""
        return out_map, idx

    if not rows:
        return {}
    value, idx = parse_run(0, rows[0][1])
    if rows[0][1] != 0:
        raise SyncError(f"{path}:{rows[0][0]}: top-level keys must not be indented")
    if idx != len(rows):
        raise SyncError(f"{path}:{rows[idx][0]}: unparsed content (bad indentation)")
    if not isinstance(value, dict):
        raise SyncError(f"{path}: template must be a map at the top level")
    return value


# ── multica CLI ──────────────────────────────────────────────────────────────


def find_multica() -> str:
    import os
    from shutil import which

    env = os.environ.get("MULTICA_BIN")
    if env and Path(env).is_file():
        return env
    hit = which("multica")
    if hit:
        return hit
    raise SyncError("multica CLI not found; set MULTICA_BIN or add it to PATH")


MULTICA: str | None = None


def run_multica(args: list[str], check: bool = True) -> str:
    global MULTICA
    if MULTICA is None:
        MULTICA = find_multica()
    proc = subprocess.run(
        [MULTICA, *args], capture_output=True, text=True, timeout=120, check=False
    )
    if check and proc.returncode != 0:
        raise SyncError(
            f"multica {' '.join(args)} failed ({proc.returncode}): "
            f"{(proc.stderr or proc.stdout).strip()[:400]}"
        )
    return proc.stdout


def run_json(args: list[str]):
    return json.loads(run_multica(args))


# ── template loading ─────────────────────────────────────────────────────────


#: Directory names that only ever mean the assembled harness. A prompt writes
#: them relative (`bin/post-comment`) so the source in git reads naturally;
#: assembly rewrites them to `$HARNESS_ROOT/<dir>/…` because an agent's cwd is
#: a per-run workdir that holds none of them. QUANT-18 proved the cost of not
#: doing this: `bin/mc` was missing, so Dev wrote its own 933B imitation of it
#: and every gate behind it stayed dark.
HARNESS_DIR_PREFIXES = ("bin", "gates", "tools", "rules", "schemas")

#: `(?<![\w./$-])` is what makes the rewrite idempotent: it refuses to match the
#: `bin/` already inside `$HARNESS_ROOT/bin/`, and refuses a path that is a
#: segment of something longer (`foo/bin/`, `./bin/`, `/usr/bin/`).
_HARNESS_PATH_RE = re.compile(
    r"(?<![\w./$-])(" + "|".join(HARNESS_DIR_PREFIXES) + r")/"
)

#: `./bin/ctx` names the same file as `bin/ctx`. The idempotency lookbehind
#: above also refuses it, so it was neither rewritten nor reported -- it sailed
#: through to Multica as a relative path, which resolves against the per-run
#: workdir and finds nothing. Normalise the `./` away first.
_HARNESS_DOT_SLASH_RE = re.compile(
    r"(?<![\w./$-])\./(" + "|".join(HARNESS_DIR_PREFIXES) + r")/"
)

#: The leftover guard is **its own pattern**, not the rewrite's alias. After
#: `re.sub` the rewrite pattern cannot match by construction, so an alias is a
#: guard that can never fire -- which is exactly how `./bin/ctx` reached Multica
#: with no error at all.
#:
#: Structurally different on purpose: it allows the `./` prefix the rewrite's
#: idempotency lookbehind refuses. `./bin/ctx` and `bin/ctx` name the same
#: file; `foo/bin/ctx` and `/usr/bin/env` name other programs and are left
#: alone, because `bin/` there is someone else's directory.
_HARNESS_PATH_LEFTOVER_RE = re.compile(
    r"(?<![\w./$-])((?:\./)?(?:"
    + "|".join(HARNESS_DIR_PREFIXES) + r")/)"
)


def harness_root() -> str:
    """Absolute root of the assembled harness.

    Overridable with `QUANT_HARNESS_ROOT`; otherwise read from
    `quant-context.env`, which `daemon-harness.sh` writes at assembly time and
    which records `QUANT_BIN` as `<root>/bin`. The fallback is this profile's
    workspaces root, so a prompt can still be assembled off-box.
    """
    env = os.environ.get("QUANT_HARNESS_ROOT", "").strip()
    if env:
        return env.rstrip("/")
    candidates = []
    if os.environ.get("QUANT_CONTEXT_ENV"):
        candidates.append(Path(os.environ["QUANT_CONTEXT_ENV"]))
    candidates.append(
        Path.home() / "multica_workspaces_desktop-api.multica.ai" / "quant-context.env"
    )
    for candidate in candidates:
        try:
            if not candidate.is_file():
                continue
            for line in candidate.read_text(encoding="utf-8").splitlines():
                line = line.strip()
                if line.startswith("QUANT_BIN="):
                    raw = line.split("=", 1)[1].strip().strip("'\"")
                    if raw:
                        return str(Path(raw).parent)
        except OSError:
            continue
    return str(Path.home() / "multica_workspaces_desktop-api.multica.ai")


def rewrite_harness_paths(text: str) -> str:
    """`bin/ctx` -> `$HARNESS_ROOT/bin/ctx`. Idempotent."""
    text = _HARNESS_DOT_SLASH_RE.sub(r"\1/", text)
    return _HARNESS_PATH_RE.sub(r"$HARNESS_ROOT/\1/", text)


def postprocess_instructions(text: str, label: str) -> str:
    """Rewrite harness paths, substitute the root, and refuse a leftover.

    The single place this happens. It used to live inside `assemble_prompt`,
    so agent prompts got it and squad prompts did not -- and squads/dev-team.md
    is exactly the file that tells a leader to run `bin/ctx` and
    `bin/post-comment`. Left relative, those resolve against the per-run
    workdir, which has no `bin/`, and a run invents its own: the failure the
    rewrite exists to prevent, in the one path that never got it.
    """
    out = rewrite_harness_paths(text)
    out = out.replace("@HARNESS_ROOT@", harness_root())
    leftover = _HARNESS_PATH_LEFTOVER_RE.search(out)
    if leftover:
        raise SyncError(
            f"{label}: relative harness path survived assembly at "
            f"{leftover.group(0)!r} — it must be rewritten to $HARNESS_ROOT/…"
        )
    if "@HARNESS_ROOT@" in out:
        raise SyncError(
            f"{label}: @HARNESS_ROOT@ was not substituted; "
            f"resolved to {harness_root()!r}"
        )
    return out


def assemble_prompt(agent_dir: Path, tiers: list[str]) -> str:
    """Prefixes in declared order, then the agent's own prompt.

    The concatenation is what Multica receives as `--instructions`. Keeping it
    here rather than in a template engine means the prompt a reader sees in
    git is exactly the prompt the agent gets, modulo the join and the path
    rewrite below.

    The rewrite is not cosmetic. A relative `bin/`, `gates/`, `tools/` or
    `rules/` path resolves against the agent's cwd — a per-run workdir — and
    the harness does not live there. Left relative, the tools are unfindable
    and a run invents its own, which is strictly worse than a hard failure.
    """
    parts: list[str] = []
    for tier in tiers:
        f = PROMPTS_DIR / f"_prefix.{tier}.md"
        if not f.is_file():
            raise SyncError(f"{agent_dir.name}: prefix {f.name} does not exist")
        parts.append(f.read_text(encoding="utf-8").rstrip() + "\n")
    instr = agent_dir / "instructions.md"
    parts.append(instr.read_text(encoding="utf-8").rstrip() + "\n")
    # The same post-processing every prompt gets, including squad prompts.
    return postprocess_instructions("\n".join(parts), agent_dir.name)


def load_agents() -> list[dict]:
    if not AGENTS_DIR.is_dir():
        raise SyncError(f"{AGENTS_DIR} is missing")
    out = []
    for d in sorted(p for p in AGENTS_DIR.iterdir() if p.is_dir()):
        meta_path = d / "agent.yaml"
        instr_path = d / "instructions.md"
        if not meta_path.is_file():
            raise SyncError(f"{d}: agent.yaml is missing")
        if not instr_path.is_file():
            raise SyncError(f"{d}: instructions.md is missing")

        meta = parse_template(meta_path.read_text(encoding="utf-8"), str(meta_path))
        for req in ("name", "description", "instructions"):
            if not meta.get(req):
                raise SyncError(f"{meta_path}: missing '{req}'")
        if meta["instructions"] != instr_path.name:
            raise SyncError(
                f"{meta_path}: instructions={meta['instructions']!r} but the "
                f"file present is {instr_path.name}"
            )

        mc = meta.get("multica")
        if not isinstance(mc, dict):
            raise SyncError(f"{meta_path}: missing 'multica:' block")
        for req in ("server_name", "squad", "role", "AGENT_PREFIX_TIERS"):
            if req not in mc or mc[req] in ("", None):
                raise SyncError(f"{meta_path}: missing 'multica.{req}'")

        tiers = mc["AGENT_PREFIX_TIERS"]
        if not isinstance(tiers, list) or not tiers:
            raise SyncError(
                f"{meta_path}: AGENT_PREFIX_TIERS must be a non-empty list, "
                f"e.g. [core, worker]"
            )
        tiers = [str(t) for t in tiers]
        if len(tiers) != len(set(tiers)):
            raise SyncError(f"{meta_path}: AGENT_PREFIX_TIERS repeats a tier: {tiers}")
        unknown = [t for t in tiers if t not in KNOWN_TIERS]
        if unknown:
            raise SyncError(
                f"{meta_path}: AGENT_PREFIX_TIERS names unknown tier(s) {unknown}; "
                f"known: {list(KNOWN_TIERS)}"
            )

        skills = mc.get("skills") or []
        if not isinstance(skills, list):
            raise SyncError(f"{meta_path}: multica.skills must be a list")

        out.append(
            {
                "dir": d,
                "name": meta["name"],
                "description": meta["description"],
                "instructions": assemble_prompt(d, tiers),
                "tiers": tiers,
                "server_name": mc["server_name"],
                "squad": mc["squad"],
                "role": mc["role"],
                "skills": [str(s) for s in skills],
            }
        )

    if not out:
        raise SyncError(f"{AGENTS_DIR} contains no agent directories")
    return out


def load_squads() -> list[dict]:
    if not SQUADS_DIR.is_dir():
        return []
    out = []
    for p in sorted(SQUADS_DIR.glob("*.yaml")):
        meta = parse_template(p.read_text(encoding="utf-8"), str(p))
        for req in ("name", "server_name", "description", "leader"):
            if not meta.get(req):
                raise SyncError(f"{p}: missing '{req}'")
        members = meta.get("members")
        if not isinstance(members, list) or not members:
            raise SyncError(f"{p}: 'members' must be a non-empty list")

        instructions = ""
        if meta.get("instructions"):
            ip = p.parent / meta["instructions"]
            if not ip.is_file():
                raise SyncError(f"{p}: instructions file {ip} not found")
            # Same helper the agent path uses. A squad prompt is a prompt: it
            # names the same tools and resolves them the same way.
            instructions = postprocess_instructions(
                ip.read_text(encoding="utf-8"), f"squad {meta['name']}"
            )

        out.append(
            {
                "path": p,
                "name": meta["name"],
                "server_name": meta["server_name"],
                "description": meta["description"],
                "leader": meta["leader"],
                "members": [str(m) for m in members],
                "instructions": instructions,
            }
        )
    return out


# ── reconciliation ───────────────────────────────────────────────────────────


def _index(records: list, label: str) -> dict:
    """name -> record, skipping archived ones and refusing a duplicate name.

    A dict comprehension silently keeps the last of a duplicated name and keeps
    archived records, so a workspace holding an archived `Dev` beside the live
    one can resolve to the archived id: the script then updates a record no
    agent runs, prints success, and the live agent keeps its stale prompt.
    `bin/mention` already excludes `archived_at`; this is the same rule.
    """
    out: dict = {}
    seen_archived: set[str] = set()
    for r in records or []:
        name = r.get("name") or ""
        if not name:
            continue
        if r.get("archived_at"):
            seen_archived.add(name)
            continue
        if name in out:
            raise SyncError(f"duplicate live {label} name {name!r} on the server")
        out[name] = r
    for name in sorted(seen_archived):
        if name in out:
            raise SyncError(
                f"{label} {name!r} exists both archived and live — fix the "
                f"server record before syncing"
            )
    return out


def resolve_ids() -> tuple[dict, dict, dict]:
    agents = _index(run_json(["agent", "list", "--output", "json"]), "agent")
    skills = _index(run_json(["skill", "list", "--output", "json"]), "skill")
    squads = _index(run_json(["squad", "list", "--output", "json"]), "squad")
    return agents, skills, squads


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--dry-run", action="store_true", help="report changes, apply none")
    ap.add_argument(
        "--check-only",
        action="store_true",
        help="parse and validate the templates; touch neither the CLI nor the server",
    )
    ap.add_argument("--only", metavar="NAME", help="limit to one agent by harness name")
    ap.add_argument("--verbose", action="store_true", help="echo every CLI call")
    args = ap.parse_args()

    agents_all = load_agents()
    agents = agents_all
    squads = load_squads()

    # Uniqueness is not a --check-only concern. Every lookup in the apply path
    # is keyed on `server_name`, so two templates that share one (the classic
    # copy-paste of an agent dir where only `name:` was edited) both resolve to
    # the same live record and the last silently wins. Checked before anything
    # is written, on every path.
    names = [a["name"] for a in agents]
    if len(names) != len(set(names)):
        raise SyncError("duplicate harness agent names")
    servers = [a["server_name"] for a in agents]
    if len(servers) != len(set(servers)):
        dup = sorted({n for n in servers if servers.count(n) > 1})
        raise SyncError(f"duplicate multica.server_name: {dup}")
    sq_servers = [sq["server_name"] for sq in squads]
    if len(sq_servers) != len(set(sq_servers)):
        dup = sorted({n for n in sq_servers if sq_servers.count(n) > 1})
        raise SyncError(f"duplicate squad server_name: {dup}")

    # #168 `multica.squad` is required and then never read, so a typo passes
    # and the agent is silently left unmanaged. Cross-check it here: the squad
    # must exist, and it must list this agent as a member.
    by_name = {a["name"]: a for a in agents}
    for a in agents:
        want = str(a["squad"])
        sq = next((q for q in squads if q["name"] == want), None)
        if sq is None:
            raise SyncError(
                f"agent {a['name']}: multica.squad names {want!r}, which is "
                f"not a squad template under squads/"
            )
        # Leader is not a member -- squads/dev-team.yaml leads with orchestrator
        # and lists the other six under `members:`. Either seat counts as
        # belonging to the squad; neither is silence.
        if a["name"] not in sq["members"] and a["name"] != sq["leader"]:
            raise SyncError(
                f"agent {a['name']}: claims squad {want!r} but is neither its "
                f"leader ({sq['leader']!r}) nor in its members list "
                f"{sq['members']}"
            )

    if args.check_only:
        for sq in squads:
            if sq["leader"] not in names:
                raise SyncError(f"squad {sq['name']}: leader {sq['leader']!r} has no template")
            for m in sq["members"]:
                if m not in names:
                    raise SyncError(f"squad {sq['name']}: member {m!r} has no template")
            if sq["instructions"] and not sq["instructions"].strip():
                raise SyncError(f"squad {sq['name']}: empty instructions")
        # The assembled prompt must actually start with its first prefix and
        # end with the agent's own body — a silent empty prefix is how a tier
        # disappears without anyone noticing.
        for a in agents:
            first = PROMPTS_DIR / f"_prefix.{a['tiers'][0]}.md"
            prefix_text = first.read_text(encoding="utf-8").strip()
            if not prefix_text:
                raise SyncError(
                    f"{first} is empty — a silent empty prefix is how a tier "
                    f"disappears without anyone noticing"
                )
            head = prefix_text.splitlines()[0]
            if a["instructions"].lstrip().splitlines()[0] != head:
                raise SyncError(
                    f"{a['name']}: assembled prompt does not begin with "
                    f"{first.name} ({head!r})"
                )
            tail = (a["dir"] / "instructions.md").read_text(encoding="utf-8").strip()
            # The assembled prompt has had its harness paths rewritten to
            # `$HARNESS_ROOT/…`; comparing against the raw file would flag every
            # prompt that ends by naming a tool. Compare like for like.
            tail = rewrite_harness_paths(tail)
            if not tail.strip():
                raise SyncError(
                    f"{a['name']}: instructions.md is empty — an empty brief "
                    f"passes an endswith('') check and assembles to a prompt "
                    f"with nothing in it"
                )
            if not a["instructions"].rstrip().endswith(tail[-80:]):
                raise SyncError(
                    f"{a['name']}: assembled prompt does not end with its instructions.md"
                )
        print(
            f"verify: templates ok — {len(agents)} agents, {len(squads)} squads, "
            f"tiers {list(KNOWN_TIERS)} (no server contact)"
        )
        return 0

    if args.only:
        agents = [a for a in agents if a["name"] == args.only]
        if not agents:
            raise SyncError(f"no agent named {args.only!r} under agents/")

    live_agents, live_skills, live_squads = resolve_ids()
    changes = 0

    def apply(desc: str, argv: list[str]) -> None:
        nonlocal changes
        changes += 1
        if args.dry_run:
            print(f"  would  {desc}")
            return
        print(f"  apply  {desc}")
        if args.verbose:
            print(f"         $ multica {' '.join(argv)}")
        run_multica(argv)

    print(f"harness -> multica ({'dry-run' if args.dry_run else 'apply'})")
    print(f"  agents: {len(agents)}   squads: {len(squads)}")

    for a in agents:
        live = live_agents.get(a["server_name"])
        if live is None:
            raise SyncError(
                f"agent {a['server_name']!r} (harness name {a['name']}) is not on "
                f"the server; create it first or fix multica.server_name"
            )
        aid = live["id"]
        print(f"\n{a['name']}  ->  {a['server_name']}  ({aid[:8]}…)  "
              f"tiers={'+'.join(a['tiers'])}  prompt={len(a['instructions'])}B")

        if (live.get("description") or "") != a["description"]:
            apply(
                "set description",
                ["agent", "update", aid, "--description", a["description"]],
            )
        else:
            print("  keep   description")

        if (live.get("instructions") or "") != a["instructions"]:
            apply(
                "set instructions",
                ["agent", "update", aid, "--instructions", a["instructions"]],
            )
        else:
            print("  keep   instructions")

        wanted = []
        for s in a["skills"]:
            if s not in live_skills:
                raise SyncError(f"skill {s!r} is not in this workspace")
            wanted.append(live_skills[s]["id"])
        have = sorted(s.get("id") for s in (live.get("skills") or []))
        if sorted(wanted) != have:
            apply(
                f"set skills [{', '.join(a['skills'])}]",
                ["agent", "skills", "set", aid, "--skill-ids", ",".join(wanted)],
            )
        else:
            print(f"  keep   skills [{', '.join(a['skills'])}]")

    # The unfiltered list, kept from the load above. `load_agents()` was being
    # called a second time here to rebuild what the `--only` filter had thrown
    # away -- a full re-read and re-assemble of every prompt for a list that
    # already existed.
    all_agent_templates = agents_all

    # --only narrows agents; it left every squad to reconcile regardless, so
    # `--only dev` still rewrote descriptions on squads nobody asked about.
    if args.only:
        squads = [s for s in squads if s["name"] == args.only]

    for sq in squads:
        print(f"\nsquad {sq['name']}  ->  {sq['server_name']}")
        live = live_squads.get(sq["server_name"])
        if live is None:
            raise SyncError(
                f"squad {sq['server_name']!r} (harness name {sq['name']}) is not "
                f"on the server; create it first or fix server_name"
            )
        sid = live["id"]

        if (live.get("description") or "") != sq["description"]:
            apply(
                "set description",
                ["squad", "update", sid, "--description", sq["description"]],
            )
        else:
            print("  keep   description")

        # `if sq["instructions"] and …` short-circuited the empty case to
        # `keep`, so a squad whose `instructions:` key was removed left the old
        # prompt live while the run claimed it was unchanged. An absent key and
        # an unchanged prompt are different facts.
        if not sq["instructions"].strip():
            print("  skip   instructions (template carries none)")
        elif (live.get("instructions") or "") != sq["instructions"]:
            apply(
                "set instructions",
                ["squad", "update", sid, "--instructions", sq["instructions"]],
            )
        else:
            print("  keep   instructions")

        leader_live = None
        for t in all_agent_templates:
            if t["name"] == sq["leader"]:
                leader_live = live_agents.get(t["server_name"])
                break
        if leader_live is None:
            raise SyncError(f"squad {sq['name']}: leader {sq['leader']!r} unresolvable")
        if (live.get("leader_id") or "") != leader_live["id"]:
            apply(
                f"set leader {sq['leader']}",
                ["squad", "update", sid, "--leader", leader_live["id"]],
            )
        else:
            print(f"  keep   leader {sq['leader']}")

        members_now = run_json(["squad", "member", "list", sid, "--output", "json"])
        roles_now = {m["member_id"]: m.get("role") or "member" for m in members_now}

        # Drift, both ways. The template is the reviewed roster; a member that
        # was removed from it and is still on the server is drift this run has
        # to report. There is no `member remove` verb documented anywhere in
        # this repo, and this script never invents one -- so it says so instead
        # of printing a success line for a reconciliation that never happened.
        want_ids: set = set()
        for mname in sq["members"]:
            tmpl0 = next((t for t in all_agent_templates if t["name"] == mname), None)
            if tmpl0 is not None:
                live0 = live_agents.get(tmpl0["server_name"])
                if live0 is not None:
                    want_ids.add(live0["id"])
        extras = [mid for mid in roles_now if mid not in want_ids]
        if extras:
            names = [
                (next((t["name"] for t in all_agent_templates
                       if live_agents.get(t["server_name"], {}).get("id") == mid), mid))
                for mid in extras
            ]
            raise SyncError(
                f"squad {sq['name']}: server has member(s) {names} that the "
                f"template does not list — remove them on the server, or add "
                f"them back to the template; this script adds and updates but "
                f"does not delete"
            )

        for mname in sq["members"]:
            tmpl = next((t for t in all_agent_templates if t["name"] == mname), None)
            if tmpl is None:
                raise SyncError(f"squad {sq['name']}: member {mname!r} has no agent template")
            mlive = live_agents.get(tmpl["server_name"])
            if mlive is None:
                raise SyncError(f"squad {sq['name']}: member {mname!r} is not on the server")
            mid = mlive["id"]
            role = tmpl["role"]

            if mid not in roles_now:
                apply(
                    f"add member {mname} as {role}",
                    [
                        "squad", "member", "add", sid,
                        "--member-id", mid, "--type", "agent", "--role", role,
                    ],
                )
            elif roles_now[mid] != role:
                apply(
                    f"set member {mname} role -> {role}",
                    [
                        "squad", "member", "set-role", sid,
                        "--member-id", mid, "--member-type", "agent", "--role", role,
                    ],
                )
            else:
                print(f"  keep   member {mname} ({role})")

    print()
    if args.dry_run:
        print(f"verify: {changes} change(s) pending (dry-run, nothing written)")
    else:
        print(f"verify: {changes} change(s) applied")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except SyncError as exc:
        print(f"sync-agents: {exc}", file=sys.stderr)
        sys.exit(2)

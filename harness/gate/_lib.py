#!/usr/bin/env python3
"""Shared machinery for the hard gates.

Every gate is a module exposing:

    GATE_ID      "G7"
    GATE_NAME    "verdict_from_external_facts"
    GATE_OWNERS  ("dev", "dev-debug", ...)     # agents whose prompt must cite it
    GATE_STOPS   "what this gate refuses"      # one line, used by the rules doc
    check(events, workspace) -> GateResult
    self_test() -> list[Case]                  # fixtures, so verify.sh can run it

and nothing else. `run_cli` supplies the uniform command line:

    python3 gate/gNN_name.py --workspace <ws> [--trace <path>] [--json]
      exit 0 pass · exit 1 fail · exit 2 refused
    python3 gate/gNN_name.py --self-test
      exit 0 all fixtures behaved · exit 1 a fixture disagreed

G11 reads GATE_OWNERS across this package; a gate that does not declare its
owners is an orphan gate, which is itself a failure (PAS-848/850).
"""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import pkgutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable

GATE_DIR = Path(__file__).resolve().parent
HARNESS_DIR = GATE_DIR.parent


# ── result ───────────────────────────────────────────────────────────────────


@dataclass
class GateResult:
    gate: str
    passed: bool
    evidence: str = ""
    hint: str = ""
    detail: dict = field(default_factory=dict)

    def to_json(self) -> dict:
        return {
            "gate": self.gate,
            "passed": self.passed,
            "evidence": self.evidence,
            "hint": self.hint,
            "detail": self.detail,
        }


@dataclass
class Case:
    """A self-test fixture: a trace, an optional workspace, and the verdict.

    `check_fn` overrides `module.check` for gates that do not decide from a
    trace (G11 inspects the harness itself). It receives the built events and
    must return a GateResult.
    """

    label: str
    events: list[dict]
    expect_pass: bool
    workspace: Path | None = None
    note: str = ""
    check_fn: Callable | None = None


# ── trace access ─────────────────────────────────────────────────────────────
# Gates import the writer rather than re-parsing jsonl: one reader, one set of
# skip-a-corrupt-line rules, one notion of seq order.


def load_writer():
    tools = HARNESS_DIR / "tools"
    if str(tools) not in sys.path:
        sys.path.insert(0, str(tools))
    import trace_writer  # noqa: E402

    return trace_writer


def read_events(workspace: str | Path | None = None, trace: str | Path | None = None) -> list[dict]:
    w = load_writer()
    if trace is not None:
        return w.read_trace(Path(trace))
    if workspace is None:
        return []
    return w.read_trace(w.trace_path(workspace))


def events_with(events: list[dict], action: str) -> list[dict]:
    return [e for e in events if e.get("action") == action]


def has(events: list[dict], action: str) -> bool:
    return bool(events_with(events, action))


def seqs(events: list[dict], action: str | None = None) -> list[int]:
    out = []
    for e in events if action is None else events_with(events, action):
        s = e.get("seq")
        if isinstance(s, int):
            out.append(s)
    return out


# ── fixtures ─────────────────────────────────────────────────────────────────


def ev(action: str, seq: int = 0, actor: str = "dev", phase: str = "P2",
       **data) -> dict:
    """Build a well-formed event for self-tests.

    `seq` defaults to 0 and is fixed up by `build`, so a fixture lists events
    in order and does not have to count.
    """
    return {"seq": seq, "phase": phase, "actor": actor, "action": action, "data": data}


def build(events: list[dict]) -> list[dict]:
    out = []
    for i, e in enumerate(events, 1):
        e = dict(e)
        e.setdefault("ts", f"2026-01-01T00:00:{i:02d}Z")
        e["seq"] = i
        out.append(e)
    return out


# ── CLI contract ─────────────────────────────────────────────────────────────


def run_cli(module, argv: list[str] | None = None) -> int:
    gid = getattr(module, "GATE_ID", "?")

    p = argparse.ArgumentParser(prog=f"gate/{gid}")
    p.add_argument("--workspace", help="task working directory")
    p.add_argument("--trace", help="explicit trace path (otherwise <workspace>/task/…)")
    p.add_argument("--json", action="store_true", help="machine-readable result")
    p.add_argument("--self-test", action="store_true", help="run the built-in fixtures")
    a = p.parse_args(argv)

    if a.self_test:
        return _run_self_test(module)

    if not a.workspace and not a.trace:
        print(f"{gid}: need --workspace or --trace", file=sys.stderr)
        return 2

    try:
        events = read_events(a.workspace, a.trace)
    except Exception as exc:  # noqa: BLE001 - a gate must report, not crash
        print(f"{gid}: cannot read trace: {exc}", file=sys.stderr)
        return 2

    try:
        result = module.check(events, a.workspace)
    except Exception as exc:  # noqa: BLE001
        print(f"{gid}: check raised {exc!r}", file=sys.stderr)
        return 2

    if a.json:
        print(json.dumps(result.to_json(), ensure_ascii=False, indent=2))
    else:
        mark = "ok  " if result.passed else "FAIL"
        print(f"{mark} {gid} {module.GATE_NAME}: {result.evidence}")
        if not result.passed and result.hint:
            print(f"     hint: {result.hint}")
    return 0 if result.passed else 1


def _run_self_test(module) -> int:
    cases: list[Case] = getattr(module, "self_test", lambda: [])()
    if not cases:
        print(f"{module.GATE_ID}: no self-test fixtures", file=sys.stderr)
        return 2

    failed = 0
    for case in cases:
        events = build(case.events)
        fn = case.check_fn or module.check
        try:
            result = fn(events, case.workspace)
        except Exception as exc:  # noqa: BLE001
            print(f"FAIL {module.GATE_ID} [{case.label}] raised {exc!r}")
            failed += 1
            continue
        if not isinstance(result, GateResult):
            print(f"FAIL {module.GATE_ID} [{case.label}] returned {type(result).__name__}")
            failed += 1
            continue
        ok = result.passed == case.expect_pass
        if ok:
            print(f"ok   {module.GATE_ID} [{case.label}] -> {result.passed}")
        else:
            failed += 1
            print(f"FAIL {module.GATE_ID} [{case.label}] "
                  f"expected {case.expect_pass} got {result.passed}"
                  f"  evidence={result.evidence!r}")
    return 1 if failed else 0


# ── package walking (G11 uses this) ──────────────────────────────────────────


def iter_gate_modules():
    """Yield every gate module in this package, in name order."""
    for info in sorted(pkgutil.iter_modules([str(GATE_DIR)]), key=lambda i: i.name):
        name = info.name
        if not name.startswith("g") or name == "gates":
            continue
        if not (name[1:2].isdigit() or name.startswith("g0")):
            continue
        yield importlib.import_module(f"gate.{name}")


def iter_all_modules():
    for info in sorted(pkgutil.iter_modules([str(GATE_DIR)]), key=lambda i: i.name):
        if info.name.startswith("_"):
            continue
        yield importlib.import_module(f"gate.{info.name}")


# ── assembled prompts (G11/G12 inspect what the agent actually reads) ────────


def _sync_agents():
    """The rollout script, loaded from its path (it has a hyphen in the name).

    Both the tier reader and the assembler come from here on purpose: G11/G12
    must inspect the exact prompt sync-agents will push, not a reconstruction
    of it. Two assemblers is how a prefix silently ends up in one and not the
    other.
    """
    script = HARNESS_DIR.parent / "scripts" / "sync-agents.py"
    spec = importlib.util.spec_from_file_location("quant_sync_agents", script)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot load {script}")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def prompt_tiers(agent_dir: Path) -> list[str]:
    """AGENT_PREFIX_TIERS from an agent.yaml, via sync-agents' own reader."""
    mod = _sync_agents()
    meta = mod.parse_template(
        (agent_dir / "agent.yaml").read_text(encoding="utf-8"),
        str(agent_dir / "agent.yaml"),
    )
    mc = meta.get("multica") or {}
    tiers = mc.get("AGENT_PREFIX_TIERS") or []
    return [str(t) for t in tiers]


def assemble_prompt(agent_dir: Path) -> str:
    """Prefixes in declared order, then the agent's own prompt.

    Delegates to sync-agents' own assembler so the prompt G11/G12 grade is
    byte-for-byte the one that reaches Multica.
    """
    mod = _sync_agents()
    meta = mod.parse_template(
        (agent_dir / "agent.yaml").read_text(encoding="utf-8"),
        str(agent_dir / "agent.yaml"),
    )
    tiers = [str(t) for t in (meta.get("multica") or {}).get("AGENT_PREFIX_TIERS") or []]
    return mod.assemble_prompt(agent_dir, tiers)


def iter_agent_dirs() -> list[Path]:
    root = HARNESS_DIR / "agents"
    if not root.is_dir():
        return []
    return sorted(p for p in root.iterdir() if p.is_dir() and (p / "agent.yaml").is_file())

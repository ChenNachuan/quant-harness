#!/usr/bin/env python3
"""G21 — the prompts stay small enough to actually be read.

Every agent loads a prompt, and every prompt is a cache prefix: it is paid for
on every request, by every agent that carries it. A prompt that grows is a tax
that compounds, and nothing in a review makes a paragraph of prompt look
expensive the way a paragraph of code does.

It also matters for the smaller seats. The orchestrator is the role that reads
a computed next-action and sends one mention — that is exactly the work a 9B
model can do, and it is also the role whose prompt is most often rewritten.
A prompt budget is what keeps "swap in a small model later" from becoming
"rewrite the prompt first, later".

Three ceilings, and they fail together rather than being advisory:

    prompts/_prefix.*.md       one prefix, shared by everyone who loads it
    agents/*/instructions.md   one role's own brief
    assembled prompt           what Multica actually receives

Refuses: a prefix over budget · an instructions file over budget · an
assembled prompt over budget.
"""

from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import (  # noqa: E402
    Case,
    GateResult,
    assemble_prompt,
    iter_agent_dirs,
    run_cli,
)

GATE_ID = "G21"
GATE_NAME = "prompt_budget"
GATE_OWNERS = ("orchestrator",)
GATE_STOPS = "a prompt nobody can read and everyone pays for"
BOUNCE_TARGET = "human"

# Set where the tree actually is, with headroom that lets a rule be added and
# stops one being piled up. A budget that fails the day it lands is a budget
# that gets deleted; one with no ceiling at all is not a budget.
MAX_PREFIX_BYTES = 5120
MAX_INSTRUCTIONS_BYTES = 4096
MAX_ASSEMBLED_BYTES = 10240

PREFIX_DIR = Path(__file__).resolve().parent.parent / "prompts"
AGENTS_DIR = Path(__file__).resolve().parent.parent / "agents"


def find_over_budget(prefix_dir=None, agents_dir=None) -> list[str]:
    """Every file over its ceiling, named with its size. Pure and testable."""
    pdir = Path(prefix_dir) if prefix_dir else PREFIX_DIR
    adir = Path(agents_dir) if agents_dir else AGENTS_DIR
    out: list[str] = []

    if pdir.is_dir():
        for p in sorted(pdir.glob("_prefix.*.md")):
            n = p.stat().st_size
            if n > MAX_PREFIX_BYTES:
                out.append(f"{p.name} is {n}B, over the {MAX_PREFIX_BYTES}B prefix ceiling")

    if adir.is_dir():
        for d in sorted(x for x in adir.iterdir() if x.is_dir()):
            f = d / "instructions.md"
            if not f.is_file():
                continue
            n = f.stat().st_size
            if n > MAX_INSTRUCTIONS_BYTES:
                out.append(
                    f"{d.name}/instructions.md is {n}B, over the "
                    f"{MAX_INSTRUCTIONS_BYTES}B brief ceiling"
                )

    return out


def check(events: list[dict], workspace=None, issue_key=None, roles=None,
          prefix_dir=None, agents_dir=None) -> GateResult:
    del events, workspace, issue_key  # this gate inspects the harness, not a run
    # `roles`, `prefix_dir` and `agents_dir` are test seams; live runs
    # introspect the assembled tree. A fixture that reaches the real `check`
    # is what proves the gate; one that calls a helper copy proves only the
    # copy, and the gate can rot underneath a green run.
    dirs = list(roles) if roles is not None else list(iter_agent_dirs())
    if not dirs:
        # Not a pass. A budget measured against nothing used to report
        # "all prompts within budget (largest assembled 0B of 10240B)" — a gate
        # measuring 0B and calling it success is the vacuous green G24 refuses.
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="no agent templates in view — a prompt budget measured "
                     "against nothing is not a pass",
            hint="this gate reads agents/<role>/{agent.yaml,instructions.md}. "
                 "Run it from an assembled workspaces root that ships them; "
                 "0B assembled is a gate that cannot see its subject, not "
                 "every prompt within budget.",
            detail={"roles": 0, "bounce_to": "human"},
        )
    problems = find_over_budget(prefix_dir=prefix_dir, agents_dir=agents_dir)

    # Assembled size only makes sense for templates that assemble.
    try:
        for d in dirs:
            n = len(assemble_prompt(d).encode("utf-8"))
            if n > MAX_ASSEMBLED_BYTES:
                problems.append(
                    f"{d.name} assembles to {n}B, over the "
                    f"{MAX_ASSEMBLED_BYTES}B ceiling"
                )
    except Exception as exc:  # noqa: BLE001 - a broken template is a finding
        problems.append(f"cannot assemble a prompt: {exc}")

    if problems:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="; ".join(problems),
            hint="cut prose, not requirements. The gate index and the closed "
                 "enums are load-bearing; narrative around them is not.",
            detail={"problems": problems, "bounce_to": "human"},
        )

    sizes = {}
    try:
        for d in dirs:
            sizes[d.name] = len(assemble_prompt(d).encode("utf-8"))
    except Exception:  # noqa: BLE001
        pass
    largest = max(sizes.values()) if sizes else 0
    return GateResult(
        gate=GATE_ID, passed=True,
        evidence=f"all prompts within budget (largest assembled {largest}B "
                 f"of {MAX_ASSEMBLED_BYTES}B)",
        detail={"assembled": sizes},
    )


def self_test() -> list[Case]:
    # Through `check`, against a real tree on disk. `_find_in_memory` is a
    # second copy of the ceiling rule written for fixtures; a self-test that
    # calls it proves the copy and lets the gate's own path rot underneath.
    import tempfile

    def build(prefix_bytes: int, brief_bytes: int):
        root = Path(tempfile.mkdtemp())
        pdir = root / "prompts"
        adir = root / "agents" / "dev"
        pdir.mkdir(parents=True)
        adir.mkdir(parents=True)
        (pdir / "_prefix.core.md").write_bytes(b"x" * prefix_bytes)
        (adir / "instructions.md").write_bytes(b"y" * brief_bytes)
        (adir / "agent.yaml").write_text("name: dev\n", encoding="utf-8")
        return root, pdir, root / "agents", [adir]

    def make(label: str, prefix_bytes: int, brief_bytes: int,
             expect_pass: bool) -> Case:
        def probe(_events, _ws, _pb=prefix_bytes, _bb=brief_bytes):
            root, pdir, adir, roles = build(_pb, _bb)
            try:
                return check([], roles=roles, prefix_dir=pdir, agents_dir=adir)
            finally:
                import shutil
                shutil.rmtree(root, ignore_errors=True)

        return Case(label, [], expect_pass, check_fn=probe)

    def nothing_in_view(_events, _ws):
        return check([], roles=[])

    return [
        make("within-budget", 100, 100, True),
        make("prefix-over", MAX_PREFIX_BYTES + 1, 100, False),
        make("brief-over", 100, MAX_INSTRUCTIONS_BYTES + 1, False),
        make("both-over", MAX_PREFIX_BYTES + 1, MAX_INSTRUCTIONS_BYTES + 1, False),
        # A budget measured against nothing is not a pass. With no role
        # templates in view this used to report success while measuring 0B of
        # prompt — the exact vacuous green G24 refuses in its own way.
        Case("nothing-in-view-is-not-a-pass", [], False, check_fn=nothing_in_view),
    ]


def _find_in_memory(prefixes: dict[str, int], briefs: dict[str, int]) -> list[str]:
    """The same ceiling check against synthetic sizes, for fixtures."""
    out = []
    for name, n in prefixes.items():
        if n > MAX_PREFIX_BYTES:
            out.append(f"{name} is {n}B, over the {MAX_PREFIX_BYTES}B prefix ceiling")
    for name, n in briefs.items():
        if n > MAX_INSTRUCTIONS_BYTES:
            out.append(f"{name}/instructions.md is {n}B, over the "
                       f"{MAX_INSTRUCTIONS_BYTES}B brief ceiling")
    return out


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))

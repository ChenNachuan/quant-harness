#!/usr/bin/env python3
"""G11 — the gate that guards the gates.

PAS-848/850: `develop.py`, `ac_satisfaction.py` and `realtime_verify.py` all
implemented complete phase gates, and the dev prompt never called any of them.
The agent walked past every one. A gate that is defined and never wired is not
a gate.

Each module declares `GATE_OWNERS` — the agents whose prompt must cite it.
"Referenced somewhere in the repo" is not good enough: every declared owner has
to reference it. An owner that genuinely should not is entered in
`_ALLOWED_ORPHAN_OWNERS` with an issue id, an expiry and a reason; an expired
entry is a failure, which forces the backlog to be cleared rather than parked.

It also checks `BOUNCE_TARGET`. `GATE_STOPS` names what the gate refuses;
`BOUNCE_TARGET` names who picks the work back up. A gate with one and not the
other parks the run — it fails, and then nothing happens, because nobody was
told to act. That is the difference between a gate and a wall.

Refuses: a gate with no GATE_OWNERS · an owner that never references its gate ·
an orphan-allowance whose expiry has passed · a missing or off-enum
BOUNCE_TARGET.
"""

from __future__ import annotations

import datetime as _dt
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from gates._lib import (  # noqa: E402
    BOUNCE_TARGETS,
    Case,
    GateResult,
    live_allowance,
    assemble_prompt_owner_layers,
    gate_mentioned,
    iter_agent_dirs,
    iter_gate_modules,
    run_cli,
)

GATE_ID = "G11"
GATE_NAME = "no_orphan_gates"
GATE_OWNERS = ("orchestrator",)
GATE_STOPS = "a gate that is defined but never wired into the prompt that should call it"
BOUNCE_TARGET = "human"

# Deliberate, time-boxed exceptions. Without an expiry a whitelist becomes a
# junk drawer and the gate stops meaning anything.
_ALLOWED_ORPHAN_OWNERS: list[dict] = []

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _cited(text: str, gate_id: str, module_name: str) -> bool:
    """A prompt cites a gate by id, by dotted module, or by path.

    One predicate with G12's, over `_lib.gate_mentioned`. The id match is a
    whole token: `gate_id in text` let `G1` be cited by `G10`-`G19` and `G2`
    by `G20`-`G29`.
    """
    return gate_mentioned(text, gate_id, module_name)


def find_orphans(gate_specs: list[dict], prompts: dict[str, str],
                 whitelist: list[dict], today: str) -> list[dict]:
    """Pure: which (gate, owner) pairs are unwired?"""
    out: list[dict] = []
    # The date question is `_lib.live_allowance`, shared with g22's planned
    # hand-offs -- the same rule, one place. A malformed expiry used to fall
    # through `not _DATE_RE.match(...)` and be admitted forever; a missing one
    # sorted lexicographically as "still valid". Neither is admitted now, and
    # both are reported rather than dropped in silence.
    today_d = _dt.date.fromisoformat(today) if _DATE_RE.match(today) else _dt.date.today()
    live, _expiry_problems = live_allowance(whitelist, today_d)
    allowed = {(w.get("gate"), w.get("owner")): w for w in live}
    for spec in gate_specs:
        gid = spec["gate_id"]
        mod = spec["module"]
        for owner in spec["owners"]:
            # The allowance covers both shapes of "not wired yet": an agent
            # whose prompt does not mention the gate, and an agent that does
            # not exist yet. Both are the same debt — someone has to wire it —
            # and both have to expire rather than sit in a whitelist forever.
            if (gid, owner) in allowed:
                continue
            text = prompts.get(owner)
            if text is None:
                out.append({"gate": gid, "owner": owner, "why": "owner has no prompt"})
                continue
            if _cited(text, gid, mod):
                continue
            out.append({"gate": gid, "owner": owner, "why": "never cited by this owner"})
    return out


def _environment_fault(expected: list[str], prompts: dict[str, str]) -> bool:
    """True when nothing at all could be assembled.

    One owner missing is a wiring gap. Every owner missing is the assembly
    that never ran -- a different finding, and one that deserves its own row
    instead of one per (gate, owner) pair.
    """
    return bool(expected) and not any(prompts.get(o) for o in expected)


def find_bounce_problems(mods) -> list[str]:
    """Every gate must name who absorbs its failure. Pure, so it is testable."""
    out: list[str] = []
    for mod in mods:
        gid = getattr(mod, "GATE_ID", "?")
        name = getattr(mod, "__name__", "?")
        bounce = getattr(mod, "BOUNCE_TARGET", None)
        if not bounce:
            out.append(f"{gid} ({name}) declares no BOUNCE_TARGET — a failure would park the run")
        elif bounce not in BOUNCE_TARGETS:
            out.append(f"{gid} ({name}) BOUNCE_TARGET {bounce!r} is not one of {list(BOUNCE_TARGETS)}")
    return out


def check(events: list[dict], workspace=None, issue_key=None) -> GateResult:
    del events, issue_key  # this gate inspects the harness, not a run
    today = _dt.date.today().isoformat()
    problems: list[str] = []

    specs: list[dict] = []
    mods = list(iter_gate_modules())
    for mod in mods:
        gid = getattr(mod, "GATE_ID", "?")
        owners = tuple(getattr(mod, "GATE_OWNERS", ()) or ())
        if not owners:
            problems.append(f"{gid} ({mod.__name__}) declares no GATE_OWNERS")
            continue
        specs.append({"gate_id": gid, "module": mod.__name__, "owners": owners})

    problems.extend(find_bounce_problems(mods))

    prompts: dict[str, str] = {}
    for d in iter_agent_dirs():
        try:
            prompts[d.name] = assemble_prompt_owner_layers(d)
        except Exception as exc:  # noqa: BLE001 - a broken template is a finding
            problems.append(f"cannot assemble prompt for {d.name}: {exc}")

    orphans = find_orphans(specs, prompts, _ALLOWED_ORPHAN_OWNERS, today)

    # A missing owner or two is a wiring gap and stays a per-pair finding. Not
    # one owner prompt assembling at all is a different thing: `agents/` is
    # gone or the assembly never ran, and reporting it as 100+ orphaned gates
    # buries that in noise the reader has to count. One environment fault, one
    # row.
    expected_owners = sorted({o for s in specs for o in s["owners"]})
    if _environment_fault(expected_owners, prompts):
        ev_msg = (
            f"no owner prompt could be assembled ({problems[0]})"
            if problems else
            "no owner prompt could be assembled - agents/ is missing "
            "or the assembly has not run"
        )
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence=ev_msg,
            hint="run scripts/sync-agents.py and check the assembly; this is "
                 "an environment fault, not orphaned gates",
            detail={"owners_expected": expected_owners, "owners_resolved": [],
                    "gates": len(specs), "problems": problems},
        )

    for o in orphans:
        problems.append(f"{o['gate']} is not wired into owner {o['owner']!r}: {o['why']}")

    _live, expiry_problems = live_allowance(
        _ALLOWED_ORPHAN_OWNERS,
        _dt.date.fromisoformat(today) if _DATE_RE.match(today) else _dt.date.today(),
    )
    problems.extend(expiry_problems)

    if problems:
        return GateResult(
            gate=GATE_ID, passed=False,
            evidence="; ".join(problems),
            hint="add GATE_OWNERS, make the owner prompt call the gate, or add a "
                 "time-boxed entry to _ALLOWED_ORPHAN_OWNERS",
            detail={"problems": problems, "gates": len(specs), "prompts": sorted(prompts)},
        )
    return GateResult(gate=GATE_ID, passed=True,
                      evidence=f"{len(specs)} gate(s), {len(prompts)} prompt(s), no orphans")


def self_test() -> list[Case]:
    """Exercise the pure wiring matrix — this gate never reads a trace."""
    specs = [
        {"gate_id": "G7", "module": "gates.g07_verdict_external", "owners": ("dev", "test")},
        {"gate_id": "G9", "module": "gates.g09_plan_vs_diff", "owners": ("dev",)},
    ]
    wired = {
        "dev": "run `python3 gates/g07_verdict_external.py --workspace .` "
               "and gates/g09_plan_vs_diff before you stop",
        "test": "look at gates/g07_verdict_external",
    }
    half = {"dev": wired["dev"], "test": "no mention here"}
    none_ = {"dev": "nothing", "test": "nothing"}

    def make(label: str, prompts: dict[str, str], whitelist: list[dict],
             expect_pass: bool) -> Case:
        def probe(_events, _ws, _p=prompts, _w=whitelist):
            orphans = find_orphans(specs, _p, _w, "2026-01-01")
            if orphans:
                return GateResult(
                    gate=GATE_ID, passed=False,
                    evidence="; ".join(f"{o['gate']}/{o['owner']}: {o['why']}"
                                       for o in orphans),
                )
            return GateResult(gate=GATE_ID, passed=True, evidence="no orphans")

        return Case(label, [], expect_pass, check_fn=probe)

    return [
        make("fully-wired", wired, [], True),
        make("half-wired", half, [], False),
        make("unwired", none_, [], False),
        make("allowance-live",
             {"dev": "nothing", "test": wired["test"]},
             [{"gate": "G9", "owner": "dev", "issue_id": "Q-1",
               "expires_at": "2099-01-01", "reason": "pending"}], False),
        make("allowance-live-covers-both",
             {"dev": "nothing", "test": "nothing"},
             [{"gate": "G7", "owner": "dev", "issue_id": "Q-1",
               "expires_at": "2099-01-01", "reason": "x"},
              {"gate": "G7", "owner": "test", "issue_id": "Q-1",
               "expires_at": "2099-01-01", "reason": "x"},
              {"gate": "G9", "owner": "dev", "issue_id": "Q-1",
               "expires_at": "2099-01-01", "reason": "x"}], True),
        make("allowance-expired-does-not-help",
             {"dev": "nothing", "test": wired["test"]},
             [{"gate": "G9", "owner": "dev", "issue_id": "Q-1",
               "expires_at": "2020-01-01", "reason": "stale"}], False),
        # A time-box only boxes time if a malformed box is not a missing lid.
        # `not _DATE_RE.match(...)` used to let an absent or unparseable
        # expires_at through the `or` and admit the allowance forever.
        make("allowance-malformed-expiry-is-not-admitted",
             {"dev": "nothing", "test": wired["test"]},
             [{"gate": "G9", "owner": "dev", "issue_id": "Q-1",
               "expires_at": "9999-99-99", "reason": "typo"}], False),
        make("allowance-missing-expiry-is-not-admitted",
             {"dev": "nothing", "test": wired["test"]},
             [{"gate": "G9", "owner": "dev", "issue_id": "Q-1",
               "reason": "no box at all"}], False),
    ] + [
        # Bounce routing: a gate that stops a run and names nobody parks it.
        _bounce_case("bounce-named", "dev", True),
        _bounce_case("bounce-missing", None, False),
        _bounce_case("bounce-off-enum", "the-void", False),
        # An allowance covers an agent that does not exist yet, not only one
        # whose prompt forgot to mention the gate. Same debt, same expiry.
        _missing_prompt_case("missing-owner-allowed",
                             [{"gate": "G7", "owner": "ghost", "issue_id": "Q-1",
                               "expires_at": "2099-01-01", "reason": "x"}], True),
        _missing_prompt_case("missing-owner-no-allowance", [], False),
        # Zero owners assembling is the assembly that never ran, not one row
        # per (gate, owner) pair. The threshold is "none at all": one owner
        # still assembling is a real wiring gap and stays a real finding.
        Case("env-fault-when-nothing-assembles", [], True,
             check_fn=lambda _e, _ws: GateResult(
                 gate=GATE_ID,
                 passed=_environment_fault(["dev", "test"], {"dev": "", "test": None}),
                 evidence="zero owner prompts assembled")),
        Case("one-owner-left-is-not-an-env-fault", [], True,
             check_fn=lambda _e, _ws: GateResult(
                 gate=GATE_ID,
                 passed=not _environment_fault(["dev", "test"], {"dev": "x", "test": ""}),
                 evidence="one owner still assembles")),
    ]


def _missing_prompt_case(label: str, whitelist: list[dict], expect_pass: bool) -> Case:
    """A declared owner with no assembled prompt at all."""

    def probe(_events, _ws, _w=whitelist):
        orphans = find_orphans(
            [{"gate_id": "G7", "module": "gates.g07_verdict_external",
              "owners": ("ghost",)}],
            {}, _w, "2026-01-01")
        return GateResult(gate=GATE_ID, passed=not orphans,
                          evidence="; ".join(o["why"] for o in orphans) or "covered")

    return Case(label, [], expect_pass, check_fn=probe)


def _bounce_case(label: str, target, expect_pass: bool) -> Case:
    """A stand-in gate module with the given BOUNCE_TARGET (absent if None)."""

    class _Mod:
        GATE_ID = "G9"
        __name__ = "gate.g09_plan_vs_diff"

    mod = _Mod()
    if target is not None:
        mod.BOUNCE_TARGET = target

    def probe(_events, _ws, _m=mod):
        problems = find_bounce_problems([_m])
        return GateResult(
            gate=GATE_ID, passed=not problems,
            evidence="; ".join(problems) or "bounce target named",
        )

    return Case(label, [], expect_pass, check_fn=probe)


if __name__ == "__main__":
    sys.exit(run_cli(sys.modules[__name__]))

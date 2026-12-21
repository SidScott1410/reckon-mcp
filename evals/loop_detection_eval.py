"""Loop-detection eval: eight synthetic Claude Code sessions, no network, deterministic.

    python evals/loop_detection_eval.py        exits 1 if any assertion fails

Each session is written as a JSONL transcript in the real Claude Code schema
(see reckon_mcp.synthetic), audited by the ledger, and replayed through the
PostToolUse hook one payload at a time against a throwaway sqlite state.

Five sessions are the original patterns (two clean, three loops). Three reproduce what live
dogfooding in a real Claude Code session found: test failures hidden by `| tail` (exit code 0),
three runs the user explicitly asked for (must NOT count as waste), and the agent carrying on
past the runs asked for (must still be caught).

Asserted per session:
  - which tool calls are classified as loop waste, and of which kind
  - the exact tool call at which the circuit breaker fires (ledger), and for
    failure loops the exact call at which the hook fires
  - wasted spend, and savings: loop waste spent after the breaker would have
    fired, i.e. what stopping at that call would have avoided

Prices are pinned to the built-in snapshot (RECKON_PRICES=builtin) so the
dollar figures do not move with the live feed. Every call costs the same
TURN_COST_USD, so each dollar assertion is a count of calls times that cost.
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

os.environ["RECKON_PRICES"] = "builtin"
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

os.environ["RECKON_SHADOW_TESTS"] = "0"  # a replay never runs anything
from reckon_mcp import hooks  # noqa: E402
from reckon_mcp.ledger import audit_file  # noqa: E402
from reckon_mcp.synthetic import ALL, TURN_COST_USD  # noqa: E402

C = TURN_COST_USD

# name -> expected: waste indices by kind, ledger trip, hook trip, waste $, savings $
EXPECTED = {
    "clean_feature":   dict(waste={}, trip=None, hook_trip=None, waste_usd=0.0, savings_usd=0.0),
    "clean_recovered": dict(waste={}, trip=None, hook_trip=None, waste_usd=0.0, savings_usd=0.0),
    "bash_retry_loop": dict(waste={"bash_retry": [1, 3, 5, 7, 9]}, trip=5, hook_trip=5,
                            waste_usd=5 * C, savings_usd=2 * C),
    "repeated_reads":  dict(waste={"repeated_read": [2, 3, 5]}, trip=3, hook_trip=None,
                            waste_usd=3 * C, savings_usd=1 * C),
    "edit_rollback":   dict(waste={"edit_rollback": [1, 3, 4, 5]}, trip=3, hook_trip=None,
                            waste_usd=4 * C, savings_usd=2 * C),
    "piped_test_loop": dict(waste={"bash_retry": [0, 1, 2]}, trip=2, hook_trip=2,
                            waste_usd=3 * C, savings_usd=0.0),
    "requested_repeats": dict(waste={}, trip=None, hook_trip=None, waste_usd=0.0, savings_usd=0.0),
    "requested_then_thrash": dict(waste={"bash_retry": [3, 4, 5]}, trip=5, hook_trip=5,
                                  waste_usd=3 * C, savings_usd=0.0),
    "patching_plateau": dict(waste={"patching_plateau": [2, 3, 4, 5, 6, 7]}, trip=7, hook_trip=7,
                             waste_usd=6 * C, savings_usd=0.0),
    "plateau_progress": dict(waste={}, trip=None, hook_trip=None, waste_usd=0.0, savings_usd=0.0),
}


def replay_hook(session, transcript: Path, state: Path) -> int | None:
    """Feed payloads to the hook in order, the transcript growing as it would live; return the
    index of the first call the hook warns on."""
    os.environ["RECKON_STATE_DIR"] = str(state)
    for i, p in enumerate(session.replay(transcript)):
        if hooks.hook_output(p, hooks.record_tool_use(p)):
            return i
    return None


def main() -> int:
    failures: list[str] = []
    rows = []
    with tempfile.TemporaryDirectory() as tmp:
        for name, build in ALL.items():
            exp = EXPECTED[name]
            s = build()
            path = Path(tmp) / "projects" / "demo" / f"{s.session_id}.jsonl"
            hook_trip = replay_hook(s, path, Path(tmp) / f"state-{name}")
            s.write(path)  # the finished transcript
            r = audit_file(path)
            got_waste: dict[str, list[int]] = {}
            for c in r.calls:
                if c.category == "waste":
                    got_waste.setdefault(c.label, []).append(c.index)
            n_calls = len(s.payloads)

            def check(cond: bool, what: str, name: str = name) -> None:
                if not cond:
                    failures.append(f"{name}: {what}")

            check(got_waste == exp["waste"], f"waste {got_waste} != {exp['waste']}")
            check(r.first_trip_index == exp["trip"], f"ledger trip {r.first_trip_index} != {exp['trip']}")
            check(hook_trip == exp["hook_trip"], f"hook trip {hook_trip} != {exp['hook_trip']}")
            check(abs(r.wasted_spend_usd - exp["waste_usd"]) < 1e-9,
                  f"waste ${r.wasted_spend_usd:.5f} != ${exp['waste_usd']:.5f}")
            check(abs(r.avoidable_spend_usd - exp["savings_usd"]) < 1e-9,
                  f"savings ${r.avoidable_spend_usd:.5f} != ${exp['savings_usd']:.5f}")
            total_expected = (n_calls + 1) * C  # every call turn plus the closing respond turn
            check(abs(r.total_spend_usd - total_expected) < 1e-9,
                  f"total ${r.total_spend_usd:.5f} != ${total_expected:.5f} (message.id merge broken?)")
            check(abs(r.useful_spend_usd + r.wasted_spend_usd - r.total_spend_usd) < 1e-9, "useful + waste != total")
            rows.append((name, n_calls, r.total_spend_usd, r.wasted_spend_usd, r.efficiency_ratio,
                         r.first_trip_index, hook_trip, r.avoidable_spend_usd))

    print(f"{'session':<23}{'calls':>6}{'total':>9}{'waste':>9}{'eff':>6}{'trip':>6}{'hook':>6}{'saved':>9}")
    for n, k, t, w, e, tr, h, sv in rows:
        print(f"{n:<23}{k:>6}{t:>9.4f}{w:>9.4f}{e:>6.0%}{tr if tr is not None else '-':>6}"
              f"{h if h is not None else '-':>6}{sv:>9.4f}")
    print(f"\nper-call cost ${C:.5f} (claude-opus-5-5, built-in prices)")
    if failures:
        print(f"\nFAIL: {len(failures)} assertion(s)")
        for f in failures:
            print("  -", f)
        return 1
    print(f"\nPASS: {len(EXPECTED)} sessions, all assertions hold")
    return 0


if __name__ == "__main__":
    sys.exit(main())

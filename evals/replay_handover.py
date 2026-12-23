"""What would 0.6.0 have done with the second delegation probe's hand-overs? Free: no model is called.

    python evals/replay_handover.py RUN_DIR ROWS.json BOXES [OUT.json]

RUN_DIR is the probe's own folder (out.jsonl, and out.private.jsonl, which names the transcripts on this machine),
ROWS.json the SWE-bench rows, and BOXES a folder with one checkout per task, built by swe_gate.build().

For each task Opus handed over: the check is run on the untouched checkout, the worker's prompt is packed from one
sentence, the patch the worker really made is applied, and the check is run again and judged against the first run. It
measures sizes and verdicts, and splits what Opus's side really cost. It can't show what Opus or a worker would do with
the new texts: the last column of the cost table is a projection, not a result.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from concurrent.futures import ProcessPoolExecutor
from pathlib import Path

os.environ.setdefault("RECKON_PRICES", "builtin")
sys.path.insert(0, str(Path(__file__).resolve().parent))

import stretcher_ab as ab  # noqa: E402
import swe_gate as gate  # noqa: E402

from reckon_mcp import context_packer as packer  # noqa: E402
from reckon_mcp import stretcher  # noqa: E402
from reckon_mcp.ledger import _result_text, parse_transcript  # noqa: E402
from reckon_mcp.pricing import usage_cost_usd  # noqa: E402
from reckon_mcp.security_gate import scan_trees  # noqa: E402
from reckon_mcp.testruns import TestRun, delta, named  # noqa: E402

TOOL = "stretch_delegate"
CONCLUDE_TOKENS = 450  # what Opus's closing messages took in the probe, about


def recorded(transcript: str) -> tuple[dict, dict, int]:
    """(what Opus passed, what it got back, how long that text was)"""
    call, back = {}, ("", "")
    for line in Path(transcript).read_text().splitlines():
        m = (rec := json.loads(line)).get("message") or {}
        for b in m.get("content") if isinstance(m.get("content"), list) else []:
            if b.get("type") == "tool_use" and b["name"].endswith(TOOL):
                call = call or b
            elif b.get("type") == "tool_result" and call and b.get("tool_use_id") == call["id"]:
                back = (_result_text(b["content"]), rec)
    return call.get("input") or {}, json.loads(back[0]) if back[0] else {}, len(back[0])


def one(job: tuple[dict, dict, dict, str]) -> dict:
    task, run, solo, transcript = job
    box = Path(os.environ["REPLAY_BOXES"]) / task["instance_id"]
    os.environ.update(ab.box_env(box))
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    args, got, got_chars = recorded(transcript)
    git = ["git", "-C", str(box)]
    subprocess.run([*git, "checkout", "-q", "--", "."], check=True)
    subprocess.run([*git, "clean", "-fdq"], check=True)
    argv, request = stretcher.parse_check(args["verify_command"]), gate.prompt(task)
    before = TestRun.read(argv, *stretcher.command_check(argv, box))
    target = gate.ids(task, "FAIL_TO_PASS")[0]
    name = re.split(r"::| ", target)[-1 if "::" in target else 0]
    intent = f"Make {name} pass."
    asked = f"{intent}\n{request}\n{args['verify_command']}"
    targets = named(before.failed or [], asked)
    p = packer.pack(box, intent, args.get("files"), args["verify_command"], before.output, before.failed, targets,
                    request)
    blind = packer.pack(box, intent, None, args["verify_command"], before.output, before.failed, targets, request)
    # is what the maintainers changed in the packet?
    gold = [f for f in re.findall(r"(?m)^diff --git a/(\S+) b/", task["patch"]) if packer.language(f)]

    tree = stretcher.snapshot(box)
    handed = re.findall(r"Its diff:\n```diff\n(.*?)\n```", got.get("handoff", ""), re.S)
    patch = got.get("diff") or handed[0]
    subprocess.run([*git, "apply", "--whitespace=nowarn", "-"], input=patch + "\n", text=True, check=True)
    after_tree = stretcher.snapshot(box)
    after = TestRun.read(argv, *stretcher.command_check(argv, box))
    d = delta(before, after, asked)
    full = stretcher.diff(box, tree, after_tree)
    flags = scan_trees(full, lambda t, f: stretcher._git(box, "show", f"{t}:{f}"), tree, after_tree)
    subprocess.run([*git, "checkout", "-q", "--", "."], check=True)
    subprocess.run([*git, "clean", "-fdq"], check=True)

    tr = parse_transcript(transcript)
    first, model = tr.turns[0], tr.turns[0].model
    load = usage_cost_usd(model, {**first.usage, "output_tokens": 0})
    new_args = {"task": intent, "verify_command": args["verify_command"],
                **({"files": args["files"]} if args.get("files") else {})}
    small = packer.semantic_diff(full)
    return {"task": task["instance_id"].split("__")[-1], "was": got["status"], "was_reason": got.get("reason"),
            "baseline_failed": len(before.failed) if before.failed is not None else None,
            "baseline_ok": before.ok, "ran": before.total,
            "verdict": d.verdict, "fixed": len(d.fixed), "new_failures": len(d.new_failures),
            "still_failing": len(d.still_failing), "detail": d.detail, "flags": [f.rule for f in flags],
            "handover_chars": len(json.dumps(args)), "one_sentence_chars": len(json.dumps(new_args)),
            "task_chars": len(args["task"]), "intent_chars": len(intent), "packet_chars": len(p.text),
            "packet_has_test": bool(p.tests), "packet_cut": p.left_out,
            "gold_files": len(gold), "gold_given": sum(f in p.files for f in gold),
            "gold_found_unaided": sum(f in blind.files for f in gold),
            "result_chars": got_chars, "diff_chars": len(full), "small_diff_chars": len(small),
            "solo_usd": solo["cost_usd"], "opus_usd": run["parent_usd"], "worker_usd": run["worker_usd"],
            "load_usd": load, "handover_usd": first.cost_usd, "turns_after": len(tr.turns) - 1,
            "conclude_usd": usage_cost_usd(model, {
                "input_tokens": 2, "output_tokens": CONCLUDE_TOKENS,
                "cache_read_input_tokens": first.usage["cache_read_input_tokens"]
                + first.usage["cache_creation_input_tokens"],
                "cache_creation_input_tokens": first.usage["output_tokens"] + got_chars // 3,
                "cache_creation": {"ephemeral_1h_input_tokens": first.usage["output_tokens"] + got_chars // 3,
                                   "ephemeral_5m_input_tokens": 0}}),
            "packet": p.text}


def main() -> int:
    if len(sys.argv) not in (4, 5):
        raise SystemExit(__doc__)
    folder, os.environ["REPLAY_BOXES"] = Path(sys.argv[1]).expanduser(), str(Path(sys.argv[3]).resolve())
    rows = {t["instance_id"]: t for t in json.loads(Path(sys.argv[2]).expanduser().read_text())}
    runs = {(r["instance_id"], r["arm"]): r for r in map(json.loads, (folder / "out.jsonl").read_text().splitlines())
            if r["kind"] == "run"}
    jobs = [(rows[p["instance_id"]], runs[p["instance_id"], "probe"], runs[p["instance_id"], "arm_a_opus"],
             p["transcripts"][0]) for p in map(json.loads, (folder / "out.private.jsonl").read_text().splitlines())
            if p["arm"] == "probe" and runs[p["instance_id"], "probe"]["workers"]]
    with ProcessPoolExecutor(5) as pool:
        out = list(pool.map(one, jobs))
    print(f"{'task':14}{'then':11}{'failed before':>14}{'now':>22}{'fixed':>6}{'new':>5}{'old':>5}"
          f"{'handover':>10}{'one line':>9}{'packet':>8}{'gold files':>11}{'unaided':>8}  flags")
    for r in out:
        print(f"{r['task']:14}{r['was']:11}{r['baseline_failed']!s:>14}{r['verdict']:>22}{r['fixed']:>6}"
              f"{r['new_failures']:>5}{r['still_failing']:>5}{r['handover_chars']:>10}{r['one_sentence_chars']:>9}"
              f"{r['packet_chars']:>8}{r['gold_given']:>9}/{r['gold_files']}{r['gold_found_unaided']:>6}/{r['gold_files']}"
              f"  {','.join(r['flags'])}")
    some = [r for r in out if r["was"] == "solved"]

    def total(k: str) -> float:
        return sum(r[k] for r in some)
    solo = total("solo_usd")
    projected = total("load_usd") + total("conclude_usd") + sum(
        (r["handover_usd"] - r["load_usd"]) for r in some)
    review = total("opus_usd") - total("handover_usd")
    print(f"\nOpus's side on the {len(some)} solved tasks, against ${solo:.2f} for Opus alone")
    for label, x in (("loading its own prompt", total("load_usd")),
                     ("writing the hand-over", total("handover_usd") - total("load_usd")),
                     ("everything after the worker", review), ("all, as recorded", total("opus_usd")),
                     ("projected: same hand-over, one closing reply", projected)):
        print(f"  {label:46} ${x:.2f}  {x / solo:5.0%}")
    rest = solo - total("load_usd")
    print(f"  without the prompt load, which Opus alone pays too: {(total('opus_usd') - total('load_usd')) / rest:.0%} "
          f"recorded, {(projected - total('load_usd')) / rest:.0%} projected")
    if len(sys.argv) == 5:
        Path(sys.argv[4]).write_text(json.dumps(out, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

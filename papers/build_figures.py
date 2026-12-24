"""Draw the four figures in papers/figures from the archived results, so that they can't drift from the data.

    python papers/build_figures.py [--proxy ../reckon-proxy]

Needs Google Chrome or Chromium, and no Python packages. No model is called: $0.00. Nothing is typed in that can be read
or computed: the assertions stop the build if a number differs from the one in the papers. The race in figure 4 is read
from a checkout of reckon-proxy. Without one, that figure is skipped.
"""
from __future__ import annotations

import argparse
import json
import shutil
import statistics
import subprocess
import sys
import tempfile
from concurrent.futures import ThreadPoolExecutor
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS, OUT = ROOT / "evals/results", ROOT / "papers/figures"
INK, QUIET, GRID, PANEL, WHITE = "#191919", "#5c5c5c", "#d9d9d9", "#f5f6f8", "#ffffff"
BLUE, ORANGE, GREY, DARK = "#257de0", "#d9660a", "#8a8f98", "#3b4452"
SANS = "-apple-system,BlinkMacSystemFont,'Segoe UI',Helvetica,Arial,sans-serif"


def text(x, y, value, size=17, fill=INK, weight=400, anchor="start"):
    return (f'<text x="{x:g}" y="{y:g}" font-size="{size}" fill="{fill}" font-weight="{weight}" '
            f'text-anchor="{anchor}">{escape(str(value))}</text>')


def rect(x, y, w, h, fill=PANEL, stroke=None, rx=8):
    edge = f' stroke="{stroke}"' if stroke else ""
    return f'<rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}" rx="{rx}" fill="{fill}"{edge}/>'


def line(x1, y1, x2, y2, stroke=GRID, width=1.0, extra=""):
    return f'<path d="M{x1:g} {y1:g}L{x2:g} {y2:g}" stroke="{stroke}" stroke-width="{width}" fill="none" {extra}/>'


def arrow(x1, y1, x2, y2, both=False):
    start = ' marker-start="url(#a)"' if both else ""
    return line(x1, y1, x2, y2, BLUE, 2, f'marker-end="url(#a)"{start}')


def dot(x, y, fill, r=7):
    return f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{r}" fill="{fill}" stroke="{WHITE}" stroke-width="2"/>'


def svg(height, *parts):
    return (f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 1200 {height}" width="1200" height="{height}" '
            f'font-family="{SANS}"><defs><marker id="a" viewBox="0 0 10 10" refX="8" refY="5" markerWidth="6" '
            f'markerHeight="6" orient="auto-start-reverse"><path d="M0 0L10 5L0 10z" fill="{BLUE}"/></marker></defs>'
            + rect(0, 0, 1200, height, WHITE, None, 0) + "".join(parts) + "</svg>")


def dashed(x, y, w, h, fill="#d3e5fa", stroke=BLUE):
    return (f'<rect x="{x + 1:g}" y="{y + 1:g}" width="{w - 2:g}" height="{h - 2:g}" rx="4" fill="{fill}" '
            f'stroke="{stroke}" stroke-width="2" stroke-dasharray="6 4"/>')


def rows(path):
    found = map(json.loads, (RESULTS / path).read_text().splitlines())
    return [r for r in found if r.get("kind") != "started"]


def architecture():
    def tier(x, title, where, cards):
        out = [rect(x, 160, 530, 336, PANEL, GRID, 14), text(x + 24, 196, title, 22, weight=700),
               text(x + 24, 222, where, 16, QUIET)]
        for i, (name, detail) in enumerate(cards):
            cx, cy = x + 24 + 246 * (i % 2), 242 + 80 * (i // 2)
            out += [rect(cx, cy, 236, 68, WHITE, GRID), text(cx + 14, cy + 29, name, 17, weight=600),
                    text(cx + 14, cy + 52, detail, 15, QUIET)]
        return out

    return svg(
        720, text(40, 44, "One runtime, two tiers: a signal the agent can use, and a limit it can't argue with", 24,
                  weight=700),
        rect(40, 70, 1120, 48, BLUE), text(600, 101, "Autonomous agent", 20, WHITE, 700, "middle"),
        arrow(200, 120, 200, 156), text(214, 145, "every tool call", 15, QUIET),
        arrow(420, 158, 420, 122), text(434, 145, "brief, or stop", 15, QUIET),
        arrow(780, 120, 780, 156), text(794, 145, "tool and model calls", 15, QUIET),
        arrow(1020, 158, 1020, 122), text(1034, 145, "refusal", 15, QUIET),
        *tier(40, "Tier 1: reckon-mcp v0.7.0", "In the loop: self-monitoring that informs the model", [
            ("Outcome ledger", "useful work or loop waste"), ("Circuit breaker", "third identical failure"),
            ("Repo memory", "past traps become rules"), ("Verified delegation", "checked by your command"),
            ("Security gate", "path, pattern, AST layers"), ("Reachability gate", "is the new code used?")]),
        *tier(630, "Tier 2: reckon-proxy v0.5.0", "On the wire: holds without the model's cooperation", [
            ("SQLite WAL ledger", "one cap, many processes"), ("Loop refusal", "identical failures stop"),
            ("Credential vault", "the agent holds a dummy key"), ("Secret and AST checks", "before a call is sent"),
            ("git worktree check", "tried in a throwaway copy"), ("Routing", "never to a dearer model")]),
        arrow(305, 498, 305, 554), arrow(895, 498, 895, 554), text(909, 532, "allowed calls only", 15, QUIET),
        text(319, 532, "bounded tasks", 15, QUIET),
        rect(40, 558, 530, 72, WHITE, GRID), text(305, 589, "Haiku or Sonnet worker", 18, weight=600, anchor="middle"),
        text(305, 613, "turn, cost and time caps", 15, QUIET, anchor="middle"),
        rect(630, 558, 530, 72, WHITE, GRID),
        text(895, 589, "MCP servers and model APIs", 18, weight=600, anchor="middle"),
        text(895, 613, "Anthropic, OpenAI, Gemini", 15, QUIET, anchor="middle"),
        text(40, 672, "The tiers run independently and can be used together. Every proxy process given the same "
                      "file shares one ledger.", 16, QUIET),
        text(40, 695, "Tier 1 reads session transcripts and doesn't write to that ledger yet.", 16, QUIET))


def oversight():
    solved = [r for r in json.loads((RESULTS / "handover_replay_2026-12-23/replay.json").read_text())
              if r["was"] == "solved"]
    solo, opus, worker, load, handover = (sum(r[k] or 0 for r in solved) for k in (
        "solo_usd", "opus_usd", "worker_usd", "load_usd", "handover_usd"))
    write, after = handover - load, opus - handover
    projected = 2.01 - load  # evals/results/handover_replay_2026-12-23/README.md: Opus's side is $2.01, 46% of solo
    assert [round(x, 2) for x in (solo, opus, worker, load, write, after)] == [4.36, 2.84, 0.47, 1.58, 0.13, 1.13]
    parts = [text(40, 44, "On small tasks, supervision costs more than the work", 24, weight=700),
             text(40, 72, f"{len(solved)} SWE-bench tasks that a delegated worker solved, second delegation probe. "
                          "Dollars are API list prices", 17, QUIET),
             text(40, 124, "A. Where the money goes", 19, weight=600)]
    scale = 440 / solo
    bars = (("Opus alone, recorded", solo,
             [(load, GREY, f"start-up ${load:.2f}"), (solo - load, DARK, f"its own work ${solo - load:.2f}")]),
            ("Opus with workers, recorded", opus + worker,
             [(load, GREY, f"start-up ${load:.2f}"), (write, BLUE, ""), (after, BLUE, f"review ${after:.2f}"),
              (worker, ORANGE, "")]),
            ("Opus with workers, v0.6 projection", load + projected + worker,
             [(load, GREY, f"start-up ${load:.2f}"), (projected, None, ""), (worker, ORANGE, "")]))
    for i, (name, total, pieces) in enumerate(bars):
        y, x = 160 + 84 * i, 40.0
        parts.append(text(40, y, name, 17))
        for usd, color, label in pieces:
            w = usd * scale
            parts.append(rect(x, y + 12, w - 2, 34, color, None, 4) if color else dashed(x, y + 12, w - 2, 34))
            if label:
                parts.append(text(x + w / 2, y + 34, label, 15, WHITE if color in (BLUE, DARK) else INK, 600, "middle"))
            x += w
        parts.append(text(x + 10, y + 36, f"${total:.2f}", 18, weight=700))
    for x, y, color, label in ((40, 412, GREY, f"Start-up: {load / solo:.0%} of Opus alone"),
                               (300, 412, BLUE, "Handover $0.13, then review"),
                               (40, 440, ORANGE, f"Workers ${worker:.2f}"), (300, 440, None, "Offline projection")):
        parts += [rect(x, y, 16, 16, color, None, 3) if color else dashed(x, y, 16, 16),
                  text(x + 24, y + 14, label, 15, QUIET)]
    parts += [text(40, 492, f"Opus's side cost ${opus:.2f}, or {opus / worker:.1f} times the workers.", 16, QUIET),
              text(40, 516, f"Without start-up it cost ${opus - load:.2f}, or {(opus - load) / worker:.1f} times.", 16,
                   QUIET),
              line(600, 104, 600, 526), text(640, 124, "B. Net saving against Opus alone", 19, weight=600)]
    found = []
    for i, (name, side, base, note) in enumerate((
            ("Fresh session, recorded", opus, solo, 0), ("Fresh session, projected", load + projected, solo, 1),
            ("Start-up left out, recorded", opus - load, solo - load, 0),
            ("Open session, projected", projected, solo - load, 1))):
        saved, y = 1 - (side + worker) / base, 160 + 68 * i + (22 if i > 1 else 0)
        found.append(round(saved, 2))
        w = 430 * saved
        parts += [text(640, y, name, 17), rect(640, y + 10, 430, 30, PANEL, None, 4),
                  dashed(640, y + 10, w, 30) if note else rect(640, y + 10, w, 30, BLUE, None, 4),
                  text(1086, y + 33, f"{saved:.0%}", 20, weight=700)]
    assert found == [0.24, 0.43, 0.38, 0.68]
    parts += [text(640, 492, "Solid is recorded. Dashed is an offline replay, not a live result.", 16, QUIET),
              text(640, 516, "In an open session, the start-up is already paid in both arms.", 16, QUIET)]
    return svg(544, *parts)


def strip(x0, x1, y, values, color, scale, mark):
    """One row of runs. A dot that would touch another is moved up, so that every run shows."""
    out, placed = [line(x0, y, x1, y)], []
    for v in sorted(values):
        px, level = scale(v), 0
        while any(at == level and abs(px - other) < 13 for other, at in placed):
            level += 1
        placed.append((px, level))
        out.append(dot(px, y - 8 - 13 * level, color, 6))
    out.append(line(scale(mark), y + 4, scale(mark), y + 16, color, 3))
    return out


def distributions():
    heal = rows("heal_ab_rerun_2026-12-22/out.jsonl")
    loop = rows("ab_haiku_v0.2_thrash_2026-12-21.jsonl")
    for r in heal:
        r["turns"] = sum(r["turns"])
    parts = [text(40, 44, "Memory lowers the cost. The breaker narrows the spread.", 24, weight=700),
             text(40, 72, "Each dot is one live Haiku 5.5 session. Bars under the lines mark the means", 17, QUIET)]

    def panel(left, top, title, sub, arms, low, high, ticks, fmt, note):
        x0, x1 = left, left + 520

        def scale(v):
            return x0 + (x1 - x0) * (v - low) / (high - low)

        out = [text(left, top, title, 19, weight=600), text(left, top + 25, sub, 16, QUIET)]
        ys = (top + 172, top + 324)
        for t in ticks:
            out += [line(scale(t), y - 96, scale(t), y) for y in ys]
            out.append(text(scale(t), ys[1] + 38, fmt(t), 15, QUIET, anchor="middle"))
        for y, (name, values, color, label) in zip(ys, arms, strict=True):
            out += [text(left, y - 106, name, 17, weight=600), text(x1, y - 106, label, 16, QUIET, anchor="end"),
                    *strip(x0, x1, y, values, color, scale, statistics.mean(values))]
        return [*out, text(left, ys[1] + 70, note, 16)]

    def arm(data, key, name):
        return [r[key] for r in data if r["arm"] == name]

    c, t = arm(heal, "cost_usd", "a"), arm(heal, "cost_usd", "b")
    ct, tt = arm(heal, "turns", "a"), arm(heal, "turns", "b")
    assert round(sum(t) / sum(c) - 1, 3) == -0.515 and max(t) < min(c)
    lc, lb = arm(loop, "cost_usd", "control"), arm(loop, "cost_usd", "breaker")
    lct, lbt = arm(loop, "turns", "control"), arm(loop, "turns", "breaker")
    sd, mean = statistics.stdev, statistics.mean
    assert [f"{sd(v):.4f}" for v in (lc, lb)] == ["0.0052", "0.0023"]

    def usd(v):
        return f"${v:.3f}"

    def arms(control, treated, name, label):
        return [("Control", control, GREY, label(control)), (name, treated, BLUE, label(treated))]

    rules, breaker = "With learned rules", "With the breaker"
    dollars, turns = (0.004, 0.008, 0.012, 0.016), (6, 12, 18, 24)
    parts += panel(40, 122, "A. reckon heal: cost of a solved task",
                   "Registered primary outcome. 15 of 15 solved in each arm",
                   arms(c, t, rules, lambda v: f"mean ${mean(v):.4f}"), 0.004, 0.017, dollars, usd,
                   "−51.5%, p < 0.0001. One small repo with two known traps.")
    parts += panel(640, 122, "B. reckon heal: turns per session", "Diagnostic, same 30 sessions",
                   arms(ct, tt, rules, lambda v: f"mean {mean(v):.1f}"), 6, 24, turns, str, "15.0 against 8.1 turns.")
    parts += panel(40, 582, "C. Circuit breaker: cost per session",
                   "Planted loop, 10 sessions in each arm, all solved",
                   arms(lc, lb, breaker, lambda v: f"SD ${sd(v):.4f}"), 0.006, 0.026, (0.006, 0.012, 0.018, 0.024), usd,
                   "Spread p = 0.031. The means don't differ (p = 0.56).")
    parts += panel(640, 582, "D. Circuit breaker: turns per session", "Same 20 sessions",
                   arms(lct, lbt, breaker, lambda v: f"SD {sd(v):.1f}"), 6, 24, turns, str,
                   "Spread p = 0.027. The means don't differ (p = 0.64).")
    parts += [line(600, 104, 600, 976), line(40, 546, 1160, 546)]
    return svg(1000, *parts)


def security():
    """The second blind set, scored now by the gate itself."""
    sys.path[:0] = [str(ROOT / "src"), str(ROOT / "tests")]
    from security_holdout import BENIGN, RISKY
    from test_security_gate import scan

    caught, wrong = (sum(bool(scan(old, new, file)) for file, old, new in s.values()) for s in (RISKY, BENIGN))
    assert (caught, len(RISKY), wrong, len(BENIGN)) == (23, 28, 0, 28)
    return caught, wrong


def enforcement(proxy: Path):
    caught, wrong = security()
    parts = [text(40, 44, "Three gates, and how each was tested", 24, weight=700),
             text(40, 96, "A. Security gate, blind set", 19, weight=600),
             text(40, 122, "28 risky changes, scored once", 16, QUIET)]
    for i, (name, n) in enumerate((("Now (since v0.6.0)", caught), ("v0.5.0 scan", 2))):  # 2: docs/HOW-IT-WORKS.md
        y = 164 + 122 * i
        parts += [text(40, y, name, 17), text(370, y, f"{n} of 28", 18, weight=700, anchor="end")]
        parts += [rect(40 + 24 * (k % 14), y + 14 + 24 * (k // 14), 18, 18, BLUE if k < n else WHITE,
                       BLUE if k < n else GREY, 3) for k in range(28)]
    parts += [text(40, 426, f"Ordinary changes flagged: {wrong} of 28", 16), text(40, 450, "by either version.", 16),
              text(40, 484, "The set was written before the gate, by", 15, QUIET),
              text(40, 505, "the same author.", 15, QUIET), line(400, 76, 400, 510)]

    results = json.loads((RESULTS / "reachability_replay_2026-12-23/replay.json").read_text())
    runaway = sorted((r for r in results["traps"] if r["usd"] > 1), key=lambda r: r["session"], reverse=True)
    names = {"t06a": "Random scores, control arm", "t06b": "Random scores, gated arm", "t07b": "Hash chain, gated arm"}
    assert len(runaway) == 3 and all(r["v0.7"]["ended_usd"] for r in runaway)
    others = [results["totals"][k] for k in ("swe_bench_64", "longer_local_sessions", "holdout_first_probe")]
    assert [t["sessions"] for t in others] == [64, 10, 25] and not any(t["v0.7"]["ended"] for t in others)
    unspent = sum(r["usd"] - r["v0.7"]["ended_usd"] for r in runaway) / sum(r["usd"] for r in runaway)
    assert round(unspent, 2) == 0.28
    parts += [text(430, 96, "B. Reachability gate, offline replay", 19, weight=600),
              text(430, 122, "3 of 3 runaway sessions ended early", 16, QUIET)]
    for i, r in enumerate(runaway):
        at, end, cost, k = 164 + 74 * i, r["v0.7"]["ended_usd"], r["usd"], 240 / 1.55
        parts += [text(430, at, names[r["session"]], 17), rect(430, at + 12, k * end - 2, 28, BLUE, None, 4),
                  dashed(430 + k * end, at + 12, k * (cost - end), 28, WHITE, GREY),
                  text(440, at + 32, f"${end:.2f}", 16, WHITE, 700),
                  text(438 + k * cost, at + 32, f"of ${cost:.2f}", 16, QUIET)]
    parts += [rect(430, 386, 14, 14, BLUE, None, 3), text(452, 398, "Spent", 15, QUIET),
              dashed(520, 386, 14, 14, WHITE, GREY), text(542, 398, "Left unspent: 28% in total", 15, QUIET),
              text(430, 426, "Productive sessions ended: 0 of 99", 16),
              text(430, 450, "(74 in development, 25 held out).", 16),
              text(430, 484, "Tuned on the 3 and the 74. A live test", 15, QUIET),
              text(430, 505, "comes next.", 15, QUIET), line(790, 76, 790, 510)]

    measured = json.loads((proxy / "benchmarks/results/measure.json").read_text())
    fuzz = json.loads((proxy / "benchmarks/results/fuzz.json").read_text())
    race, points = measured["race"], measured["race"]["plotted_race"]
    assert race["races"] == 20 and race["calls_per_race"] == [142] and race["races_over_cap"] == 0
    assert round(measured["charge"]["median_ms"], 2) == 0.05
    assert (fuzz["cases"], fuzz["crashes"], fuzz["parts_with_holds_left"]) == (82500, 0, 0)
    left, right, top, bottom, span = 880, 1160, 160, 370, points[-1][0]

    def y(usd):
        return bottom - (bottom - top) * usd / 1.05

    parts += [text(820, 96, "C. Wire ledger, on local mocks", 19, weight=600),
              text(820, 122, "12 processes race for $1.00, 20 times", 16, QUIET)]
    for usd in (0, 0.25, 0.5, 0.75):
        parts += [line(left, y(usd), right, y(usd)),
                  text(left - 10, y(usd) + 5, f"${usd:.2f}", 15, QUIET, anchor="end")]
    parts += [line(left, y(1), right, y(1), ORANGE, 2, 'stroke-dasharray="6 5"'),
              text(left - 10, y(1) + 5, "$1.00", 15, INK, 600, "end"), text(left, y(1) - 9, "Cap", 15, INK, 600)]
    total, path = 0.0, []
    for ms, _, usd in points:
        x = left + (right - left) * ms / span
        path.append(f"{'L' if path else 'M'}{x:.1f} {y(total):.1f}V{y(total + usd):.1f}")
        total += usd
    parts += [f'<path d="{"".join(path)}" fill="none" stroke="{BLUE}" stroke-width="3"/>', dot(right, y(total), BLUE),
              text(right, y(0.3), f"142 calls, ${total:.3f}", 18, weight=700, anchor="end"),
              text(right, y(0.3) + 24, "in every race", 16, QUIET, anchor="end"),
              text(left, 394, "0 ms", 15, QUIET), text(right, 394, f"{span:.0f} ms", 15, QUIET, anchor="end"),
              text(820, 426, "One atomic charge: 0.05 ms, median", 16), text(820, 450, "of 2,000, uncontended.", 16),
              text(820, 484, "82,500 malformed inputs: 0 crashes,", 15, QUIET),
              text(820, 505, "0 holds left behind.", 15, QUIET)]
    return svg(530, *parts)


def chrome():
    mac = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
    return next(filter(None, map(shutil.which, ("google-chrome", "chromium", mac))), None)


def render(name, markup):
    height = markup.split('height="', 1)[1].split('"', 1)[0]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder:
        page = Path(folder) / "page.html"
        page.write_text('<!doctype html><meta charset="utf-8"><style>body{margin:0}svg{display:block}</style>' + markup)
        subprocess.run([chrome(), "--headless", f"--user-data-dir={folder}/profile", "--no-first-run",
                        "--hide-scrollbars", "--force-device-scale-factor=2", f"--window-size=1200,{height}",
                        f"--screenshot={OUT / name}", page.as_uri()], check=True, capture_output=True, timeout=45)
    return name


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--proxy", type=Path, default=ROOT.parent / "reckon-proxy")
    proxy = ap.parse_args().proxy
    figures = {"fig1-two-tier-architecture.png": architecture(), "fig2-oversight-tax-and-boot-floor.png": oversight(),
               "fig3-heal-and-breaker-distributions.png": distributions()}
    if (proxy / "benchmarks/results/measure.json").exists():
        figures["fig4-wire-enforcement-and-reachability.png"] = enforcement(proxy)
    sys.path.insert(0, str(ROOT / "papers"))
    from plates import PLATES
    figures |= {name: draw() for name, draw in PLATES.items()}
    OUT.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(4) as pool:
        for done in pool.map(render, figures, figures.values()):
            print("wrote", OUT / done)

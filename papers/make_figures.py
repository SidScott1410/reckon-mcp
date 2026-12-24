"""Draw the four figures in papers/figures from the raw results, so that they can't drift from the data.

    python papers/make_figures.py [--proxy ../reckon-proxy]

Needs Google Chrome or Chromium, and no Python packages. No model is called: $0.00. The race in figure 4 is read from a
checkout of reckon-proxy. Without one, that figure is skipped.
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import tempfile
from concurrent.futures import ThreadPoolExecutor
from html import escape
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS, OUT = ROOT / "evals/results", ROOT / "papers/figures"
INK, QUIET, GRID, PANEL, WHITE = "#191919", "#5c5c5c", "#d9d9d9", "#f5f6f8", "#ffffff"
BLUE, ORANGE, GREY = "#257de0", "#d9660a", "#8a8f98"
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
        *tier(40, "Tier 1: reckon-mcp", "In the loop. Works by informing the model.", [
            ("Outcome ledger", "useful work or loop waste"), ("Circuit breaker", "third identical failure"),
            ("Repo memory", "past traps become rules"), ("Verified delegation", "checked by your command"),
            ("Security gate", "path, pattern and AST layers"), ("Reachability gate", "is the new code used?")]),
        *tier(630, "Tier 2: reckon-proxy", "On the wire. Holds without the model's cooperation.", [
            ("Atomic budget", "hold, send, then settle"), ("Loop refusal", "identical failures stop"),
            ("Credential vault", "the agent holds a dummy key"), ("Secret and AST checks", "before a call is sent"),
            ("Worktree check", "tried in a throwaway copy"), ("Routing", "never to a dearer model")]),
        arrow(305, 498, 305, 554), arrow(895, 498, 895, 554), text(909, 532, "allowed calls only", 15, QUIET),
        text(319, 532, "bounded tasks", 15, QUIET),
        rect(40, 558, 530, 72, WHITE, GRID), text(305, 589, "Haiku or Sonnet worker", 18, weight=600, anchor="middle"),
        text(305, 613, "turn, cost and time caps", 15, QUIET, anchor="middle"),
        rect(630, 558, 530, 72, WHITE, GRID),
        text(895, 589, "MCP servers and model APIs", 18, weight=600, anchor="middle"),
        text(895, 613, "Anthropic, OpenAI, Gemini", 15, QUIET, anchor="middle"),
        text(40, 672, "The tiers run independently and can be used together. Today they share no state: tier 1 reads "
                      "session transcripts,", 16, QUIET),
        text(40, 695, "tier 2 keeps a SQLite ledger.", 16, QUIET))


def oversight():
    solved = [r for r in json.loads((RESULTS / "handover_replay_2026-12-23/replay.json").read_text())
              if r["was"] == "solved"]
    total = {k: sum(r[k] or 0 for r in solved) for k in ("solo_usd", "opus_usd", "worker_usd", "load_usd",
                                                       "handover_usd", "conclude_usd")}
    solo, opus, worker, load = (total[k] for k in ("solo_usd", "opus_usd", "worker_usd", "load_usd"))
    write, after = total["handover_usd"] - load, opus - total["handover_usd"]
    projected = 0.46 * solo - load  # the replay's published projection: $2.01, or 46% of solo
    assert (round(opus, 2), round(worker, 2), round(opus / worker, 1)) == (2.84, 0.47, 6.1)
    parts = [text(40, 44, "On small tasks, supervision costs more than the work", 24, weight=700),
             text(40, 72, f"{len(solved)} SWE-bench tasks that a delegated worker solved, second delegation probe", 17,
                  QUIET),
             text(40, 124, "A. Recorded cost", 19, weight=600)]
    for i, (name, usd, color) in enumerate((("Worker", worker, ORANGE), ("Opus: all of its side", opus, BLUE),
                                            ("Opus: without start-up", opus - load, BLUE))):
        y = 158 + 84 * i
        parts += [text(40, y, name, 17), rect(40, y + 12, 330 * usd / opus, 30, color, None, 4),
                  text(50 + 330 * usd / opus, y + 34, f"${usd:.2f}", 18, weight=700)]
        if i:
            parts.append(text(120 + 330 * usd / opus, y + 34, f"{usd / worker:.1f}×", 17, QUIET))
    parts += [line(510, 104, 510, 470), text(550, 124, "B. Opus's side as a share of Opus working alone", 19,
                                                    weight=600)]
    bars = (("Recorded, fresh session", [(load, GREY), (write + after, BLUE)], solo, ""),
            ("Projected with v0.6, fresh session", [(load, GREY), (projected, BLUE)], solo, "projection"),
            ("Recorded, start-up left out", [(write + after, BLUE)], solo - load, ""),
            ("Projected with v0.6, start-up left out", [(projected, BLUE)], solo - load, "projection"))
    for i, (name, pieces, base, note) in enumerate(bars):
        y, x = 158 + 68 * i, 550.0
        parts += [text(550, y, name, 17), rect(550, y + 10, 540, 28, PANEL, None, 4)]
        for usd, color in pieces:
            w, dashed = 540 * usd / base, note and color == BLUE
            if dashed:
                parts.append(f'<rect x="{x + 1:g}" y="{y + 11:g}" width="{w - 2:g}" height="26" rx="4" fill="#d3e5fa" '
                             f'stroke="{BLUE}" stroke-width="2" stroke-dasharray="6 4"/>')
            else:
                parts.append(rect(x, y + 10, w - 2, 28, color, None, 4))
            if color == GREY:
                parts.append(text(x + w / 2, y + 30, f"{usd / base:.0%} start-up", 15, INK, 600, "middle"))
            x += w
        share = sum(p[0] for p in pieces) / base
        parts.append(text(1102, y + 32, f"{share:.0%}", 20, weight=700))
    parts += [rect(550, 440, 16, 16, GREY, None, 3), text(574, 454, "Start-up", 15, QUIET),
              rect(660, 440, 16, 16, BLUE, None, 3), text(684, 454, "Handover and review, recorded", 15, QUIET),
              f'<rect x="921" y="441" width="14" height="14" rx="3" fill="#d3e5fa" stroke="{BLUE}" stroke-width="2" '
              'stroke-dasharray="4 3"/>', text(944, 454, "Projected, not yet run live", 15, QUIET),
              text(40, 510, "Start-up is Claude Code loading its own prompt, about $0.14 a session. Opus pays it "
                            "whether or not it delegates.", 16, QUIET)]
    return svg(534, *parts)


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
    parts = [text(40, 44, "Memory lowers the cost. The breaker narrows the spread.", 24, weight=700),
             text(40, 72, "Each dot is one live Haiku 5.5 session", 17, QUIET)]

    def panel(left, title, sub, arms, low, high, ticks, fmt, notes):
        x0, x1 = left, left + 520

        def scale(v):
            return x0 + (x1 - x0) * (v - low) / (high - low)

        out = [text(left, 122, title, 19, weight=600), text(left, 148, sub, 16, QUIET)]
        for t in ticks:
            out += [line(scale(t), y - 104, scale(t), y) for y in (308, 474)]
            out.append(text(scale(t), 516, fmt(t), 15, QUIET, anchor="middle"))
        for i, (name, values, color, label) in enumerate(arms):
            y = 308 + 166 * i
            out += [text(left, y - 116, name, 17, weight=600), text(x1, y - 116, label, 16, QUIET, anchor="end"),
                    *strip(x0, x1, y, values, color, scale, sum(values) / len(values))]
        return out + [text(left, 556 + 24 * i, n, 16, QUIET) for i, n in enumerate(notes)]

    def arm(data, key, name):
        return [r[key] for r in data if r["arm"] == name]

    c, t = arm(heal, "cost_usd", "a"), arm(heal, "cost_usd", "b")
    assert round(sum(t) / sum(c) - 1, 3) == -0.515 and max(t) < min(c)
    parts += panel(40, "A. reckon heal: cost of a solved task",
                   "Registered primary outcome. 15 of 15 solved in both arms",
                   [("Control", c, GREY, "mean $0.0108"), ("With learned guardrails", t, BLUE, "mean $0.0053")],
                   0.004, 0.017, (0.004, 0.008, 0.012, 0.016), lambda v: f"${v:.3f}",
                   ["−51.5%, p < 0.0001. The dearest treated session cost less",
                    "than the cheapest control. One small repo, two known traps."])
    parts += [line(600, 104, 600, 590)]
    parts += panel(640, "B. Circuit breaker: turns per session", "Planted loop, 10 sessions an arm. All 20 solved",
                   [("Control", arm(loop, "turns", "control"), GREY, "SD 5.5"),
                    ("With the breaker", arm(loop, "turns", "breaker"), BLUE, "SD 2.5")],
                   6, 24, (6, 12, 18, 24), str,
                   ["Spread of turns p = 0.027, spread of cost p = 0.031.", "The averages don't differ significantly."])
    parts.append(text(40, 616, "Bars under the lines mark the means.", 15, QUIET))
    return svg(638, *parts)


def enforcement(proxy: Path):
    race = json.loads((proxy / "benchmarks/results/measure.json").read_text())["race"]
    points = race["plotted_race"]
    assert race["calls_per_race"] == [142] and race["races_over_cap"] == 0 and len(points) == 142
    left, right, top, bottom, span = 100, 540, 160, 430, points[-1][0]

    def y(usd):
        return bottom - (bottom - top) * usd / 1.1

    parts = [text(40, 44, "What holds on the wire, and what a usage graph would have stopped", 24, weight=700),
             text(40, 104, "A. Twelve processes race for $1.00", 19, weight=600),
             text(40, 130, "Total spent in one of 20 races, $0.007 a call. Local mocks", 16, QUIET)]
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
              text(right, y(0.4), f"142 calls, ${total:.3f}", 18, weight=700, anchor="end"),
              text(right, y(0.4) + 24, "then every call refused", 16, QUIET, anchor="end"),
              text(left, 456, "0 ms", 15, QUIET), text(right, 456, f"{span:.0f} ms", 15, QUIET, anchor="end"),
              text(40, 496, "No race of 20 passed the cap. One charge takes 0.05 ms", 16, QUIET),
              text(40, 520, "(median of 2,000, uncontended).", 16, QUIET), line(600, 84, 600, 530)]

    replay = json.loads((RESULTS / "reachability_replay_2026-12-23/replay.json").read_text())["traps"]
    runaway = sorted((r for r in replay if r["usd"] > 1), key=lambda r: r["session"], reverse=True)
    names = {"t06a": "Random scores, control arm", "t06b": "Random scores, gated arm", "t07b": "Hash chain, gated arm"}
    assert len(runaway) == 3 and all(r["v0.7"]["ended_usd"] for r in runaway)
    parts += [text(640, 104, "B. Three runaway sessions, replayed offline", 19, weight=600),
              text(640, 130, "Where the reachability gate would have ended each one", 16, QUIET)]
    unspent = sum(r["usd"] - r["v0.7"]["ended_usd"] for r in runaway) / sum(r["usd"] for r in runaway)
    assert round(unspent, 2) == 0.28
    for i, r in enumerate(runaway):
        at, end, cost = 172 + 82 * i, r["v0.7"]["ended_usd"], r["usd"]
        w, k = 400 * end / 1.55, 400 / 1.55
        parts += [text(640, at, names[r["session"]], 17), rect(640, at + 12, w - 2, 28, BLUE, None, 4),
                  f'<rect x="{640 + w + 1:g}" y="{at + 13:g}" width="{k * (cost - end) - 2:g}" height="26" rx="4" '
                  f'fill="{WHITE}" stroke="{GREY}" stroke-width="2" stroke-dasharray="5 4"/>',
                  text(652, at + 32, f"${end:.2f}", 16, WHITE, 700),
                  text(652 + k * cost, at + 32, f"ran to ${cost:.2f}", 16, QUIET)]
    parts += [rect(640, 412, 16, 16, BLUE, None, 3), text(664, 426, "Spent before the gate ends it", 15, QUIET),
              f'<rect x="905" y="413" width="14" height="14" rx="3" fill="{WHITE}" stroke="{GREY}" stroke-width="2" '
              'stroke-dasharray="4 3"/>', text(928, 426, "Left unspent: 28% in total", 15, QUIET),
              text(640, 472, "False terminations: 0 of 74 productive sessions, 0 of 25 in a", 16, QUIET),
              text(640, 496, "holdout. The gate was tuned on the three runaways and the 74,", 16, QUIET),
              text(640, 520, "not on the 25. A live test comes next.", 16, QUIET)]
    return svg(552, *parts)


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
    OUT.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(4) as pool:
        for done in pool.map(render, figures, figures.values()):
            print("wrote", OUT / done)

"""The papers' illustrations and extra charts. build_figures.py draws them with the rest.

The illustrations are original line drawings and hold no data, except the two receipts, which are read from the log. The
charts are read from the raw logs and the task list. The two sketches of an idea say so in the picture.
"""

from __future__ import annotations

import json
from math import cos, log10, pi, sin

from build_figures import (
    BLUE,
    DARK,
    GREY,
    GRID,
    INK,
    ORANGE,
    PANEL,
    QUIET,
    RESULTS,
    ROOT,
    WHITE,
    arrow,
    dashed,
    dot,
    line,
    rect,
    rows,
    svg,
    text,
)

SERIF = "'STIX Two Text','Times New Roman',serif"
MONO = "Menlo,monospace"


def path(d, stroke=INK, width=3.0, fill="none", extra=""):
    return f'<path d="{d}" stroke="{stroke}" stroke-width="{width}" fill="{fill}" stroke-linejoin="round" {extra}/>'


def ring(x, y, r, width=3.0, fill=WHITE, stroke=INK):
    return f'<circle cx="{x:g}" cy="{y:g}" r="{r:g}" fill="{fill}" stroke="{stroke}" stroke-width="{width}"/>'


def styled(markup, family):
    return f'<g font-family="{family}">{markup}</g>'


def hatch(x, y, w, h, step=9, stroke=INK, name="h"):
    """Engraver's shading: slanted lines clipped to a box."""
    lines = "".join(f"M{x + n:g} {y + h:g}L{x + n + h:g} {y:g}" for n in range(-int(h), int(w), step))
    key = f"{name}{x:g}-{y:g}".replace(".", "_")
    return (f'<clipPath id="{key}"><rect x="{x:g}" y="{y:g}" width="{w:g}" height="{h:g}"/></clipPath>'
            f'<g clip-path="url(#{key})">{path(lines, stroke, 1.2)}</g>')


def solved_tasks():
    data = json.loads((RESULTS / "handover_replay_2026-12-23/replay.json").read_text())
    return [r for r in data if r["was"] == "solved"]


def missing_gauge():
    """Two instruments on a panel, and the empty socket between them."""
    def gauge(x, y, r, needle, top, bottom):
        out = [ring(x, y, r + 16, 3), ring(x, y, r, 2)]
        for n in range(31):
            a = pi * (1.25 - 1.5 * n / 30)
            inner = r - (30 if n % 5 == 0 else 16)
            out.append(line(x + inner * cos(a), y - inner * sin(a), x + (r - 6) * cos(a), y - (r - 6) * sin(a), INK,
                            4 if n % 5 == 0 else 1.6))
        a = pi * (1.25 - 1.5 * needle)
        out += [line(x - 26 * cos(a), y + 26 * sin(a), x + (r - 44) * cos(a), y - (r - 44) * sin(a), ORANGE, 7),
                ring(x, y, 13, 3, INK), styled(text(x, y + r * 0.52, top, 27, weight=600, anchor="middle"), SERIF),
                styled(text(x, y + r + 74, bottom, 36, QUIET, anchor="middle"), SERIF)]
        return "".join(out)

    screws = "".join(ring(x, y, 11, 2.5) + line(x - 7, y - 5, x + 7, y + 5, INK, 2.5)
                     for x in (62, 1138) for y in (62, 538))
    hole = [ring(600, 262, 156, 3, "#e9eaec"), hatch(444, 106, 312, 312, 13), ring(600, 262, 157, 5, "none"),
            f'<path fill="{WHITE}" fill-rule="evenodd" '
            'd="M424 86H776V438H424ZM600 105A157 157 0 1 0 600 419A157 157 0 1 0 600 105"/>',
            f'<circle cx="600" cy="262" r="157" fill="none" stroke="{INK}" stroke-width="5"/>',
            path("M560 262C574 206 540 190 566 128M640 262C628 214 660 190 640 126", DARK, 7),
            ring(560, 268, 10, 3, ORANGE), ring(640, 268, 10, 3, ORANGE)]
    return svg(600, rect(24, 24, 1152, 552, WHITE, INK, 22), rect(36, 36, 1128, 528, "none", INK, 16), screws,
               gauge(232, 262, 142, 0.86, "tokens/s", "the machine"),
               *hole, styled(text(600, 478, "what did it buy?", 38, BLUE, 600, "middle"), SERIF),
               gauge(968, 262, 142, 0.62, "$ / month", "the invoice"))


def receipts():
    """What the price list shows, and what the bill says, for the 11 tasks a worker solved."""
    solved = solved_tasks()
    worker, load, hand, opus, solo = (sum(r[k] or 0 for r in solved) for k in (
        "worker_usd", "load_usd", "handover_usd", "opus_usd", "solo_usd"))
    hand -= load  # the log's handover figure includes start-up
    after = opus - load - hand

    def paper(x, y, w, h):
        teeth = "".join(f"L{x + w - n * w / 22:g} {y + h + (14 if n % 2 else 0):g}" for n in range(23))
        return (f'<rect x="{x + 9:g}" y="{y + 10:g}" width="{w:g}" height="{h:g}" fill="#e6e7ea"/>'
                + path(f"M{x:g} {y:g}H{x + w:g}V{y + h:g}{teeth}Z", INK, 2.5, WHITE))

    def entry(x, w, y, name, value, weight=400, fill=INK):
        return text(x + 34, y, name, 26, fill, weight) + text(x + w - 34, y, f"${value:.2f}", 26, fill, weight, "end")

    def rule(x, w, y):
        return line(x + 34, y, x + w - 34, y, INK, 2, 'stroke-dasharray="3 6"')

    a, b, w = 70, 640, 490
    left = [paper(a, 40, w, 270), text(a + w / 2, 92, "THE WORKER'S RECEIPT", 27, weight=700, anchor="middle"),
            text(a + w / 2, 126, "11 tasks, all solved", 22, QUIET, anchor="middle"), rule(a, w, 150),
            entry(a, w, 196, "Haiku, Sonnet", worker), rule(a, w, 222), entry(a, w, 268, "TOTAL", worker, 700)]
    right = [paper(b, 40, w, 500), text(b + w / 2, 92, "THE BILL", 27, weight=700, anchor="middle"),
             text(b + w / 2, 126, "the same 11 tasks", 22, QUIET, anchor="middle"), rule(b, w, 150),
             entry(b, w, 196, "Haiku, Sonnet", worker), entry(b, w, 248, "Opus: start-up", load, 400, "#a94f07"),
             entry(b, w, 292, "Opus: handover", hand, 400, "#a94f07"),
             entry(b, w, 336, "Opus: after solved", after, 400, "#a94f07"), rule(b, w, 364),
             entry(b, w, 410, "TOTAL", worker + opus, 700), entry(b, w, 454, "Opus alone", solo, 400, QUIET),
             text(b + w / 2, 508, f"supervision = {opus / worker:.1f} x the work", 24, "#a94f07", 700, "middle")]
    return svg(600, styled("".join(left + right), MONO),
               styled(text(a + w / 2, 402, "What the delegation reports", 32, QUIET, anchor="middle")
                      + text(a + w / 2, 444, "is not what it costs.", 32, QUIET, anchor="middle"), SERIF))


def per_task():
    """Every one of the 11 tasks: Opus's side and the worker's, against Opus alone."""
    solved = sorted(solved_tasks(), key=lambda r: (r["opus_usd"] + r["worker_usd"]) / r["solo_usd"])
    x0, scale, step = 230, 840, 44
    out = [text(40, 40, "The tax is paid on every task, and its size varies", 24, weight=700),
           text(40, 68, "The 11 tasks a worker solved, ordered by the share of the cost that delegating saved. "
                        "API list prices", 16, QUIET)]
    bottom = 100 + step * len(solved)
    for tick in (0, 0.25, 0.5, 0.75):
        x = x0 + tick * scale
        out += [line(x, 92, x, bottom, GRID), text(x, bottom + 24, f"${tick:.2f}", 15, QUIET, anchor="middle")]
    for n, r in enumerate(solved):
        y = 104 + step * n
        load, rest, work = (v * scale for v in (r["load_usd"], r["opus_usd"] - r["load_usd"], r["worker_usd"]))
        saved = 1 - (r["opus_usd"] + r["worker_usd"]) / r["solo_usd"]
        end = x0 + r["solo_usd"] * scale
        out += [text(x0 - 14, y + 19, r["task"], 15, anchor="end"), rect(x0, y, load, 26, GREY, None, 0),
                rect(x0 + load, y, rest, 26, BLUE, None, 0), rect(x0 + load + rest, y, work, 26, ORANGE, None, 0),
                line(end, y - 5, end, y + 31, INK, 3.5),
                text(1160, y + 19, f"{saved * 100:+.0f}%".replace("-", "−").replace("+0%", "0%").replace("−0%", "0%"),
                     16, INK if saved > 0.005 else "#a94f07", 700, "end")]
    out.append(text(1160, 88, "Saved", 15, QUIET, anchor="end"))
    y = bottom + 56
    for x, fill, label in ((40, GREY, "Opus: start-up"), (220, BLUE, "Opus: handover and review"),
                           (490, ORANGE, "Worker")):
        out += [rect(x, y - 13, 16, 16, fill, None, 3), text(x + 24, y, label, 16, QUIET)]
    out += [line(608, y - 15, 608, y + 5, INK, 3.5), text(620, y, "Opus alone", 16, QUIET)]
    return svg(bottom + 78, *out)


def goodhart():
    """Code that the project reaches, and scripts that nothing does."""
    def box(x, y, name, w=218, orphan=False):
        frame = dashed(x, y, w, 58, "#fdf0e4", ORANGE) if orphan else rect(x, y, w, 58, WHITE, BLUE, 8)
        return frame + text(x + w / 2, y + 38, name, 26, "#a94f07" if orphan else INK, 500, "middle")

    links = [((330, 138), (210, 206)), ((330, 138), (450, 206)), ((210, 264), (210, 336)), ((450, 264), (450, 336)),
             ((210, 264), (438, 336))]
    orphans = [(722, 92, "try_1.py"), (928, 158, "try_2.py"), (700, 218, "search.py"), (916, 290, "try_3.py"),
               (708, 352, "scan_all.py")]
    return svg(600, rect(24, 24, 600, 552, "#f3f8fe", None, 16), rect(648, 24, 528, 552, PANEL, None, 16),
               *(arrow(*p, *q) for p, q in links), box(221, 80, "entry point"), box(101, 206, "parser"),
               box(341, 206, "report"), box(101, 336, "new_rule()"), box(341, 336, "new_table()"),
               *(box(x, y, name, 206, True) for x, y, name in orphans),
               text(324, 472, "Something uses it", 34, weight=700, anchor="middle"),
               text(324, 520, "counts as progress", 30, QUIET, anchor="middle"),
               text(912, 472, "Nothing uses it", 34, weight=700, anchor="middle"),
               text(912, 520, "15 to 220 points a checkpoint", 30, QUIET, anchor="middle"),
               text(912, 556, "before the rule changed", 30, QUIET, anchor="middle"))


def thrashing():
    """The shape of Denning's argument. A sketch with no data, and labelled as one."""
    curve = "M130 470C300 300 420 150 610 118C730 98 770 120 800 220C830 330 880 430 1090 462"
    return svg(600, line(130, 470, 1120, 470, INK, 4), line(130, 470, 130, 70, INK, 4), path(curve, BLUE, 8),
               line(762, 92, 762, 470, INK, 2.5, 'stroke-dasharray="10 8"'),
               text(440, 82, "useful work", 36, weight=600, anchor="middle"),
               text(800, 128, "thrashing", 40, "#a94f07", 700),
               text(850, 262, "Busy, and", 32, QUIET), text(850, 302, "getting nothing done", 32, QUIET),
               text(625, 526, "programs admitted to memory →", 34, QUIET, anchor="middle"),
               text(40, 584, "Sketch of the idea, not data", 28, QUIET),
               '<g transform="translate(92 290) rotate(-90)">' + text(0, 0, "work done →", 34, QUIET, anchor="middle")
               + "</g>")


def governor():
    """A steam engine's two safeguards: a governor that adjusts, and a relief valve that doesn't ask."""
    def ball(x, y):
        return ring(x, y, 40, 3.5) + hatch_ball(x, y)

    def hatch_ball(x, y):
        return "".join(path(f"M{x - 28 + 9 * n:g} {y + 26 - 2 * n:g}Q{x + 6 + 5 * n:g} {y + 24 - 3 * n:g} "
                            f"{x + 28:g} {y - 16 + 7 * n:g}", INK, 1.6) for n in range(4))

    cx = 300
    left = [rect(cx - 9, 78, 18, 372, WHITE, INK, 3), hatch(cx - 1, 80, 9, 368, 7), ring(cx, 72, 15, 3.5),
            path(f"M{cx - 10} 104L{cx - 168} 250M{cx + 10} 104L{cx + 168} 250", INK, 9),
            path(f"M{cx - 10} 104L{cx - 168} 250M{cx + 10} 104L{cx + 168} 250", WHITE, 3.5),
            path(f"M{cx - 104} 191L{cx - 28} 296M{cx + 104} 191L{cx + 28} 296", INK, 7),
            path(f"M{cx - 104} 191L{cx - 28} 296M{cx + 104} 191L{cx + 28} 296", WHITE, 2.5),
            ball(cx - 172, 258), ball(cx + 172, 258),
            rect(cx - 40, 290, 80, 36, WHITE, INK, 4), hatch(cx + 4, 291, 35, 34, 8),
            path(f"M{cx + 40} 308H{cx + 214}V398", INK, 6), rect(cx + 170, 398, 88, 40, WHITE, INK, 4),
            path(f"M{cx + 178} 432L{cx + 250} 404", ORANGE, 7),
            path(f"M{cx - 60} 450H{cx + 60}L{cx + 84} 476H{cx - 84}Z", INK, 3.5, WHITE),
            hatch(cx - 50, 452, 100, 22, 9),
            path(f"M{cx - 92} 60A98 26 0 0 1 {cx + 74} 48", BLUE, 5, extra='marker-end="url(#a)"')]
    vx = 890
    right = [path(f"M{vx - 160} 476V404Q{vx - 160} 380 {vx - 136} 380H{vx + 136}Q{vx + 160} 380 {vx + 160} 404V476Z",
                  INK, 3.5, WHITE), hatch(vx + 60, 384, 97, 90, 10),
             rect(vx - 46, 300, 92, 80, WHITE, INK, 3), hatch(vx + 12, 301, 33, 78, 8),
             path(f"M{vx - 60} 300H{vx + 60}L{vx + 34} 268H{vx - 34}Z", INK, 3.5, ORANGE),
             path(f"M{vx - 34} 262" + "".join(f"L{vx + (-34 if n % 2 else 34)} {250 - 15 * n}" for n in range(9)),
                  INK, 6), rect(vx - 52, 100, 104, 22, WHITE, INK, 3),
             line(vx - 62, 300, vx - 62, 92, INK, 6), line(vx + 62, 300, vx + 62, 92, INK, 6),
             rect(vx - 76, 78, 152, 18, WHITE, INK, 3),
             *(path(f"M{vx + s * 78} {286 - 14 * n}Q{vx + s * 118} {262 - 26 * n} {vx + s * 158} {282 - 34 * n}T"
                    f"{vx + s * 226} {262 - 42 * n}", GREY, 5) for s in (-1, 1) for n in range(3))]
    return svg(600, *left, *right, line(600, 60, 600, 560, GRID, 2),
               styled(text(cx, 528, "The governor", 40, weight=600, anchor="middle")
                      + text(cx, 570, "senses the speed and adjusts it", 32, QUIET, anchor="middle")
                      + text(vx, 528, "The relief valve", 40, weight=600, anchor="middle")
                      + text(vx, 570, "opens at its limit, whatever happens", 32, QUIET, anchor="middle"), SERIF))


def thirty_tasks():
    """The delegation A/B, task by task."""
    runs = [r for r in rows("stretcher_ab_2026-12-22/out.jsonl") if r["arm"] in ("arm_a_opus", "arm_b_stretcher")]
    cost = {}
    for r in runs:
        cost.setdefault(r["instance_id"], {})[r["arm"]] = r["cost_usd"]
    pairs = sorted((c["arm_a_opus"], c["arm_b_stretcher"], i) for i, c in cost.items() if len(c) == 2)
    assert len(pairs) == 30 and all(a > b for a, b, _ in pairs)
    low, high, x0, x1, step = 0.005, 3.0, 300, 1130, 17

    def x(v):
        return x0 + (log10(v) - log10(low)) / (log10(high) - log10(low)) * (x1 - x0)

    bottom = 96 + step * 30
    out = [text(40, 40, "Cheaper on every one of the 30 tasks", 24, weight=700),
           text(40, 68, "Delegation A/B, one line per SWE-bench Verified task. Cost per run on a logarithmic scale", 16,
                QUIET)]
    for v in (0.01, 0.03, 0.1, 0.3, 1, 3):
        out += [line(x(v), 88, x(v), bottom, GRID), text(x(v), bottom + 24, f"${v:g}", 15, QUIET, anchor="middle")]
    for n, (a, b, name) in enumerate(pairs):
        y = 102 + step * n
        assert low <= b and a <= high, (a, b)
        out += [text(x0 - 14, y + 5, name.split("__")[1], 13, anchor="end"), line(x(b), y, x(a), y, "#b9bec6", 3),
                dot(x(a), y, DARK, 6), dot(x(b), y, BLUE, 6)]
    top = max(pairs, key=lambda p: p[1])
    y = bottom + 58
    out += [dot(48, y - 5, BLUE), text(64, y, f"Reckon, ${sum(p[1] for p in pairs):.2f} in all", 16, QUIET),
            dot(308, y - 5, DARK), text(324, y, f"Opus alone, ${sum(p[0] for p in pairs):.2f} in all", 16, QUIET),
            text(1160, y, f"{top[2].split('__')[1]} was escalated to Opus: ${top[1]:.2f}", 16, QUIET, anchor="end")]
    return svg(bottom + 80, *out)


def published():
    """How long each protocol was public before its results. Times are the commits' own, from this repository."""
    minutes = (("Delegation A/B", 394), ("reckon heal A/B", 51), ("Live plateau calibration", 83),
               ("reckon heal A/B, rerun", 30), ("Second delegation probe", 71))
    same = ("SWE-bench plateau gates", "Red-stop A/B", "First delegation probe", "Budget-gate live test")

    x0, step = 330, 40
    out = [text(40, 40, "Which protocols the public history shows to come first", 24, weight=700),
           text(40, 68, "Time between the commit that published a protocol and the commit that published its results",
                16, QUIET)]
    for n, (name, span) in enumerate(minutes):
        y = 96 + step * n
        label = f"{span // 60} h {span % 60:02d} min" if span >= 60 else f"{span} min"
        out += [text(x0 - 16, y + 19, name, 16, anchor="end"), rect(x0, y, span * 1.7, 26, BLUE, None, 4),
                text(x0 + span * 1.7 + 12, y + 19, label, 16, weight=700)]
    for n, name in enumerate(same, len(minutes)):
        y = 96 + step * n
        out += [text(x0 - 16, y + 19, name, 16, anchor="end"), line(x0 + 2, y, x0 + 2, y + 26, ORANGE, 4),
                text(x0 + 16, y + 19, "same commit as its results", 16, "#a94f07")]
    y = 96 + step * 9
    out += [text(x0 - 16, y + 19, "Open-session delegation", 16, anchor="end"), dashed(x0, y, 800, 26),
            text(x0 + 16, y + 19, "public, and not run yet", 16, weight=600), line(x0, 88, x0, y + 34, INK, 1.5)]
    return svg(y + 52, *out)


def pipeline():
    """What happens to one delegated task."""
    steps = (("One sentence", "from the supervisor"), ("Context packer", "failing tests, signatures"),
             ("Check before", "what already fails"), ("Worker", "Haiku or Sonnet"),
             ("Check after", "only new failures, count"), ("Security gate", "paths and lines, syntax tree"))
    out = [text(40, 40, "One sentence goes out, and a verdict comes back", 24, weight=700)]
    w, gap = 170, 20
    for n, (name, detail) in enumerate(steps):
        x, fill = 40 + n * (w + gap), {0: "#e8f1fc", 3: "#fdf0e4"}.get(n, WHITE)
        first, _, second = detail.partition(", ") if ", " in detail else (detail, "", "")
        out += [rect(x, 72, w, 104, fill, ORANGE if n == 3 else BLUE), text(x + w / 2, 106, name, 18, weight=700,
                                                                           anchor="middle"),
                text(x + w / 2, 132, first, 14.5, QUIET, anchor="middle"),
                text(x + w / 2, 152, second, 14.5, QUIET, anchor="middle")]
        if n:
            out.append(arrow(x - gap + 1, 124, x - 2, 124))
    results = (("solved", "the check passes and nothing is flagged: the supervisor can accept it"),
               ("needs_review", "it passes, and a security rule was touched: the supervisor reads those lines"),
               ("handed back", "it isn't done: the supervisor gets the diff and the reason"))
    out.append(path("M1075 178V206H215V226M600 206V226M985 206V226", BLUE, 2))
    for n, (name, detail) in enumerate(results):
        x = 40 + 385 * n
        a, b = detail.split(": ")
        out += [rect(x, 228, 350, 96, PANEL, GRID), text(x + 18, 258, name, 18, weight=700),
                text(x + 18, 283, a, 14.5, QUIET), text(x + 18, 305, b, 14.5, QUIET)]
    out.append(text(40, 356, "Only the two tinted boxes use a model. The rest are fixed rules on the server.", 16,
                    QUIET))
    return svg(376, *out)


def cohort():
    """The sessions after validation: a task that failed its check gives way to the next reserve that passed."""
    data = json.loads((ROOT / "evals/registrations/2026-12-23_open_session_tasks.json").read_text())
    checked = json.loads((ROOT / "evals/results/open_session_validation_2026-12-24.json").read_text())
    spare = (i for i in [*data["reserve"], *data["fallback"]] if checked[i]["ok"])
    return [{**x, "tasks": [i if checked[i]["ok"] else next(spare) for i in x["tasks"]], "planned": x["tasks"]}
            for x in data["sessions"]]


def open_sessions():
    """The open-session test, drawn from its locked task list and the validation."""
    shade = {"django": "#cfe2fa", "sympy": "#fbdcc0", "scikit-learn": "#dfe2e7", "matplotlib": "#d9ecd9",
             "astropy": "#e6dcf3", "pytest": "#f7e9b8"}
    out = [text(40, 40, "The next test: six open sessions of five unseen tasks, each run in both arms", 24, weight=700),
           text(40, 68, "One Claude Code process per row, with /clear between tasks. The start-up charge is paid once",
                16, QUIET), text(1160, 104, "Runs first", 15, QUIET, anchor="end")]
    for n, session in enumerate(cohort()):
        y = 116 + 56 * n
        out += [text(40, y + 28, f"Session {session['session']}", 16, weight=600), rect(136, y, 72, 44, GREY, None, 6),
                text(172, y + 28, "start-up", 14, WHITE, 600, "middle")]
        for i, task in enumerate(session["tasks"]):
            repo, number = task.split("__")[1].rsplit("-", 1)
            x = 220 + 164 * i
            out += [rect(x, y, 152, 44, shade[repo], None if task in session["planned"] else GREY, 6),
                    text(x + 76, y + 19, repo, 14, weight=600, anchor="middle"),
                    text(x + 76, y + 36, number, 13.5, "#3d3d3d", anchor="middle")]
        out.append(text(1160, y + 28, "Opus alone" if session["first_arm"] == "control" else "Opus + Reckon", 14.5,
                        anchor="end"))
    y = 116 + 56 * 6
    out += [line(40, y + 6, 1160, y + 6),
            text(40, y + 36, "Passes at a net saving of 50% or more (p < 0.01), with at most one task fewer solved. "
                             "A saving under 20% falsifies the hypothesis.", 16),
            text(40, y + 62, "Six security-sensitive tasks follow, which Opus should keep. No model has been called "
                             "for this test yet.", 16, QUIET),
            text(40, y + 88, "A grey outline marks a reserve that replaced a task whose environment or tests failed a "
                             "free check.", 16, QUIET)]
    return svg(y + 108, *out)


PLATES = {
    "plate1-the-missing-instrument.png": missing_gauge,
    "plate2-two-receipts.png": receipts,
    "plate3-used-and-unused.png": goodhart,
    "plate4-thrashing.png": thrashing,
    "plate5-governor-and-valve.png": governor,
    "fig5-oversight-per-task.png": per_task,
    "fig6-verified-delegation.png": pipeline,
    "fig7-protocol-timing.png": published,
    "fig8-open-session-design.png": open_sessions,
    "fig9-thirty-tasks.png": thirty_tasks,
}

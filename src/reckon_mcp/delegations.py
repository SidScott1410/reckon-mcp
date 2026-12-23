"""What delegating really cost: the worker, plus what the main session spent on handing over and reviewing.

Read from the main session's own transcript, one request (user prompt) at a time. Every turn belongs to at most one
delegation, or to none:

- handover: the turn that calls stretch_delegate, and the turns that led up to it. A turn that edits files is the main
  session's own work, so the lead-up starts again after it.
- review: the turns after a worker's finished patch comes back, until the next delegation, the next user prompt, or the
  first edit in a folder the worker didn't touch, which starts other work.
- After a hand-back the main session does the task itself, as it would have without a worker. Those turns aren't
  overhead, and the hand-back counts as a loss: the worker and the handover.

An edit made through Bash can't be told from any other command, so other work that starts that way still counts as
review. That overstates the overhead, never the saving.
"""
from __future__ import annotations

import os
import sqlite3
from collections.abc import Iterable
from dataclasses import dataclass, field

from .ledger import Trajectory, Turn
from .plateau import EDIT_TOOLS, edited_path

REVIEWED = ("solved", "needs_review", "unverified")
TOOL = "stretch_delegate"


@dataclass
class Delegation:
    worker_session_id: str  # "" while the worker is running
    status: str
    worker_usd: float = 0.0
    est_baseline_usd: float = 0.0
    files: list[str] = field(default_factory=list)
    handover_usd: float | None = 0.0  # None if a turn's model has no known price
    review_usd: float | None = 0.0

    @property
    def orchestrator_overhead_usd(self) -> float | None:
        return None if None in (self.handover_usd, self.review_usd) else self.handover_usd + self.review_usd


def net(status: str, worker_usd: float, est_baseline_usd: float, overhead_usd: float) -> dict[str, float]:
    """Only checked work with nothing flagged is credited with what the baseline model would have cost."""
    total = worker_usd + overhead_usd
    return {"worker_usd": round(worker_usd, 6), "orchestrator_overhead_usd": round(overhead_usd, 6),
            "net_total_usd": round(total, 6),
            "net_saved_usd": round((est_baseline_usd if status == "solved" else 0.0) - total, 6)}


def _add(a: float | None, b: float | None) -> float | None:
    return None if a is None or b is None else a + b


def _elsewhere(path: str, files: list[str], cwd: str | None) -> bool:
    """Is this edit outside every folder the worker changed? A neighbouring file is still the same piece of work."""
    if not files:
        return False
    for f in files:
        d = os.path.dirname(f)
        if path.endswith("/" + f) or path == f:
            return False
        parent = os.path.dirname(path)
        if parent in (d, cwd if not d else None) or (d and parent.endswith("/" + d)):
            return False
    return True


def _requests(tr: Trajectory) -> Iterable[list[Turn]]:
    cuts = [0, *(p.before_turn for p in tr.prompts), len(tr.turns)]
    return (tr.turns[a:b] for a, b in zip(cuts, cuts[1:], strict=False) if b > a)


def attribute(tr: Trajectory) -> list[Delegation]:
    """Each delegation in a session, with the turns spent on it."""
    by_id = {c.id: c for c in tr.calls}
    out: list[Delegation] = []
    for turns in _requests(tr):
        lead: float | None = 0.0
        reviewing: Delegation | None = None
        taken_over = False
        for t in turns:
            calls = [by_id[i] for i in t.tool_ids]
            mine = [c for c in calls if c.name.split("__")[-1] == TOOL
                    and ((c.delegation or {}).get("worker_session_id") or not c.has_result)]
            edits = [edited_path(c.name, c.input) for c in calls if c.name in EDIT_TOOLS and not c.is_error]
            if mine:
                for c in mine:  # several in one reply share it
                    share = None if t.cost_usd is None else t.cost_usd / len(mine)
                    d = Delegation(**(c.delegation or {"worker_session_id": "", "status": "running"}))
                    d.handover_usd = _add(lead, share)
                    lead = 0.0
                    out.append(d)
                reviewing = out[-1] if out[-1].status in REVIEWED else None
                taken_over = reviewing is None
            elif reviewing and not any(_elsewhere(e, reviewing.files, tr.cwd) for e in edits):
                reviewing.review_usd = _add(reviewing.review_usd, t.cost_usd)
            elif taken_over:
                continue
            else:
                reviewing = None
                lead = 0.0 if edits else _add(lead, t.cost_usd)
    return out


def running_handover(tr: Trajectory) -> float | None:
    """For the delegation that is running now: what the main session has spent on it. None if it can't be seen."""
    found = attribute(tr)
    waiting = {c.id for c in tr.calls if c.name.split("__")[-1] == TOOL and not c.has_result}
    # an older call with no answer was cancelled; the running one is in the session's latest reply
    if not found or found[-1].worker_session_id or not waiting & set(tr.turns[-1].tool_ids):
        return None
    return found[-1].handover_usd


def settle(con: sqlite3.Connection, tr: Trajectory) -> None:
    """Store each delegation's overhead so far. A later call for the same session replaces it."""
    with con:
        con.executemany("UPDATE stretches SET overhead_usd = ? WHERE worker_session_id = ?",
                        [(d.orchestrator_overhead_usd, d.worker_session_id) for d in attribute(tr)
                         if d.worker_session_id and d.orchestrator_overhead_usd is not None])


def usd(x: float) -> str:
    return f"${x:.2f}" if x >= 0.10 else f"${x:.3f}"


def verdict(saved: float) -> str:
    """Never a saving that isn't one."""
    if not round(saved, 3):
        return "no saving: about even (est.)"
    return f"~{usd(saved)} net saved (est.)" if saved > 0 else f"no saving: ~{usd(-saved)} net overhead (est.)"


def session_line(tr: Trajectory) -> str:
    """For the receipt at Stop: every finished delegation of the session. Empty if there was none."""
    every = [d for d in attribute(tr) if d.worker_session_id]
    known = [d for d in every if d.orchestrator_overhead_usd is not None]
    if not every:
        return ""
    if len(known) < len(every):
        return f"Stretcher ({len(every)} delegated): saving unknown, the main session's model has no price"
    rows = [net(d.status, d.worker_usd, d.est_baseline_usd, d.orchestrator_overhead_usd or 0.0) for d in known]
    worker, over, saved = (sum(r[k] for r in rows) for k in ("worker_usd", "orchestrator_overhead_usd",
                                                             "net_saved_usd"))
    return (f"Stretcher ({len(every)} delegated): {usd(worker)} worker + {usd(over)} handover and review, "
            f"{verdict(saved)}")

"""How often does the Stretcher's diff scan flag ordinary work? Free: it reads diffs that are already on this machine.

    python evals/scan_stored_diffs.py FOLDER [PREFIX]     e.g. ~/reckon-ab/diffs ab-arm_b_

Prints the flagged diffs. It then plants one risky line in the first source file of each diff and scans again, because
a scan that can't read a diff would also report nothing.
"""
from __future__ import annotations

import json
import re
import sys
from pathlib import Path

from reckon_mcp.stretcher import scan_diff

CANARY = "+requests.get(url, verify=False)"


def planted(patch: str) -> str:
    """The diff with CANARY at the top of the first hunk in a file that is code, not prose or a test."""
    def grow(m: re.Match) -> str:
        return f"@@ -{m[1]} +{m[2]},{int(m[3] or 1) + 1} @@{m[4]}\n{CANARY}\n"

    parts = re.split(r"^(?=diff --git )", patch, flags=re.M)
    for k, part in enumerate(parts):
        name = re.match(r"diff --git a/(\S+)", part)
        if name and re.search(r"\.(?:py|js|html)$", name[1]) and not re.search(r"(?:^|/)tests?/|/test_", name[1]):
            parts[k] = re.sub(r"^@@ -(\S+) \+(\d+)(?:,(\d+))? @@(.*)\n", grow, part, count=1, flags=re.M)
            return "".join(parts)
    return ""


def main() -> int:
    if len(sys.argv) not in (2, 3):
        raise SystemExit(__doc__)
    files = sorted(Path(sys.argv[1]).expanduser().glob(f"{''.join(sys.argv[2:])}*.diff"))
    patches = {f.stem: f.read_text(errors="replace") for f in files}
    flagged = {k: [f"{x.rule} {x.file}:{x.line} {x.text}" for x in hits]
               for k, p in patches.items() if (hits := scan_diff(p))}
    risky = {k: x for k, p in patches.items() if (x := planted(p))}
    blind = [k for k, p in risky.items() if CANARY not in {x.text for x in scan_diff(p)}]
    print(json.dumps({"diffs": len(files), "flagged": len(flagged), "flags": flagged,
                      "no_code_to_plant_in": sorted(set(patches) - set(risky)),
                      "planted_line_missed": blind}, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

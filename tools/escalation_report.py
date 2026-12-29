"""Where do my local models keep getting stuck?

    python tools\\escalation_report.py [path to escalations.jsonl]

Reads the watcher's log (labels and numbers only) and prints the escalation
rate by task type and model, the top reasons, how often Claude solved it, and
the three task types that fail most. Standard library only.
"""

from __future__ import annotations

import json
import os
import sys
from collections import Counter
from pathlib import Path

ENOUGH = 20
ASKED = ("solved", "failed", "unverified")


def share(part: int, whole: int) -> str:
    return f"{part} of {whole} ({round(100 * part / whole) if whole else 0}%)"


def report(events: list[dict]) -> str:
    count = len(events)
    if count < ENOUGH:
        return f"not enough data yet ({count} event{'' if count == 1 else 's'}, need {ENOUGH})"
    lines = [f"Escalation report: {count} events", ""]

    lines.append("Stuck, by task type and model (stuck of all tasks)")
    total = Counter((e.get("task_type"), e.get("model")) for e in events)
    stuck = Counter((e.get("task_type"), e.get("model")) for e in events
                    if e.get("result") != "local")
    for key in sorted(total, key=lambda k: (-stuck[k], str(k))):
        lines.append(f"  {key[0]} / {key[1]}: {share(stuck[key], total[key])}")

    lines += ["", "Top reasons"]
    reasons = Counter(e.get("reason") for e in events if e.get("result") != "local")
    for reason, number in reasons.most_common():
        lines.append(f"  {reason}: {number}")

    asks = [e for e in events if e.get("result") in ASKED]
    solved = sum(1 for e in asks if e.get("result") == "solved")
    lines += ["", f"Solved by Claude: {share(solved, len(asks))[:-1].replace(' (', ' asks (')})"]

    lines += ["", "Task types failing most (not solved in the end, of all tasks of that type)"]
    by_type = Counter(e.get("task_type") for e in events)
    unsolved = Counter(e.get("task_type") for e in events
                       if e.get("result") not in ("local", "solved"))
    worst = sorted(unsolved, key=lambda t: (-unsolved[t], str(t)))[:3]
    for place, task_type in enumerate(worst, 1):
        lines.append(f"  {place}. {task_type}: {share(unsolved[task_type], by_type[task_type])}")
    if not worst:
        lines.append("  none")
    return "\n".join(lines)


def load(path: Path) -> list[dict]:
    events = []
    try:
        for line in path.read_text("utf-8").splitlines():
            try:
                event = json.loads(line)
            except ValueError:
                continue
            if isinstance(event, dict):
                events.append(event)
    except OSError:
        pass
    return events


if __name__ == "__main__":
    default = Path(os.environ.get("APPDATA", ".")) / "ReadAloud" / "escalations.jsonl"
    print(report(load(Path(sys.argv[1]) if len(sys.argv) > 1 else default)))

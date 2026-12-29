"""Score the scrubber on hard everyday questions: ones with nothing private in
them that a pattern might still change.

    python tools\\scrub_ordinary_hard.py --split tune       odd ids: look, then fix
    python tools\\scrub_ordinary_hard.py --split held_out   even ids: score once
    python tools\\scrub_ordinary_hard.py --split tune --names   also ask the local model

The questions (tools/scrub_ordinary_hard.json) were written by a separate agent
that never saw the scrubber. The split is by id and was fixed before any of
them was scored. A question passes when it comes back unchanged.
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "tools" / "scrub_ordinary_hard.json"


def chosen(rows: list[dict], split: str) -> list[dict]:
    odd = split == "tune"
    return [row for row in rows if (int(row["id"].rsplit("-", 1)[1]) % 2 == 1) == odd]


def main() -> int:
    parser = argparse.ArgumentParser(description="Hard everyday questions, unchanged or not.")
    parser.add_argument("--split", required=True, choices=["tune", "held_out"])
    parser.add_argument("--names", action="store_true", help="also run the local name check")
    parser.add_argument("--data", type=Path, default=DATA)
    args = parser.parse_args()

    sys.path.insert(0, str(ROOT / "app"))
    import scrub

    names = None
    if args.names:
        from local_chat import DEFAULT_MODEL as model

        def names(text: str) -> list[str]:
            return scrub.model_names(text, model)

    rows = chosen(json.loads(args.data.read_text("utf-8")), args.split)
    changed: list[tuple[dict, str]] = []
    down = 0
    for row in rows:
        box = scrub.Scrubber(names=names)  # a fresh conversation each time
        out = box.scrub(row["text"])
        down += not box.names_ok
        if out != row["text"]:
            changed.append((row, out))

    traps = Counter(row["trap"] for row in rows)
    hit = Counter(row["trap"] for row, _ in changed)
    print(f"HARD EVERYDAY QUESTIONS, {args.split}"
          + (" with the name check" if args.names else " (patterns only)"))
    for trap in sorted(traps):
        print(f"  {trap:<28} changed {hit[trap]:>3} of {traps[trap]:>3}")
    print(f"\nCHANGED: {len(changed)} of {len(rows)}")
    if args.names and down:
        print(f"(the name check did not answer in time for {down} of them)")
    for row, out in changed:
        print(f"- {row['id']} [{row['trap']}]\n    in:  {row['text']}\n    out: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

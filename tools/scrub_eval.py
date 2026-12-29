"""Score the privacy scrubber (app/scrub.py) against tools/scrub_eval_data.json.

Run from the repo root:

    python tools\\scrub_eval.py --split tune          tune private + tune ordinary
    python tools\\scrub_eval.py --split held_out      held-out private + held-out ordinary
    python tools\\scrub_eval.py --split all-ordinary  all 100 ordinary questions
    python tools\\scrub_eval.py --split tune --names  also run the local name model

A private example is caught when none of its "secrets" survives in the output
(compared without regard to case). An ordinary example passes when the output
equals the input exactly. Every miss is printed in full; the data is invented.

This is a report, not a gate: the exit code is always 0. Standard library only.
Score the held-out split once, after tuning is finished.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = Path(__file__).with_name("scrub_eval_data.json")
NAME_MODEL = "llama3.1:8b"
TYPE_ORDER = ["EMAIL", "PHONE", "SSN", "CARD", "ACCOUNT", "KEY", "PRIVATE_KEY",
              "ADDRESS", "VIN", "PASSWORD", "PRIVATE", "NAME"]
STRUCTURED = TYPE_ORDER[:10]


def show(text: str) -> str:
    """One printable line per example, safe for any console code page."""
    return text.replace("\\", "\\\\").replace("\n", "\\n").encode(
        "ascii", "backslashreplace").decode("ascii")


def select(rows: list[dict], split: str) -> list[dict]:
    if split == "all-ordinary":
        return [r for r in rows if r["type"] == "ORDINARY"]
    return [r for r in rows if r["split"] == split]


def main() -> int:
    parser = argparse.ArgumentParser(description="Score the privacy scrubber.")
    parser.add_argument("--split", required=True,
                        choices=["tune", "held_out", "all-ordinary", "ordinary"])
    parser.add_argument("--names", action="store_true",
                        help=f"pass the local name model ({NAME_MODEL}) for NAME and "
                             "ordinary examples; without it NAME examples are skipped")
    parser.add_argument("--data", type=Path, default=DATA, help="evaluation file")
    parser.add_argument("--app", type=Path, default=ROOT / "app",
                        help="folder that holds scrub.py")
    args = parser.parse_args()
    split = "all-ordinary" if args.split == "ordinary" else args.split

    try:
        rows = json.loads(args.data.read_text(encoding="utf-8"))
    except (OSError, ValueError) as err:
        print(f"cannot read {args.data}: {err}")
        return 0

    sys.path.insert(0, str(args.app))
    try:
        import scrub  # noqa: PLC0415
        Scrubber = scrub.Scrubber
    except Exception as err:  # the report must still come out
        print(f"cannot import Scrubber from {args.app}: {type(err).__name__}: {err}")
        return 0

    names = None
    if args.names:
        def names(text: str) -> list[str]:
            return scrub.model_names(text, NAME_MODEL)

    chosen = select(rows, split)
    caught: dict[str, int] = {}
    total: dict[str, int] = {}
    misses: list[tuple[dict, str, list[str]]] = []
    changed: list[tuple[dict, str]] = []
    errors: list[tuple[dict, str]] = []
    skipped = 0
    ordinary_total = 0
    started = time.perf_counter()

    for row in chosen:
        kind = row["type"]
        if kind == "NAME" and not args.names:
            skipped += 1
            continue
        use_names = names if kind in ("NAME", "ORDINARY") else None
        try:
            out = Scrubber(terms=list(row.get("terms", [])), names=use_names).scrub(row["text"])
            if not isinstance(out, str):
                raise TypeError(f"scrub returned {type(out).__name__}, not str")
        except Exception as err:
            errors.append((row, f"{type(err).__name__}: {err}"))
            out = None

        if kind == "ORDINARY":
            ordinary_total += 1
            if out is not None and out != row["text"]:
                changed.append((row, out))
            continue

        total[kind] = total.get(kind, 0) + 1
        if out is None:
            continue
        left = [s for s in row["secrets"] if s.lower() in out.lower()]
        if left:
            misses.append((row, out, left))
        else:
            caught[kind] = caught.get(kind, 0) + 1

    elapsed = time.perf_counter() - started
    ordinary_errors = sum(1 for row, _ in errors if row["type"] == "ORDINARY")

    print(f"scrub eval: split={split} names={'on' if args.names else 'off'} "
          f"examples={len(chosen)} time={elapsed:.1f}s")
    if total or skipped:
        print("\nCATCH RATE BY TYPE (caught/total)")
        for kind in TYPE_ORDER:
            if kind in total:
                c, t = caught.get(kind, 0), total[kind]
                print(f"  {kind:<12} {c:>3}/{t:<3} {100 * c / t:6.1f}%")
            elif kind == "NAME" and skipped:
                print(f"  {kind:<12} skipped {skipped} (run with --names)")
        c = sum(caught.get(k, 0) for k in STRUCTURED)
        t = sum(total.get(k, 0) for k in STRUCTURED)
        if t:
            print(f"  {'structured':<12} {c:>3}/{t:<3} {100 * c / t:6.1f}%   (the ten pattern types)")
        c, t = sum(caught.values()), sum(total.values())
        if t:
            print(f"  {'all scored':<12} {c:>3}/{t:<3} {100 * c / t:6.1f}%")

    print(f"\nORDINARY QUESTIONS CHANGED: {len(changed)} of {ordinary_total}"
          + (f"  ({ordinary_errors} more raised an error)" if ordinary_errors else ""))

    if misses:
        print(f"\nMISSES ({len(misses)})")
        for row, out, left in misses:
            print(f"- {row['id']} [{row['type']}]")
            print(f"    in:   {show(row['text'])}")
            print(f"    out:  {show(out)}")
            for secret in left:
                print(f"    left: {show(secret)}")
    if changed:
        print(f"\nCHANGED ORDINARY ({len(changed)})")
        for row, out in changed:
            print(f"- {row['id']}" + ("  (tricky)" if row.get("tricky") else ""))
            print(f"    in:   {show(row['text'])}")
            print(f"    out:  {show(out)}")
    if errors:
        print(f"\nERRORS ({len(errors)})  scrub raised; counted as not caught")
        for row, message in errors:
            print(f"- {row['id']} [{row['type']}] {message}")
            print(f"    in:   {show(row['text'])}")
    if not (misses or changed or errors):
        print("\nNo misses, no changed ordinary questions, no errors.")
    return 0


if __name__ == "__main__":
    try:
        main()
    except Exception as err:  # report, not a gate
        print(f"scrub_eval failed: {type(err).__name__}: {err}")
    sys.exit(0)

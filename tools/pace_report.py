"""What adaptive pace would do to a text file, without speaking it.

    python tools/pace_report.py page.txt [more.txt ...] [--rate 3] [--show 5]

Prints the multiplier distribution, the clamp-hit rate, the SAPI steps the
chunks land on, and how long scoring took per chunk. Uses the adaptive_pace
section of the real settings.json, so a tuned weight shows up here first.
"""

from __future__ import annotations

import argparse
import statistics
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app"))

import chunker  # noqa: E402
import pacing  # noqa: E402
import settings  # noqa: E402


def report(path: Path, base_rate: int, config: dict, show: int) -> None:
    text = path.read_text("utf-8")
    spans = chunker.chunks(text)
    bounds = pacing.boundaries(text, [(s, e) for s, e, _ in spans])
    table = pacing.frequencies()
    seen: set[str] = set()
    paces, times = [], []
    for (_s, _e, piece), bound in zip(spans, bounds):
        t0 = time.perf_counter()
        paces.append(pacing.score_chunk(piece, seen, config, bound, table))
        times.append((time.perf_counter() - t0) * 1000)

    mults = [p.multiplier for p in paces]
    steps = [pacing.choose_step(m, base_rate, config["min_multiplier"], config["max_multiplier"])
             for m in mults]
    low = sum(p.clamped == "low" for p in paces)
    high = sum(p.clamped == "high" for p in paces)
    n = len(paces)
    q = statistics.quantiles(mults, n=10) if n > 1 else mults
    print(f"== {path.name}: {n} chunks, base rate {base_rate}")
    print(f"multiplier  min {min(mults):.3f}  p10 {q[0]:.3f}  median {statistics.median(mults):.3f}"
          f"  p90 {q[-1]:.3f}  max {max(mults):.3f}")
    print(f"clamp hits  low {low} ({low / n:.1%})  high {high} ({high / n:.1%})"
          f"  total {(low + high) / n:.1%}")
    hist = {k: steps.count(k) for k in sorted(set(steps))}
    print("steps       " + "  ".join(f"{k:+d}: {v} ({v / n:.0%})" for k, v in hist.items()))
    print(f"score ms    median {statistics.median(times):.3f}  max {max(times):.3f}")
    for p, (_s, _e, piece) in sorted(zip(paces, spans), key=lambda x: x[0].raw)[:show]:
        print(f"  slowest {p.raw:.3f} {p.features}: {piece[:70]!r}")
    for p, (_s, _e, piece) in sorted(zip(paces, spans), key=lambda x: -x[0].raw)[:show]:
        print(f"  fastest {p.raw:.3f}: {piece[:70]!r}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("files", nargs="+", type=Path)
    ap.add_argument("--rate", type=int, default=None)
    ap.add_argument("--show", type=int, default=0)
    args = ap.parse_args()
    prefs = settings.load()
    base = prefs["rate"] if args.rate is None else args.rate
    for f in args.files:
        report(f, base, prefs["adaptive_pace"], args.show)


if __name__ == "__main__":
    main()

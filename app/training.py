"""The opt-in training corpus: examples kept on purpose, to tune the scorer.

Ordinary use never writes a line of this file. The reader's standing promise is
that it keeps no record of what you have read — the duplicate window and the
replay store are both memory-only for exactly that reason, and the score log
records indices and scores rather than sentences. Tuning wants the opposite: the
text itself, on disk, so a weight change can be tried against something real.

So capture is explicit and one document at a time, from the tray menu, and there
is deliberately no hotkey for it. An accidental save writes down text somebody
never meant to keep; a slow save is a far smaller problem than that.

Records are appended and never rewritten. A rating arrives *after* the record it
rates, as its own line naming the id, because editing a line in place is how a
corpus gets truncated by a crash halfway through the write. Fold by id when
reading: the last rating for an id wins.

    %APPDATA%\\ReadAloud\\training\\corpus.jsonl
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from pathlib import Path

import summarize

SCHEMA = 1
RATINGS = ("good", "bad")


def corpus_path() -> Path:
    """Under the same app data dir as the rules and the score log.

    Outside the repository on purpose, so the file the app writes can never be
    committed by accident. The tests point this somewhere scratch.
    """
    home = Path(os.environ.get("APPDATA") or Path.home()) / "ReadAloud"
    return home / "training" / "corpus.jsonl"


def rules_sha256(rules: dict) -> str:
    """A fingerprint of the weights actually in effect.

    Not the rules version, which is a schema number: two people on version 4 can
    be running completely different weights, and an example that cannot say
    which ones produced it is not worth keeping.
    """
    canonical = json.dumps(rules, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def append(record: dict, path: Path | None = None) -> None:
    path = corpus_path() if path is None else path
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def save(sentences, selected, mode: str, rules: dict,
         path: Path | None = None) -> str:
    """Write one example and return its id.

    `sentences` is the whole source, split; `selected` indexes into it. Storing
    the split rather than one blob is what keeps the indices meaningful: re-
    splitting at tuning time would silently re-map every historical example the
    first time the chunker changed.
    """
    record = {
        "event": "corpus",
        "schema": SCHEMA,
        "id": uuid.uuid4().hex,
        "timestamp": summarize.now_iso(),
        "sentences": list(sentences),
        "selected": [int(i) for i in selected],
        "n_sentences": len(sentences),
        "mode": mode,
        "rules_sha256": rules_sha256(rules),
        "rules_version": int(rules.get("version", 0)),
        # Always present, so a never-rated example is still a complete record.
        # A later rating line supersedes it rather than editing it.
        "rating": None,
    }
    append(record, path)
    return record["id"]


def rate(record_id: str, rating: str, path: Path | None = None) -> None:
    if rating not in RATINGS:
        raise ValueError(f"rating must be one of {RATINGS}, not {rating!r}")
    append(
        {
            "event": "rating",
            "schema": SCHEMA,
            "timestamp": summarize.now_iso(),
            "id": record_id,
            "rating": rating,
        },
        path,
    )


def count(path: Path | None = None) -> int:
    """How many examples are on file. Rating lines are not examples."""
    path = corpus_path() if path is None else path
    if not path.exists():
        return 0
    total = 0
    for line in path.read_text("utf-8").splitlines():
        if not line.strip():
            continue
        try:
            if json.loads(line).get("event") == "corpus":
                total += 1
        except json.JSONDecodeError:
            # A half-written last line loses that record, not the file.
            continue
    return total


def purge(path: Path | None = None) -> bool:
    """Delete the corpus. True when there was one to delete."""
    path = corpus_path() if path is None else path
    if not path.exists():
        return False
    path.unlink()
    return True

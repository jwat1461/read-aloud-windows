"""Adaptive pace: how fast to read each chunk, and where to breathe inside it.

A good reader slows down for a rare word the first time it appears, for
numbers and acronyms, and for long sentences stacked with clauses, and speeds
through plain prose. This module scores a chunk for that and turns the score
into SSML for the SAPI server. It never re-chunks: it is handed the pieces the
chunker already made and paces each one.

Measured facts about System.Speech this is built on (the spike, Zira and David):

* `<prosody rate>` is not continuous. SAPI rounds it to a whole Rate step,
  step = round(10 * log3(multiplier)), added to the synthesizer's own Rate.
  So a multiplier becomes a step, and the step is sent as 3^(step/10), which
  lands exactly on it at every base rate tested.
* A `<break>` is stretched or squeezed by the effective rate, and every break
  carries ~55 ms of its own. `_request_ms()` undoes both, so a pause in the
  settings means what is heard.
* Breaks under ~75 ms are indistinguishable from each other, hence the floor.

Everything here is deterministic. The only state is `seen_terms`, which the
caller owns and resets per read.
"""

from __future__ import annotations

import math
import re
import statistics
import threading
import time
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from xml.sax.saxutils import escape

FREQ_PATH = Path(__file__).with_name("word_freq_en.txt")

# Speaking speed at each SAPI Rate, relative to Rate 0, measured on Zira (David
# agrees within 2% from -10 to +6). Used to pick steps and to correct breaks.
SAPI_SPEED = {
    -10: 0.333, -9: 0.377, -8: 0.421, -7: 0.470, -6: 0.525, -5: 0.587,
    -4: 0.659, -3: 0.735, -2: 0.829, -1: 0.927, 0: 1.000, 1: 1.165,
    2: 1.300, 3: 1.457, 4: 1.604, 5: 1.788, 6: 1.985, 7: 2.122,
    8: 2.302, 9: 2.431, 10: 2.495,
}
BREAK_OVERHEAD_MS = 55
MIN_PAUSE_MS = 75
# A step may sit this far outside the clamp, because the steps are SAPI's and
# the bounds are round numbers: at base 3 the -2 step is 0.7996x, not 0.80x.
STEP_TOLERANCE = 0.01
# Densities are per word, but never per fewer than this many: one rare word
# in a three-word fragment is not a chunk a third made of rare words.
DENSITY_FLOOR = 10

# The server wraps every body in this, with the current voice's culture, so a
# SpeakProgress position minus len(speak_open(lang)) is a body offset.
SPEAK_OPEN = "<speak version='1.0' xmlns='http://www.w3.org/2001/10/synthesis' xml:lang='{lang}'>"

UNKNOWN_ZIPF = 1.0
_TOKEN = re.compile(r"\S+")
_EDGE = "\"'“”‘’()[]{}<>«»,.;:!?…—–-*"
_WORD = re.compile(r"[A-Za-z]+(?:['’][A-Za-z]+)*(?:-[A-Za-z]+(?:['’][A-Za-z]+)*)*")
_ACRONYM = re.compile(r"[A-Z]{2,}s?")
_NUMBER = re.compile(r"[-+−±]?[$€£]?\d[\d,.:/]*(?:%|st|nd|rd|th|s)?")
_CODE = re.compile(
    r"https?://|www\.|[_{}\[\]]|::|->|=>|\w\(|"
    r"[a-z][a-z0-9]*[A-Z]\w*|"            # camelCase
    r"[A-Za-z_]\w*\.[A-Za-z_]\w*"          # dotted.name
)
_NOT_CODE = {"e.g", "i.e", "etc", "vs", "a.m", "p.m", "u.s"}
_SYMBOLS = set("=+<>±×÷^~|\\@#&*≤≥≠≈∑∏√∞∫∂∆∇µμσπθλαβγδεΣΠΩ°§%‰′″")
_PAUSING = set(",;:.!?")
_CLAUSE = re.compile(r"[,;:](?=\s)")
_SENTENCE_END = tuple(".!?…:")


# ------------------------------------------------------------------ terms

def normalize_term(token: str) -> str:
    """The key a term is remembered under for first-vs-repeat.

    The rule: lowercase; strip surrounding punctuation and quotes; then fold a
    simple plural onto its singular --
      "-ies" -> "-y"                     (studies -> study; words over 4 letters)
      "-sses/-xes/-zes/-ches/-shes" -> drop "es"   (classes -> class, boxes -> box)
      "-s" -> drop it, unless the word ends "ss", "us" or "is", or is 3 letters
                                         (means -> mean; class, bonus, basis, gas kept)
    Irregular plurals (analyses, data, criteria) are left alone on purpose.
    """
    term = token.strip(_EDGE).lower().replace("’", "'")
    if term.endswith("'s"):
        term = term[:-2]
    if len(term) > 4 and term.endswith("ies"):
        return term[:-3] + "y"
    for tail in ("sses", "xes", "zes", "ches", "shes"):
        if term.endswith(tail):
            return term[:-2]
    if len(term) > 3 and term.endswith("s") and not term.endswith(("ss", "us", "is")):
        return term[:-1]
    return term


@lru_cache(maxsize=1)
def frequencies(path: Path = FREQ_PATH) -> dict[str, float]:
    table: dict[str, float] = {}
    try:
        lines = path.read_text("utf-8").splitlines()
    except OSError:
        return table
    for line in lines:
        if line and not line.startswith("#"):
            word, _tab, zipf = line.partition("\t")
            table[word] = float(zipf)
    return table


def zipf(term: str, table: dict[str, float] | None = None) -> float:
    """Zipf frequency of a word, via its singular when the plural is missing.

    Hyphenated words take their rarest part of two letters or more, so
    "z-score" is as common as "score" and "heteroscedasticity-robust" is rare.
    """
    table = frequencies() if table is None else table
    parts = [p for p in term.lower().replace("’", "'").split("-") if len(p) > 1] or [term.lower()]
    best = []
    for part in parts:
        best.append(max(table.get(part, UNKNOWN_ZIPF),
                        table.get(normalize_term(part), UNKNOWN_ZIPF)))
    return min(best)


def classify(core: str) -> str | None:
    """What kind of token this is: word, number, acronym, symbol, code, or None."""
    if not core:
        return None
    if core.lower().rstrip(".") in _NOT_CODE:
        return "word"
    if _CODE.search(core):
        return "code"
    if any(ch.isdigit() for ch in core) and _NUMBER.fullmatch(core):
        return "number"
    if any(ch.isdigit() for ch in core):
        return "code"  # "x2", "B12", "sha256" -- mixed letters and digits
    if _ACRONYM.fullmatch(core):
        return "acronym"
    if any(ch in _SYMBOLS for ch in core):
        return "symbol"
    if any(ch.isalpha() and not ch.isascii() for ch in core) and not _WORD.fullmatch(core):
        return "symbol"
    if _WORD.fullmatch(core):
        return "word"
    return None


# ------------------------------------------------------------------ scoring

@dataclass(frozen=True)
class Features:
    words: int = 0
    rare_first: int = 0
    rare_repeat: int = 0
    rarity: float = 0.0     # summed zipf shortfall of first-seen rare terms, per word
    tokens: int = 0         # numbers + acronyms + symbols + code
    has_numbers: bool = False
    clauses: int = 0


@dataclass(frozen=True)
class Pace:
    multiplier: float                   # after the clamp
    raw: float                          # before it
    clamped: str | None                 # "low", "high" or None
    breaks: tuple[tuple[int, int], ...] = ()   # (offset into text, heard ms)
    pause_before_ms: int = 0
    features: Features = field(default_factory=Features)


def score_chunk(
    text: str,
    seen_terms: set[str],
    config: dict | None = None,
    boundary: str | None = None,
    table: dict[str, float] | None = None,
) -> Pace:
    """Score one chunk. Adds its first-seen rare terms to `seen_terms`.

    All signals are summed in log space and exponentiated once, then clamped,
    so two moderate signals make a moderate slowdown rather than each one
    independently pinning the rate to a bound:

        log m = bias - sum(weight_i * min(1, signal_i / saturation_i))

    `boundary` is "paragraph" or "heading" when one sits right before this chunk.
    """
    import settings  # the defaults live with the rest of the settings

    cfg = settings.ADAPTIVE_PACE_DEFAULTS if config is None else config
    w = cfg["weights"]
    pauses = cfg["pauses_ms"]
    table = frequencies() if table is None else table

    matches = list(_TOKEN.finditer(text))
    words = 0
    tokens = 0
    has_numbers = False
    shortfall = 0.0
    rare_first = rare_repeat = 0
    token_ends: list[int] = []
    # A heading in capitals would be all acronyms otherwise.
    shouting = sum(1 for m in matches if _ACRONYM.fullmatch(m.group().strip(_EDGE))) > len(matches) / 2

    for m in matches:
        raw = m.group()
        lead = len(raw) - len(raw.lstrip(_EDGE))
        core = raw.strip(_EDGE)
        # "0.05." keeps its decimal point; only a trailing sentence stop goes.
        kind = classify(core)
        if kind is None:
            continue
        words += 1
        if kind == "acronym" and shouting:
            kind = "word"
        if kind == "word":
            z = zipf(core, table)
            if z < cfg["rare_zipf"]:
                term = normalize_term(core)
                if term in seen_terms:
                    rare_repeat += 1
                else:
                    seen_terms.add(term)
                    rare_first += 1
                    shortfall += cfg["rare_zipf"] - z
            continue
        tokens += 1
        has_numbers = has_numbers or kind == "number"
        token_ends.append(m.start() + lead + len(core))

    # A semicolon in "33; 42; 49" separates list items, not clauses.
    clause_marks = [m.end() for m in _CLAUSE.finditer(text)
                    if not (m.start() > 0 and text[m.start() - 1].isdigit())]
    words = max(words, 1)
    features = Features(
        words=words,
        rare_first=rare_first,
        rare_repeat=rare_repeat,
        rarity=shortfall / max(words, DENSITY_FLOOR),
        tokens=tokens,
        has_numbers=has_numbers,
        clauses=len(clause_marks),
    )

    # Each signal is scaled to 0..1 and capped there, so a weight reads as
    # "the most this signal alone can slow the rate, in log space", and a
    # three-word chunk or a list of forty numbers cannot run away with it.
    sat = cfg["saturation"]
    long_words = cfg["long_sentence_words"]
    signals = {
        "rarity": features.rarity / sat["rarity"],
        "tokens": tokens / max(words, DENSITY_FLOOR) / sat["tokens"],
        "length": max(0, words - long_words) / long_words / sat["length"],
        "clauses": features.clauses / sat["clauses"],
    }
    log_m = w["bias"] - sum(w[k] * min(1.0, v) for k, v in signals.items())
    raw_m = math.exp(log_m)
    lo, hi = cfg["min_multiplier"], cfg["max_multiplier"]
    clamped = "low" if raw_m < lo else "high" if raw_m > hi else None
    multiplier = min(hi, max(lo, raw_m))

    breaks: dict[int, int] = {}
    end = len(text.rstrip())
    for at in token_ends:
        # Punctuation already makes SAPI pause, and the end of the chunk is
        # an utterance boundary: a break there would only stack on top.
        if at >= end or (at < len(text) and text[at] in _PAUSING):
            continue
        breaks[at] = max(breaks.get(at, 0), pauses["token"])
    if words > long_words:
        clause_ms = pauses["clause"] + round(cfg["clause_ms_per_word"] * (words - long_words))
        for at in clause_marks:
            if at < end:
                breaks[at] = max(breaks.get(at, 0), clause_ms)

    before = pauses.get(boundary, 0) if boundary else 0
    return Pace(
        multiplier=multiplier,
        raw=raw_m,
        clamped=clamped,
        breaks=tuple(sorted(breaks.items())),
        pause_before_ms=before,
        features=features,
    )


def _between_digits(text: str, i: int) -> bool:
    return 0 < i < len(text) - 1 and text[i - 1].isdigit() and text[i + 1].isdigit()


def boundaries(source: str, spans: list[tuple[int, int]]) -> list[str | None]:
    """What sits before each chunk: None, "paragraph", or "heading".

    A blank line before a chunk is a paragraph break. When the chunk before
    that blank line has no closing punctuation and is short, it was a heading.
    """
    out: list[str | None] = [None] * len(spans)
    for i in range(1, len(spans)):
        prev_start, prev_end = spans[i - 1]
        gap = source[prev_end:spans[i][0]]
        if gap.count("\n") < 2:
            continue
        prev = source[prev_start:prev_end].strip()
        heading = not prev.endswith(_SENTENCE_END) and len(prev.split()) <= 12
        out[i] = "heading" if heading else "paragraph"
    return out


# ------------------------------------------------------------------ rendering

def choose_step(multiplier: float, base_rate: int, lo: float, hi: float) -> int:
    """The SAPI step nearest the multiplier, in log space, inside the bounds."""
    base = max(-10, min(10, int(base_rate)))
    best, best_dist = 0, math.inf
    for rate in range(-10, 11):
        ratio = SAPI_SPEED[rate] / SAPI_SPEED[base]
        if not lo - STEP_TOLERANCE <= ratio <= hi + STEP_TOLERANCE:
            continue
        dist = abs(math.log(ratio) - math.log(multiplier))
        if dist < best_dist:
            best, best_dist = rate - base, dist
    return best


def _request_ms(heard_ms: int, effective_rate: int) -> int:
    return max(0, round((heard_ms - BREAK_OVERHEAD_MS) * SAPI_SPEED[effective_rate]))


@dataclass(frozen=True)
class Rendered:
    body: str              # SSML content for inside <speak>
    step: int
    # For every character of `body`, the index in the source chunk it came
    # from, or -1 for tags and for the cue or trailer.
    offsets: tuple[int, ...]
    # (SpeakProgress position, source index) for every source character, in
    # SAPI's own counting -- see SsmlBody.
    progress: tuple[tuple[int, int], ...] = ()

    def source_offset(self, progress_pos: int) -> int:
        """Where a SpeakProgress CharacterPosition, minus the length of the
        <speak> opener, lands in the source chunk: the first source character
        at or after it, or -1 past the end."""
        for pos, src in self.progress:
            if pos >= progress_pos:
                return src
        return -1


class SsmlBody:
    """Builds an SSML body and, alongside it, the maps back to the source.

    SpeakProgress positions are not plain string offsets (measured on Zira and
    David). A tag counts at its full length. Inside a run of text between two
    tags, positions count *decoded* characters -- "&amp;" is one -- and the
    next run starts again at its raw offset in the string. So in
    "aa &amp; bb" SAPI reports "bb" at 5, not 9, and a word after the next tag
    is back in step with the string.

    Tags go in through tag(), text that is not from the source (a cue, a
    trailer) through text(), source characters through source(). That is the
    whole of the bookkeeping, so any SSML built this way -- breaks, a prosody
    change mid-sentence, a cue -- maps correctly.
    """

    def __init__(self, text: str) -> None:
        self._source = text
        self._parts: list[str] = []
        self._offsets: list[int] = []
        self._progress: list[tuple[int, int]] = []
        self._raw = 0           # length of the body so far
        self._run_start = 0     # raw offset where the current text run began
        self._run_decoded = 0   # decoded characters in it so far

    def tag(self, s: str) -> None:
        self._parts.append(s)
        self._offsets.extend([-1] * len(s))
        self._raw += len(s)
        self._run_start, self._run_decoded = self._raw, 0

    def _char(self, ch: str, src: int) -> None:
        out = escape(ch, {'"': "&quot;"})
        self._parts.append(out)
        self._offsets.extend([src] * len(out))
        if src >= 0:
            self._progress.append((self._run_start + self._run_decoded, src))
        self._raw += len(out)
        self._run_decoded += 1

    def text(self, s: str) -> None:
        for ch in s:
            self._char(ch, -1)

    def source(self, i: int) -> None:
        self._char(self._source[i], i)

    def build(self, step: int = 0) -> Rendered:
        return Rendered(body="".join(self._parts), step=step,
                        offsets=tuple(self._offsets), progress=tuple(self._progress))


def prosody_open(step: int) -> str:
    return f"<prosody rate='{(3 ** (step / 10) - 1) * 100:+.1f}%'>"


def break_tag(heard_ms: int, effective_rate: int) -> str:
    return f"<break time='{_request_ms(heard_ms, effective_rate)}ms'/>"


def render(text: str, pace: Pace, base_rate: int, config: dict,
           prefix: str = "", suffix: str = "") -> Rendered:
    """Chunk plus pace -> SSML body, with the map back to the chunk.

    The rate is per chunk, one prosody around all of it: SAPI puts a full
    sentence-end pause between separate utterances, so a rate change is only
    free where there is already a boundary, and inside one prosody there is
    nothing to switch.
    """
    step = choose_step(pace.multiplier, base_rate, config["min_multiplier"], config["max_multiplier"])
    effective = max(-10, min(10, int(base_rate) + step))
    b = SsmlBody(text)
    if pace.pause_before_ms:
        b.tag(break_tag(pace.pause_before_ms, effective))
    if step:
        b.tag(prosody_open(step))
    if prefix:
        b.text(prefix + " ")
    breaks = dict(pace.breaks)
    for i in range(len(text)):
        if i in breaks:
            b.tag(break_tag(breaks[i], effective))
        b.source(i)
    if suffix:
        b.text(" " + suffix)
    if step:
        b.tag("</prosody>")
    return b.build(step)


# ------------------------------------------------------------------ per read

def buckets(pace: Pace) -> dict:
    """The coarse, text-free description of a chunk the feedback log carries."""
    f = pace.features
    rarity = "none" if f.rare_first == 0 else "low" if f.rarity < 0.1 else "high"
    length = "short" if f.words <= 12 else "medium" if f.words <= 25 else "long"
    return {
        "rarity_bucket": rarity,
        "has_numbers": f.has_numbers,
        "length_bucket": length,
        "multiplier": round(pace.multiplier, 3),
    }


class Pacer:
    """Paces one read. Scores in the background so nothing waits on it.

    The first chunk is always handed back plain, at the base rate, so the
    first word is never behind the scorer; the thread starts as it is spoken.
    A later chunk whose score is not ready yet is also read plain, and counted.
    """

    def __init__(self, pieces: list[str], bounds: list[str | None], config: dict,
                 table: dict[str, float] | None = None) -> None:
        self.pieces = list(pieces)
        self.bounds = list(bounds)
        self.config = config
        self.scores: list[Pace | None] = [None] * len(self.pieces)
        self.times_ms: list[float] = []
        self.steps: dict[int, int] = {}
        self.late = 0
        self._table = table
        self._thread: threading.Thread | None = None

    def matches(self, pieces: list[str]) -> bool:
        return list(pieces) == self.pieces

    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(target=self._score_all, daemon=True)
            self._thread.start()

    def _score_all(self) -> None:
        table = frequencies() if self._table is None else self._table
        seen: set[str] = set()
        for i, piece in enumerate(self.pieces):
            t0 = time.perf_counter()
            pace = score_chunk(piece, seen, self.config, self.bounds[i], table)
            self.times_ms.append((time.perf_counter() - t0) * 1000)
            self.scores[i] = pace

    def join(self, timeout: float | None = None) -> None:
        if self._thread is not None:
            self._thread.join(timeout)

    def utterance(self, index: int, base_rate: int, prefix: str = "",
                  suffix: str = "") -> tuple[str, Rendered | None]:
        """("ssml", rendered) when paced, ("text", None) when it goes out plain."""
        if self._thread is None:
            self.start()
            return "text", None
        pace = self.scores[index] if 0 <= index < len(self.scores) else None
        if pace is None:
            self.late += 1
            return "text", None
        rendered = render(self.pieces[index], pace, base_rate, self.config, prefix, suffix)
        self.steps[index] = rendered.step
        return "ssml", rendered

    def summary(self) -> dict:
        """The per-read log row's numbers. Counts and timings only."""
        done = [p for p in self.scores if p is not None]
        mults = [p.multiplier for p in done]
        times = list(self.times_ms)
        return {
            "chunks": len(self.pieces),
            "scored": len(done),
            "late": self.late,
            "clamp_low": sum(1 for p in done if p.clamped == "low"),
            "clamp_high": sum(1 for p in done if p.clamped == "high"),
            "multiplier_median": round(statistics.median(mults), 3) if mults else None,
            "multiplier_min": round(min(mults), 3) if mults else None,
            "multiplier_max": round(max(mults), 3) if mults else None,
            "steps": {str(k): v for k, v in sorted(_count(self.steps.values()).items())},
            "score_ms_median": round(statistics.median(times), 3) if times else None,
            "score_ms_max": round(max(times), 3) if times else None,
        }


def _count(values) -> dict[int, int]:
    out: dict[int, int] = {}
    for v in values:
        out[v] = out.get(v, 0) + 1
    return out


def for_read(source: str, pieces: list[tuple[int, int, str]], config: dict) -> Pacer:
    """A pacer for a reading plan's pieces, whose spans index into `source`."""
    spans = [(s, e) for s, e, _p in pieces]
    return Pacer([p for _s, _e, p in pieces], boundaries(source, spans), config)


# ------------------------------------------------------------------ logging
# Two events, both text-free by construction: every value is a number, a bool,
# or one of the enumerated strings below. LogHygiene in test_summary holds
# them to that.

ACTIONS = ("next", "previous", "next_queued")
SOURCES = ("app", "hotkey")


def read_record(pacer: Pacer, source: str) -> dict:
    import summarize

    return {"timestamp": summarize.now_iso(), "event": "pace_read",
            "source": source, **pacer.summary()}


def feedback_record(pacer: Pacer, index: int, action: str, source: str) -> dict | None:
    """A seek or skip press, described by the chunk it was pressed on."""
    import summarize

    if not 0 <= index < len(pacer.scores) or pacer.scores[index] is None:
        return None
    pace = pacer.scores[index]
    return {
        "timestamp": summarize.now_iso(),
        "event": "pace_feedback",
        "source": source,
        "action": action,
        **buckets(pace),
        # What was actually heard: a chunk read plain went out at step 0.
        "paced": index in pacer.steps,
        "step": pacer.steps.get(index, 0),
    }


def log(record: dict | None, path) -> None:
    if record is not None:
        import summarize

        summarize.log_run(record, path)

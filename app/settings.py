"""Shared preferences for the desktop app and the OS-wide reader.

Both processes read and write the same file, so changing the voice or speed in
one is picked up by the other the next time it loads.
"""

from __future__ import annotations

import json
import math
import os
import sys
from pathlib import Path

# The only host the local-model tier may ever talk to. Not a default: a rule.
LOCAL_HOST = "127.0.0.1"
SUMMARY_ENGINES = ("extractive", "ollama")
VOICE_MODES = ("off", "hotkey", "always")

# Anything rejected while loading, so the app can show it rather than the user
# wondering why a hand-edited file did nothing.
warnings: list[str] = []

# How long a summary is allowed to be, and when one is worth making at all.
# This is the only place the budget lives: summary_rules.json carries scoring
# weights and nothing else, so "how it ranks" and "how much it keeps" cannot
# drift apart in two files. Both the brief hotkey and the auto-read queue read
# these, because one budget in one place was the point.
BRIEF_DEFAULTS: dict = {
    "ratio": 0.2,
    "min_sentences": 3,
    "max_sentences": 12,
    "min_chars": 400,
}

# Adaptive pace: an experiment, off by default. The multiplier bounds are
# around the speed setting, which stays the anchor. 0.80 is the real floor at
# the usual base rate: SAPI's next step down is 0.69x. Pauses are what is
# heard, in milliseconds; SAPI cannot tell apart anything under 75.
ADAPTIVE_PACE_DEFAULTS: dict = {
    "enabled": False,
    "min_multiplier": 0.80,
    "max_multiplier": 1.25,
    "rare_zipf": 3.2,
    "long_sentence_words": 20,
    "clause_ms_per_word": 5.0,
    # Log-space. bias is the lift plain prose gets; each other weight is the
    # most that one signal can slow the rate once it saturates.
    "weights": {
        "bias": 0.12,
        "rarity": 0.30,
        "tokens": 0.22,
        "length": 0.15,
        "clauses": 0.09,
    },
    # Where each signal saturates: rare-word zipf shortfall per word, special
    # tokens per word, words past long_sentence_words as a fraction of it, and
    # a count of commas, semicolons and colons.
    "saturation": {
        "rarity": 0.25,
        "tokens": 0.30,
        "length": 1.0,
        "clauses": 4.0,
    },
    "pauses_ms": {
        "token": 120,
        "clause": 120,
        "paragraph": 450,
        "heading": 650,
    },
}
MIN_PAUSE_MS = 75

DEFAULTS: dict = {
    "voice": "",
    "rate": 0,
    "volume": 100,
    "auto_read_clipboard": False,
    "auto_read_max_chars": 20000,
    "summary_mode": False,
    "summary_engine": "extractive",
    "summary_model": "llama3.2",
    "summary_host": LOCAL_HOST,
    "log_sentence_text": False,
    "voice_mode": "off",
    "voice_debug": False,  # also log what was heard with the talk key
    "chat_model": "llama3.1:8b",
    "memory_folder": str(Path.home() / "WatsonMemory"),  # "" turns memory off
    # Words and names of your own that are hidden from Claude, whatever their case.
    "private_terms": [],
    # A stuck background job may ask Claude for help (through the scrubber).
    "escalation_enabled": False,
    "escalation_per_task": 1,
    "escalation_per_day": 20,
    "brief": BRIEF_DEFAULTS,
    "adaptive_pace": ADAPTIVE_PACE_DEFAULTS,
}

SETTINGS_PATH = (
    Path(os.environ.get("APPDATA") or Path.home()) / "ReadAloud" / "settings.json"
)


def _reject(message: str) -> None:
    warnings.append(message)
    print(f"ReadAloud settings: {message}", file=sys.stderr)


def _brief(stored: object) -> dict:
    """The budget section, coerced a key at a time.

    A hand-edited file gets to be wrong about one key without losing the other
    three, and every rejection says so out loud rather than silently reverting.
    """
    values = dict(BRIEF_DEFAULTS)
    if stored is None:
        return values
    if not isinstance(stored, dict):
        _reject(f"brief section is {type(stored).__name__}, not an object; "
                f"using defaults")
        return values

    for key in BRIEF_DEFAULTS:
        if key not in stored:
            continue
        raw = stored[key]
        try:
            if key == "ratio":
                number = float(raw)
                if not 0.0 < number <= 1.0:
                    raise ValueError("ratio must be above 0 and at most 1")
            else:
                number = int(raw)
                floor = 0 if key == "min_chars" else 1
                if number < floor:
                    raise ValueError(f"{key} must be at least {floor}")
        except (TypeError, ValueError) as problem:
            _reject(f"brief.{key} {raw!r} rejected ({problem}); "
                    f"using {BRIEF_DEFAULTS[key]!r}")
            continue
        values[key] = number

    # An inverted pair would make target_count() clamp to nonsense, and the
    # user meant one of the two. Trust the floor and lift the ceiling to match.
    if values["max_sentences"] < values["min_sentences"]:
        _reject(f"brief.max_sentences {values['max_sentences']} is below "
                f"min_sentences {values['min_sentences']}; raising it to match")
        values["max_sentences"] = values["min_sentences"]
    return values


def _number(section: str, key: str, raw: object, default, check, why: str):
    """One adaptive_pace value, coerced, or the default with a warning."""
    try:
        if isinstance(raw, bool):
            raise ValueError("not a number")
        number = int(raw) if isinstance(default, int) else float(raw)
        if not math.isfinite(number):
            raise ValueError("not finite")
        if not check(number):
            raise ValueError(why)
    except (TypeError, ValueError) as problem:
        _reject(f"{section}{key} {raw!r} rejected ({problem}); using {default!r}")
        return default
    return number


def _adaptive_pace(stored: object) -> dict:
    """The adaptive pace section, a key at a time, like the brief budget.

    A missing section is the defaults. A pause under 75 ms is rejected rather
    than clamped: SAPI would not honour it, and a silently different number
    would make tuning a guessing game.
    """
    d = ADAPTIVE_PACE_DEFAULTS
    values = {**d, "weights": dict(d["weights"]), "saturation": dict(d["saturation"]),
              "pauses_ms": dict(d["pauses_ms"])}
    if stored is None:
        return values
    if not isinstance(stored, dict):
        _reject(f"adaptive_pace section is {type(stored).__name__}, not an "
                f"object; using defaults")
        return values

    if "enabled" in stored:
        values["enabled"] = bool(stored["enabled"])
    top = {
        "min_multiplier": (lambda x: 0.0 < x <= 1.0, "must be above 0 and at most 1"),
        "max_multiplier": (lambda x: 1.0 <= x <= 4.0, "must be from 1 to 4"),
        "rare_zipf": (lambda x: 0.0 <= x <= 8.0, "must be from 0 to 8"),
        "long_sentence_words": (lambda x: x >= 1, "must be at least 1"),
        "clause_ms_per_word": (lambda x: 0.0 <= x <= 100.0, "must be from 0 to 100"),
    }
    for key, (check, why) in top.items():
        if key in stored:
            values[key] = _number("adaptive_pace.", key, stored[key], d[key], check, why)

    for section, check, why in (
        ("weights", lambda x: -10.0 <= x <= 10.0, "must be from -10 to 10"),
        ("saturation", lambda x: 0.0 < x <= 1000.0, "must be above 0"),
        ("pauses_ms", lambda x: MIN_PAUSE_MS <= x <= 5000,
         f"must be from {MIN_PAUSE_MS} to 5000 ms; SAPI cannot render a shorter pause"),
    ):
        given = stored.get(section)
        if given is None:
            continue
        if not isinstance(given, dict):
            _reject(f"adaptive_pace.{section} is {type(given).__name__}, not an "
                    f"object; using defaults")
            continue
        for key in d[section]:
            if key in given:
                values[section][key] = _number(f"adaptive_pace.{section}.", key,
                                               given[key], d[section][key], check, why)
    return values


def load() -> dict:
    warnings.clear()
    values = dict(DEFAULTS)
    values["brief"] = dict(BRIEF_DEFAULTS)
    values["adaptive_pace"] = _adaptive_pace(None)
    try:
        stored = json.loads(SETTINGS_PATH.read_text("utf-8"))
    except (OSError, ValueError):
        return values
    if isinstance(stored, dict):
        values.update({k: stored[k] for k in DEFAULTS if k in stored})
    values["brief"] = _brief(stored.get("brief") if isinstance(stored, dict) else None)
    values["adaptive_pace"] = _adaptive_pace(
        stored.get("adaptive_pace") if isinstance(stored, dict) else None
    )
    # Hand-edited files are a fact of life; coerce rather than trust.
    values["auto_read_clipboard"] = bool(values["auto_read_clipboard"])
    values["summary_mode"] = bool(values["summary_mode"])
    values["log_sentence_text"] = bool(values["log_sentence_text"])

    if values["voice_mode"] not in VOICE_MODES:
        _reject(f"voice_mode {values['voice_mode']!r} is not one of "
                f"{VOICE_MODES}; using 'off'")
        values["voice_mode"] = "off"

    if not isinstance(values["private_terms"], list):
        _reject("private_terms must be a list of words or phrases; using none")
        values["private_terms"] = []
    values["private_terms"] = [term.strip() for term in values["private_terms"]
                               if isinstance(term, str) and term.strip()]

    values["escalation_enabled"] = values["escalation_enabled"] is True
    for key in ("escalation_per_task", "escalation_per_day"):
        limit = values[key]
        if not isinstance(limit, int) or isinstance(limit, bool) or limit < 1:
            _reject(f"{key} must be a whole number above zero; using {DEFAULTS[key]}")
            values[key] = DEFAULTS[key]

    if values["summary_engine"] not in SUMMARY_ENGINES:
        _reject(f"summary_engine {values['summary_engine']!r} is not one of "
                f"{SUMMARY_ENGINES}; using 'extractive'")
        values["summary_engine"] = "extractive"

    # The promise is no network calls. A configurable host would quietly turn
    # this into one, so the setting exists only to be checked.
    if values["summary_host"] != LOCAL_HOST:
        _reject(f"summary_host {values['summary_host']!r} rejected: the local "
                f"model tier only ever talks to {LOCAL_HOST}")
        values["summary_host"] = LOCAL_HOST

    values["summary_model"] = str(values["summary_model"]) or DEFAULTS["summary_model"]
    try:
        values["auto_read_max_chars"] = max(1, int(values["auto_read_max_chars"]))
    except (TypeError, ValueError):
        values["auto_read_max_chars"] = DEFAULTS["auto_read_max_chars"]
    return values


def save(values: dict) -> None:
    try:
        SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        SETTINGS_PATH.write_text(json.dumps(values, indent=2), "utf-8")
    except OSError:
        pass  # a read-only profile is not worth crashing over

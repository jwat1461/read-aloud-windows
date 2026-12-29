"""What a transcribed phrase means, including the wordings the user has taught."""

from __future__ import annotations

import json
import re
from pathlib import Path

import settings

LEARNED_PATH = settings.SETTINGS_PATH.with_name("voice_commands.json")

# command -> (menu label, wordings)
COMMANDS: dict[str, tuple[str, tuple[str, ...]]] = {
    "page": ("Read the page", ("read the page", "read this page", "read page",
                               "read whats on the page", "read what is on the page",
                               "read what on the page")),
    "selection": ("Read the selection", ("read this", "read that", "read selection",
                                         "read the selection")),
    "stop": ("Stop", ("stop", "stop reading")),
    "pause": ("Pause", ("pause", "pause reading", "paws")),
    "resume": ("Resume", ("resume", "continue", "keep going")),
    "next": ("Next", ("next", "skip")),
    "new": ("New chat", ("new chat", "new conversation", "start over")),
}
_WAKE = re.compile(r"\b(?:hey|hay|a) watson\b")
# "Claude" comes back from speech recognition as any of these.
_ASK = r"(?:ask|tell)\W+(?:claude|claud|clod|cloud|clawed)\b\W*"
_ASK_WAKE = re.compile(r"\b(?:hey|hay|a)\W+watson\b\W*" + _ASK, re.IGNORECASE)
_ASK_DIRECT = re.compile(r"^\W*" + _ASK, re.IGNORECASE)
_MAX_TAUGHT_WORDS = 8
_WAKE_HEARD = re.compile(r"\b(?:hey|hay|a)\W+watson\b\W*", re.IGNORECASE)
_PRIVATE = re.compile(
    r"^(?:(?:um+|uh+|er+|okay|ok|so|well|please|hey|and|now)\W+){0,3}"
    r"(?:(?:ask|use)\W+(?:the\W+)?local(?:\W+model)?|keep\W+(?:this|it|that)\W+local|"
    r"locally|local|privately)\b(?=\W|$)(?!\W+(?:news|weather|time|plumber|restaurants?|"
    r"stores?|shops?|businesse?s?|events?|area|government|library|radio|tv|paper)\b)\W*",
    re.IGNORECASE)
_MIN_FREE_WORDS = 3  # fewer is more likely a misheard command than a request


def normalize(text: str) -> str:
    text = text.lower().replace("'", "").replace("\u2019", "")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text).split())


def match(heard: str, learned: dict[str, str], needs_wake: bool) -> str | None:
    said = normalize(heard)
    if said in learned:
        return learned[said]
    wake = _WAKE.search(said)
    if wake:
        said = said[wake.end():].strip()
    elif needs_wake:
        return None
    said = said.removesuffix(" please")
    if said in learned:
        return learned[said]
    # Stop and pause win even with words after them: while something is being
    # read, the mic hears the reading run on behind the command.
    if wake and said.split()[:1] in (["stop"], ["pause"], ["paws"]):
        return "stop" if said.startswith("stop") else "pause"
    for command, (_label, wordings) in COMMANDS.items():
        if said in wordings:
            return command
    return None


def question(heard: str, needs_wake: bool) -> str | None:
    """What to put to Claude, in the words as heard; None when this was not
    an "ask Claude". An empty string is an ask with nothing after it."""
    found = _ASK_WAKE.search(heard)
    if found is None and not needs_wake:
        found = _ASK_DIRECT.search(heard)
    return None if found is None else heard[found.end():].strip()


def _after_wake(heard: str, needs_wake: bool) -> str | None:
    wake = _WAKE_HEARD.search(heard)
    if wake is None:
        return None if needs_wake else heard.strip()
    return heard[wake.end():].strip()


def private_question(heard: str, needs_wake: bool) -> str | None:
    """"local, ..." goes to this computer's model and nowhere else."""
    said = _after_wake(heard, needs_wake)
    found = _PRIVATE.match(said or "")
    return (said[found.end():].strip() or None) if found else None


def free_talk(heard: str, needs_wake: bool) -> str | None:
    """Anything else said to Watson that is long enough to be a request."""
    said = _after_wake(heard, needs_wake)
    if said is None or len(normalize(said).split()) < _MIN_FREE_WORDS:
        return None
    return said


def has_wake(heard: str) -> bool:
    return bool(_WAKE_HEARD.search(heard))


def only_wake(heard: str) -> bool:
    """The name and nothing after it: someone calling, waiting for an answer."""
    return bool(_WAKE.fullmatch(normalize(heard)))


def teachable(heard: str) -> str | None:
    """The form to remember, or None. Short only: a long phrase is somebody's
    conversation, not a command, and is never written down."""
    said = normalize(heard)
    return said if 0 < len(said.split()) <= _MAX_TAUGHT_WORDS else None


def load_learned(path: Path = LEARNED_PATH) -> dict[str, str]:
    try:
        stored = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(stored, dict):
        return {}
    return {k: v for k, v in stored.items() if v in COMMANDS}


def save_learned(learned: dict[str, str], path: Path = LEARNED_PATH) -> None:
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(learned, indent=2), "utf-8")
    except OSError:
        pass

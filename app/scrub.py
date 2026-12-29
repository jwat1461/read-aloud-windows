"""Swap private details for placeholders before text goes to Claude, and put
them back in the reply before it is spoken.

Three layers: patterns (emails, phones, SSNs, cards, accounts, keys, addresses,
VINs, spoken passwords), the user's own list of private terms, and names found
by the model on this computer. The placeholder map lives in memory only: this
module opens no file and logs nothing, and its errors carry no text.

Standard library only: the app runs on the system Python.
"""

from __future__ import annotations

import http.client
import json
import re
import threading
from collections.abc import Callable, Iterable

HOST = "127.0.0.1"  # the only place the name check may ever ask
PORT = 11434
NAME_TIMEOUT = 4.0
ASSISTANTS = {"watson", "claude", "hey watson", "dr watson", "dr. watson", "doctor watson"}

_PLACEHOLDER = re.compile(r"\[([A-Za-z]+(?:_[A-Za-z]+)*_\d+)\]")
# Claude sometimes writes one back without its brackets, or with a space.
_LOOSE_PLACEHOLDER = re.compile(
    r"\[([A-Za-z]+(?:_[A-Za-z]+)*)[_ ](\d{1,4})\]|\b([A-Z]+(?:_[A-Z]+)*)_(\d{1,4})\b")


class ScrubError(RuntimeError):
    """Scrubbing failed. Carries no detail, so no private text can ride along."""


# --- layer 1: patterns -------------------------------------------------------
# Bounded repeats throughout: remembered context can be long, and an open-ended
# run before a fixed word makes a pattern quadratic.

_PRIVATE_KEY = re.compile(
    r"-----BEGIN[^-\n]{0,40}PRIVATE KEY[^-\n]{0,40}-----"
    r"(?:.{0,20000}?-----END[^-\n]{0,60}-----|(?:(?:\s|\\n){1,4}[A-Za-z0-9+/=]{16,}){0,400})",
    re.DOTALL)

_KEY_SHAPES = re.compile(
    r"\bsk-[A-Za-z0-9_-]{16,}"
    r"|\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{30,}"
    r"|\bgithub_pat_[A-Za-z0-9_]{30,}"
    r"|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"
    r"|\bxox[abprs]-[A-Za-z0-9-]{10,}"
    r"|\bAIza[0-9A-Za-z_-]{30,}"
    r"|\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}"
    r"|\b(?:sk|pk|rk)_(?:live|test)_[A-Za-z0-9]{10,}"
    r"|\bglpat-[A-Za-z0-9_-]{16,}")
_KEY_WORDS = re.compile(
    r"(?i)\b(?:key|secret|token|bearer|recovery code|auth(?:orization)? code)\b"
    r"(?:\s{1,3}(is|was)\s{1,3}|\s{0,2}([:=])\s{0,3}|\s{1,2})([A-Za-z0-9_\-./+=]{8,200})")
_KEYBOARD = re.compile(r"(?i)\b(?:ctrl|shift|alt|cmd|win|fn|tab|esc)\b")
_ASSIGNED = re.compile(
    r"(?i)(?<![A-Za-z])(key|secret|token|pwd|passwd|password)\s{0,2}[=:]\s{0,2}"
    r"[\"']?([^\s\"']{4,200})")
_LONG_HEX = re.compile(r"\b[A-Fa-f0-9]{32,}\b")
_LONG_TOKEN = re.compile(r"\b[A-Za-z0-9_-]{40,}\b")

_EMAIL = re.compile(
    r"(?<![A-Za-z0-9._%+-])[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]{1,63}(?:\.[A-Za-z0-9-]{1,63}){1,6}\b")
_SPOKEN_EMAIL = re.compile(
    r"(?i)(?<![\w.+-])(?:([\w+-]{1,40}) )?"
    r"([\w+-]{1,40}(?: (?:dot|underscore|dash|hyphen) [\w+-]{1,40}){0,3})"
    r" at [\w-]{1,40}(?: dot [\w-]{1,40}){0,2} dot "
    r"(?:com|net|org|edu|gov|io|co|us|me|info|biz)\b")
_HALF_SPOKEN_EMAIL = re.compile(
    r"(?i)(?<![\w.+-])([\w.+-]{2,40}) at [\w-]{1,40}(?:\.[\w-]{1,40}){0,2}"
    r"\.(?:com|net|org|edu|gov|io|co|us|me|info|biz)\b")
_NOT_A_MAILBOX = {"shop", "buy", "order", "search", "visit", "go", "browse", "check", "sell",
                  "found", "saw", "see", "available", "listed", "online", "sale", "account",
                  "page", "site", "store", "deals", "prices", "tickets", "apply", "register","to", "is", "me", "at", "email", "address", "was", "a", "the", "and", "or",
                  "it", "its", "it's", "my", "him", "her", "them", "us", "on", "via", "reach",
                  "who", "what", "are", "were", "be", "look", "up", "you", "i", "we", "they",
                  "work", "works", "worked", "job", "one", "that", "this", "someone", "people"}

_UNITS = (r"(?!\s{0,2}(?:dollars|bucks|usd|percent|people|users|times|miles|years|days|items|"
          r"rows|records|bytes|points|views|followers|customers|employees|digits|characters)\b)")

_SSN = re.compile(r"(?<![\d-])\d{3}-\d{2}-\d{4}(?![\d-])")
_SSN_LOOSE = re.compile(r"(?<!\d)(?:\d{3} \d{2} \d{4}|\d{9})(?!\d)" + _UNITS)
_SSN_BEFORE = re.compile(
    r"(?i)\b(?:social(?! media| network| life| studies| science| club| event| skills)|ssn|"
    r"ss number|security number|tax ?payer id|itin)\b")
_SSN_AFTER = re.compile(r"(?i)^\W{0,3}(?:is|was)\s+my\s+(?:social|ssn)\b")

_CARD = re.compile(r"(?<![\d-])(?:\d[ -]?){12,18}\d(?![\d-])|(?<!\d)\d{4}(?:, ?\d{4}){3}(?!\d)")
_CARD_SAID = re.compile(
    r"(?i)\bcard\b[^.\n\d]{0,30}(?<![\d-])((?:\d[ -]?){12,18}\d)(?![\d-])")

_PHONE = re.compile(
    r"(?<![\d-])(?:\+?1[\s.-]?)?(?:\(\d{3}\)\s?|\d{3}[\s.-])\d{3}[\s.-]\d{4}(?![\d-])"
    r"|(?<![\d-])\+1\d{10}(?!\d)")
_PHONE_ABROAD = re.compile(r"(?<![\w+])\+\d{1,3}(?:[ .-]?\(?\d{1,4}\)?){2,6}(?![\d-])")
_PHONE_LOOSE = re.compile(r"(?<![\d-])(?:\d{10}|1\d{10}|\d{3}[ .-]\d{4})(?![\d-])" + _UNITS)
_PHONE_BEFORE = re.compile(
    r"(?i)\b(?:call|calls|called|phone|text|texts|texted|cell|mobile|landline|reach|dial|fax|"
    r"whatsapp|ring|voicemail|"
    r"(?:my|his|her|their|our|your|phone|cell|new|old|work|home|office|contact)\s+number)\b")
_PRICE_BEFORE = re.compile(r"(?i)\b(?:for|between|from|around|about|under|over)\s{1,2}$")
_PHONE_AFTER = re.compile(
    r"(?i)^\W{0,3}(?:in\s+)?(?:(?:is|as|for|was)\s+)?(?:(?:my|his|her|their|our|your|the|a)\s+)?"
    r"(?:(?:new|old|work|home|office)\s+){0,2}(?:cell|mobile|phone|number|landline|fax|contact)\b")

_ACCT_STRONG = r"(?:account|acct|routing|aba|iban|swift|bic)"
_ACCT_BARE = r"(?:account|acct|routing|aba|iban)"
_ACCT_ANY = (rf"(?:{_ACCT_STRONG}|checking|savings|brokerage|member(?:ship)?|policy|loan|"
             r"customer|claim|tax id|ein|license|licence|passport|confirmation)")
_ACCT_VALUE = (r"(?<![\w-])((?:[A-Za-z]{0,4}\d[A-Za-z0-9]{0,30})(?:[ -][A-Za-z0-9]{0,12}\d[A-Za-z0-9]{0,12}){0,8})"
               r"(?![\w-])" + _UNITS)
_ACCOUNT_NUMBER = re.compile(
    rf"\b(?i:{_ACCT_ANY})\b(?i:\s+(?:account|acct))?(?i:\s+(?:number|no\.?|num|id|code)|\s?#)"
    rf"\s{{0,3}}(?i:is|was|:|=|#)?\s{{0,3}}{_ACCT_VALUE}")
_ACCOUNT_BARE = re.compile(
    rf"\b(?i:{_ACCT_BARE})\b\s{{0,3}}(?i:is|was|:|=|#)?\s{{0,3}}"
    r"(?<![\d-])(\d[\d -]{4,40}\d)(?![\d-])" + _UNITS)
_ACCOUNT_LATER = re.compile(
    rf"\b(?i:{_ACCT_ANY})\b[^.\n\d]{{0,40}}?\b(?i:number|id|code)\b[^.\n\d]{{0,20}}?"
    rf"\b(?i:is|was)\s{{1,3}}{_ACCT_VALUE}")
_ROUTING = re.compile(r"(?i)\b(?:routing|aba)\b[^.\n\d]{0,40}(?<!\d)(\d{9})(?!\d)")
_ACCOUNT_TAIL = re.compile(
    r"(?i)\b(?:ending (?:in|with)|ends (?:in|with)|last (?:four|4)(?: digits)?(?: are| is)?)\s{0,3}"
    r"(?<!\d)(\d{4})(?!\d)")
_TAIL_NEAR = re.compile(
    r"(?i)\b(?:card|account|acct|visa|mastercard|amex|debit|credit|checking|savings|number|"
    r"social|ssn)\b")
_IBAN = re.compile(r"\b[A-Z]{2}\d{2}(?:[A-Z0-9]{11,30}|(?: [A-Z0-9]{4}){2,7}(?: [A-Z0-9]{1,3})?)\b")

_SURE_STREET = (r"Street|St|Avenue|Ave|Road|Rd|Boulevard|Blvd|Drive|Dr|Lane|Ln|Terrace|Ter|"
                r"Highway|Hwy|Parkway|Pkwy")
_MAYBE_STREET = r"Court|Ct|Way|Place|Pl|Circle|Cir|Trail|Trl|Square|Sq|Loop|Row|Alley"
_COMPASS = r"(?:North|South|East|West|NE|NW|SE|SW|N|S|E|W)"
_ADDRESS_TAIL = (
    rf"(?:\s+{_COMPASS}\b)?"
    r"(?:,?\s+(?i:apt|apartment|unit|suite|ste|floor|fl|#)\.?\s?#?[A-Za-z0-9-]{1,8})?"
    r"(?:,\s?[A-Z][A-Za-z.]{1,20}(?:\s[A-Z][A-Za-z]{1,20}){0,2},\s?"
    r"(?:[A-Z]{2}|[A-Z][a-z]{2,12}(?: [A-Z][a-z]{2,12})?)\b(?:\s+\d{5}(?:-\d{4})?)?)?")
_ADDRESS = re.compile(
    rf"\b(\d{{1,6}})[A-Za-z]?\s+(?:{_COMPASS}\.?\s+)?"
    r"(?:(?:[A-Z][A-Za-z']{0,24}\.?|\d{1,3}(?:st|nd|rd|th))\s+){1,3}"
    rf"(?:({_SURE_STREET})|{_MAYBE_STREET})\b\.?" + _ADDRESS_TAIL)
_ADDRESS_CUE = (r"(?:address is|address:|live[sd]? at|living at|located at|ship(?:ped)? (?:it )?to|"
                r"deliver(?:ed)? (?:it )?to|mail (?:it )?to|house (?:is )?at|office (?:is )?at|"
                r"meet (?:me )?at|is at|i'm at|i am at|moved to|moving to|"
                r"(?:send|sent|ship|mail|deliver|bring|take)\b[^.\n\d]{0,30}?\bto)")
_NOT_STREET_WORDS = {"percent", "wins", "by", "the", "in", "a", "of", "to", "and", "or", "is",
                     "for", "with", "on", "at", "times", "dollars", "points", "out", "more"}
_ADDRESS_SAID = re.compile(
    rf"(?i)\b{_ADDRESS_CUE}\s{{1,3}}(\d{{1,6}}[a-z]?\s+(?:[\w']{{1,24}}\s+){{1,4}}?"
    rf"(?:{_SURE_STREET}|{_MAYBE_STREET})\b\.?)")
_ADDRESS_NEAR = re.compile(
    r"(?i)\b(?:at|to|address|live[sd]?|located|near|instead of|rather than|not|is|was)\s{0,2}:?\s{0,2}$")
_NOT_ADDRESS_NEAR = re.compile(
    r"(?i)\b(?:top|best|the|what is|what's|where is|where's|who lives at|"
    r"(?:what is|what's|whats) at|starred in|stars in|watch|watching|watched|movie|film|show|"
    r"song|album|book|episode|play|playing|plot of|cast of|ending of|review of)\s{1,2}$")
_YEAR_NEAR = re.compile(r"(?i)\b(?:in|since|of|by|from|during|until|before|after)\s{1,2}$")
_HIGHWAY = re.compile(
    r"\b\d{1,6}\s+(?i:(?:(?:US|State|County|Old)\s+)?(?:Highway|Hwy|Route|Rte|Road|Interstate))"
    rf"\s+\d{{1,4}}[A-Z]?\b(?:\s+{_COMPASS}\b)?")
_PO_BOX = re.compile(r"(?i)\b(?:P\.?\s?O\.?|post office)\s?box\s+\d{1,8}\b")

_VIN = re.compile(r"(?<![A-Za-z0-9])[A-HJ-NPR-Z0-9]{17}(?![A-Za-z0-9])")
_VIN_SAID = re.compile(r"(?i)\bvin\b[^.\n]{0,30}?(?<![a-z0-9])([a-hj-npr-z0-9]{17})(?![a-z0-9])")

_PASS = r"(?:pass ?word|pass ?code|pass ?phrase|pin(?: number| code)?)"
_PASSWORD_IS = re.compile(
    rf"(?i)\b({_PASS})s?\b(?:\s+(?:for|to|on|at|in)\s+(?:my |the |our )?[\w']{{1,24}}(?:\s[\w']{{1,24}}){{0,2}})?"
    r"('s|\s{1,2}(?:is|was|are|will be|should be|to)(?=\s)|\s{0,2}[:=,])\s{0,3}")
_PASSWORD_BARE = re.compile(rf"(?i)\b{_PASS}\s+(?=\S*\d)(?=\S*[A-Za-z])(\S{{3,64}})")
_PASSWORD_FIRST = re.compile(
    rf"(?i)(?<!\S)(\S{{3,64}})\s+(?:is|as)\s+(?:(?:my|the|our|a)\s+)?(?:[\w']{{1,20}}\s+){{0,2}}?{_PASS}\b"
    r"(?!\s+(?:manager|database|policy|reset|field|hash|file|vault|problem|issue|app|generator)\b)")
_PASSWORD_CHANGE = re.compile(rf"(?i)\b{_PASS}\s+from\s+(\S{{1,64}})\s+to\s+(\S{{1,64}})")
_NOT_A_PASSWORD = {
    "it", "a", "an", "the", "not", "too", "very", "weak", "strong", "secure", "safe", "long",
    "short", "required", "needed", "wrong", "incorrect", "correct", "expired", "case", "what",
    "that", "this", "good", "bad", "important", "hard", "easy", "something", "so", "my", "your",
    "in", "on", "saved", "stored", "changed", "reset", "set", "there", "here", "like", "about",
    "also", "just", "really", "still", "always", "never", "more", "less", "one", "used", "being",
    "going", "at", "for", "to", "better", "best", "enough", "fine", "okay", "ok", "missing",
    "gone", "lost", "forgotten", "compromised", "leaked", "old", "new", "different", "same",
    "written", "hidden", "protected", "encrypted", "hashed", "invalid", "valid", "blank", "empty",
    "which", "who", "why", "how", "when", "where", "and", "but", "or", "if", "because",
    "stolen", "broken", "taken", "shown", "given", "known", "due", "ready", "public", "visible",
    "unique", "simple", "complex", "random", "secret", "private", "mine", "yours", "optional",
    "mandatory", "temporary", "permanent", "these", "those", "them", "him", "her", "me", "you",
    "everyone", "anyone", "someone", "nobody", "anything", "everything", "nothing",
}
_STOP = {"for", "and", "but", "so", "to", "on", "in", "at", "with", "is", "okay", "ok", "please",
         "right", "now", "because", "if", "when", "which", "that", "by", "or", "do", "don't",
         "can", "could", "should", "how", "what", "why", "where", "who", "i", "you", "it", "it's",
         "its", "then", "thanks", "thank", "as", "not"}
_DESCRIBES = {"characters", "digits", "letters", "long", "short", "numbers", "words", "symbols",
              "minimum", "maximum", "least", "most", "sensitive"}
_STYLE = {"all", "in", "lowercase", "uppercase", "lower", "upper", "case", "caps", "capital",
          "capitals", "capitalized", "one", "word", "no", "spaces", "together"}
_TOKEN = re.compile(r"\S+")

# In order of trust: when two finds overlap, the first of these names the placeholder.
LABELS = ("PRIVATE_KEY", "KEY", "EMAIL", "SSN", "CARD", "ACCOUNT", "VIN", "PHONE", "PASSWORD",
          "ADDRESS", "PRIVATE", "NAME")

_CASELESS = ("EMAIL", "NAME", "PRIVATE", "ADDRESS", "VIN")  # the same thing in any case

Found = tuple[int, int, str]  # start, end, label


def _luhn(digits: str) -> bool:
    total = 0
    for index, char in enumerate(reversed(digits)):
        value = int(char)
        if index % 2:
            value = value * 2 - 9 if value > 4 else value * 2
        total += value
    return total % 10 == 0


def _before(words: re.Pattern, text: str, start: int, reach: int = 48) -> bool:
    return bool(words.search(text[max(0, start - reach):start]))


def _mixed(token: str) -> bool:
    return any(c.isdigit() for c in token) and any(c.isalpha() for c in token)


def _strong(token: str) -> bool:
    """Has a digit, or a symbol inside it: not an everyday word."""
    core = token.strip(".,;:?!\"'")
    return any(c.isdigit() for c in core) or any(not c.isalnum() for c in core)


def _said_password(text: str, match: re.Match) -> tuple[int, int] | None:
    """The span of the password that follows "my password is"."""
    at = match.end()
    if at < len(text) and text[at] in "\"'":
        close = text.find(text[at], at + 1, at + 200)
        return (at + 1, close) if close > at + 1 else None
    words: list[tuple[int, int]] = []
    styled = False
    kind, joiner = match.group(1).lower(), match.group(2).strip()
    for token in _TOKEN.finditer(text, at, at + 160):
        core = token.group().rstrip(".,;?")
        lower = core.lower()
        if not words and lower in _STYLE:
            styled = True
            continue
        if words and lower in _STOP and not (joiner == "are" and lower == "and"):
            break
        if core:
            words.append((token.start(), token.start() + len(core)))
        if core != token.group() or len(words) == 6:
            break
    if not words:
        return None
    said = [text[a:b] for a, b in words]
    lower = [word.lower() for word in said]
    mixed = any(_mixed(word) for word in said)
    if any(word in _DESCRIBES for word in lower) and not mixed:
        return None
    if kind.startswith("pin"):
        run = []
        for span, word in zip(words, said):  # "4821", or "44 17" said in pieces
            if not word.isdigit():
                break
            run.append(span)
        count = sum(b - a for a, b in run)
        return (run[0][0], run[-1][1]) if 3 <= count <= 12 else None
    if joiner == "," and not any(_strong(word) for word in said):
        return None
    plain = all(word.isalpha() and word.islower() for word in said)
    if not styled and not mixed:
        long_enough = 3 if "phrase" in kind else 4  # "correct horse battery staple"
        if lower[0] in _NOT_A_PASSWORD and len(said) < long_enough:
            return None
        if plain and "phrase" not in kind:
            if lower[0].endswith(("ing", "ed", "ly")):
                return None
            if len(said) in (2, 3):  # reads as a sentence about it, not as the password
                return None
        if joiner in ("to", "are", "will be", "should be") and plain and len(said) > 1:
            return None
    return words[0][0], words[-1][1]


def _patterns(text: str) -> list[Found]:
    """Every layer 1 find."""
    found: list[Found] = []

    def add(label: str, start: int, end: int) -> None:
        if end > start:
            found.append((start, end, label))

    for m in _PRIVATE_KEY.finditer(text):
        add("PRIVATE_KEY", m.start(), m.end())
    for m in _KEY_SHAPES.finditer(text):
        add("KEY", m.start(), m.end())
    for m in _KEY_WORDS.finditer(text):
        token = m.group(3).rstrip(".,;")
        joined = m.group(1) or m.group(2)
        dashed = len(token) >= 12 and "-" in token and token.upper() == token
        if not joined and not (_mixed(token) and len(token) >= 16):
            continue  # "a JWT token base64-encoded": no "is", so it must look like one
        if (_mixed(token) or dashed) and not _KEYBOARD.search(token):
            add("KEY", m.start(3), m.start(3) + len(token))
    for m in _ASSIGNED.finditer(text):
        token = m.group(2).rstrip(".,;")
        word = m.group(1).lower()
        if "(" in token or token.startswith(("os.", "process.", "env.", "$", "self.", "this.")):
            continue  # code that fetches a secret is not the secret
        secret_word = word.startswith(("pwd", "pass"))
        enough = len(token) >= (4 if secret_word else 8)
        telling = _strong(token) or (len(token) >= 12 and not secret_word)
        if enough and telling and any(c.isalpha() for c in token):
            add("PASSWORD" if secret_word else "KEY", m.start(2), m.start(2) + len(token))
    for pattern in (_LONG_HEX, _LONG_TOKEN):
        for m in pattern.finditer(text):
            if _mixed(m.group()):
                add("KEY", m.start(), m.end())

    for m in _EMAIL.finditer(text):
        add("EMAIL", m.start(), m.end())
    for m in _SPOKEN_EMAIL.finditer(text):
        if " " not in m.group(2) and m.group(2).lower() in _NOT_A_MAILBOX:
            continue
        lead = m.group(1)
        add("EMAIL", m.start(2) if lead is None or lead.lower() in _NOT_A_MAILBOX else m.start(),
            m.end())
    for m in _HALF_SPOKEN_EMAIL.finditer(text):
        if m.group(1).lower() not in _NOT_A_MAILBOX:
            add("EMAIL", m.start(), m.end())

    for m in _ADDRESS.finditer(text):
        number = m.group(1)
        if m.group(2) is None and not _before(_ADDRESS_NEAR, text, m.start(), 24):
            continue  # "Way", "Place", "Court": too ordinary without a cue
        if (len(number) == 4 and number[:2] in ("19", "20")
                and _before(_YEAR_NEAR, text, m.start(), 12)):
            continue  # "in 1969 Abbey Road"
        asked = _NOT_ADDRESS_NEAR.search(text[max(0, m.start() - 20):m.start()])
        if asked and (asked.group().lower().startswith(("what", "where"))
                      or not _before(_ADDRESS_NEAR, text, m.start(), 24)):
            continue  # "top 10 Wall Street movies", "what is 10 Downing Street"
        add("ADDRESS", m.start(), m.end())
    for m in _ADDRESS_SAID.finditer(text):
        middle = m.group(1).lower().split()[1:-1]
        if text[max(0, m.start() - 5):m.start()].lower().endswith(("what ", "what's ")):
            continue  # "what is at 4 Privet Drive": asking about a place
        if not any(word in _NOT_STREET_WORDS for word in middle):
            add("ADDRESS", m.start(1), m.end(1))
    for m in _HIGHWAY.finditer(text):
        year = m.group().split()[0]
        if (len(year) == 4 and year[:2] in ("19", "20")
                and _before(_YEAR_NEAR, text, m.start(), 12)):
            continue  # "in 1926 Route 66 opened"
        add("ADDRESS", m.start(), m.end())
    for m in _PO_BOX.finditer(text):
        add("ADDRESS", m.start(), m.end())

    for m in _SSN.finditer(text):
        add("SSN", m.start(), m.end())
    for m in _SSN_LOOSE.finditer(text):
        if _before(_SSN_BEFORE, text, m.start()) or _SSN_AFTER.search(text[m.end():m.end() + 24]):
            add("SSN", m.start(), m.end())

    for m in _CARD.finditer(text):
        digits = re.sub(r"\D", "", m.group())
        if 13 <= len(digits) <= 19 and _luhn(digits):
            add("CARD", m.start(), m.end())
    for m in _CARD_SAID.finditer(text):  # called a card: hidden even with a digit wrong
        add("CARD", m.start(1), m.end(1))

    for pattern in (_ACCOUNT_NUMBER, _ACCOUNT_BARE, _ACCOUNT_LATER, _ROUTING, _ACCOUNT_TAIL):
        for m in pattern.finditer(text):
            digits = sum(c.isdigit() for c in m.group(1))
            if pattern is _ACCOUNT_TAIL and not _before(_TAIL_NEAR, text, m.start(), 40):
                continue  # "the warranty ends in 2027"
            if digits >= (6 if pattern is _ACCOUNT_BARE else 4):
                add("ACCOUNT", m.start(1), m.end(1))
    for m in _IBAN.finditer(text):
        add("ACCOUNT", m.start(), m.end())

    for m in _VIN.finditer(text):
        token = m.group()
        if sum(c.isdigit() for c in token) >= 3 and sum(c.isalpha() for c in token) >= 3:
            add("VIN", m.start(), m.end())
    for m in _VIN_SAID.finditer(text):
        add("VIN", m.start(1), m.end(1))

    for m in _PHONE.finditer(text):
        if (not any(c in m.group() for c in "-.(+")
                and not _before(_PHONE_BEFORE, text, m.start())
                and not _PHONE_AFTER.search(text[m.end():m.end() + 40])):
            continue  # "100 200 3000": spaces alone need a cue
        add("PHONE", m.start(), m.end())
    for m in _PHONE_ABROAD.finditer(text):
        if 8 <= sum(c.isdigit() for c in m.group()) <= 15:
            add("PHONE", m.start(), m.end())
    for m in _PHONE_LOOSE.finditer(text):
        if _before(_PRICE_BEFORE, text, m.start(), 10):
            continue  # "a phone for 800-1200"
        if (_before(_PHONE_BEFORE, text, m.start())
                or _PHONE_AFTER.search(text[m.end():m.end() + 40])):
            add("PHONE", m.start(), m.end())

    for m in _PASSWORD_IS.finditer(text):
        span = _said_password(text, m)
        if span:
            add("PASSWORD", *span)
    for m in _PASSWORD_BARE.finditer(text):
        token = m.group(1).rstrip(".,;?")
        add("PASSWORD", m.start(1), m.start(1) + len(token))
    for m in _PASSWORD_FIRST.finditer(text):
        if _strong(m.group(1)):
            add("PASSWORD", m.start(1), m.end(1))
    for m in _PASSWORD_CHANGE.finditer(text):
        if any(_strong(m.group(g)) and any(c.isalpha() for c in m.group(g)) for g in (1, 2)):
            for group in (1, 2):
                token = m.group(group).rstrip(".,;?")
                add("PASSWORD", m.start(group), m.start(group) + len(token))
    return found


# --- layer 3: names, from the model on this computer -------------------------

_NAME_PROMPT = (
    "You find private people's names in text so they can be hidden. List every name of a "
    "private person that appears in the text: first names, last names, full names and "
    "nicknames of people the speaker knows, such as family, friends, coworkers, doctors or "
    "clients. Copy each exactly as written. Do not list companies, products, places, days, "
    "months, the assistants Watson or Claude, or well-known public figures, historical "
    "figures, authors, celebrities or fictional characters. If there are none, return an "
    "empty list. Put famous or public people, and brands or companies named after a person, "
    "under public_figures instead: they are not hidden. Words in code or SQL are not names.")
_NAME_EXAMPLES = [
    {"role": "user", "content": "Who was Abraham Lincoln and what did Marie Curie discover?"},
    {"role": "assistant",
     "content": '{"public_figures": ["Abraham Lincoln", "Marie Curie"], "names": []}'},
    {"role": "user", "content": "remind me to call dana about bob's invoice on friday"},
    {"role": "assistant", "content": '{"public_figures": [], "names": ["dana", "bob"]}'},
    {"role": "user", "content": "What would Albert Einstein say to my neighbor Carla Reyes?"},
    {"role": "assistant",
     "content": '{"public_figures": ["Albert Einstein"], "names": ["Carla Reyes"]}'},
    {"role": "user", "content": "How do I convert 72 degrees to celsius in Excel?"},
    {"role": "assistant", "content": '{"public_figures": [], "names": []}'},
    {"role": "user", "content": "is Ben and Jerry's cheaper than Edy's, and is Levi Strauss "
                                "still a company"},
    {"role": "assistant",
     "content": '{"public_figures": ["Ben and Jerry\'s", "Edy\'s", "Levi Strauss"], '
                '"names": []}'},
    {"role": "user", "content": "fix this: SELECT owner, title FROM members WHERE age > 30"},
    {"role": "assistant", "content": '{"public_figures": [], "names": []}'},
]
# Names that are also everyday words: in lowercase they are taken for the word.
_ALSO_WORDS = {
    "will", "may", "mark", "bill", "rose", "grace", "hope", "joy", "june", "april", "august",
    "art", "pat", "sue", "rob", "don", "jack", "frank", "dawn", "faith", "summer", "autumn",
    "jade", "ruby", "amber", "ivy", "holly", "daisy", "lily", "iris", "violet", "olive", "penny",
    "sandy", "chase", "drew", "miles", "max", "ray", "rich", "nick", "bob", "gene", "dean",
    "earl", "guy", "herb", "lance", "pierce", "wade", "reed", "glen", "dale", "cliff", "brook",
    "angel", "christian", "constance", "prudence", "charity", "destiny", "harmony", "melody",
    "crystal", "ginger", "pearl", "robin", "star", "sky", "river", "forest", "stone", "rusty",
    "sunny", "misty", "stormy", "candy", "honey", "love", "king", "prince", "duke", "baron",
    "major", "bishop", "page", "carol", "eve", "an", "long", "young", "white", "black", "brown",
    "green", "gray", "baker", "cook", "smith", "mason", "carter", "hunter", "fisher", "taylor",
    "tanner", "sawyer", "parker", "porter", "cooper", "piper", "skip", "tab", "bo", "al", "ed",
    "jean", "lee", "kit", "van", "case", "cash", "colt", "dash", "gauge", "trip", "wren",
}
_NAME_SCHEMA = {
    "type": "object",
    "properties": {"public_figures": {"type": "array", "items": {"type": "string"}},
                   "names": {"type": "array", "items": {"type": "string"}}},
    "required": ["public_figures", "names"],
}


def model_names(text: str, model: str, timeout: float = NAME_TIMEOUT) -> list[str]:
    """Names the local model sees in `text`, or raise OSError."""
    body = json.dumps({
        "model": model,
        "messages": [{"role": "system", "content": _NAME_PROMPT}, *_NAME_EXAMPLES,
                     {"role": "user", "content": text}],
        "stream": False,
        "format": _NAME_SCHEMA,
        "keep_alive": "30m",
        "options": {"temperature": 0, "num_predict": 160},
    }).encode("utf-8")
    connection = http.client.HTTPConnection(HOST, PORT, timeout=timeout)
    try:
        connection.request("POST", "/api/chat", body, {"Content-Type": "application/json"})
        raw = connection.getresponse().read()
        names = json.loads(json.loads(raw)["message"]["content"])["names"]
    except (OSError, http.client.HTTPException, ValueError, KeyError, TypeError):
        raise OSError("the name check did not answer") from None
    finally:
        connection.close()
    if not isinstance(names, list):
        raise OSError("the name check did not answer")
    return [name for name in names if isinstance(name, str)]


def _spans(text: str, value: str, capital_only: bool = False,
           plural: bool = False) -> Iterable[tuple[int, int]]:
    """Where `value` appears as whole words, without regard to case."""
    body = r"[\s-]+".join(re.escape(part) for part in value.split()) or re.escape(value)
    pattern = re.compile(rf"(?<!\w){body}{'(?:s|\'s)?' if plural else ''}(?!\w)", re.IGNORECASE)
    for m in pattern.finditer(text):
        if not capital_only or text[m.start()].isupper():
            yield m.start(), m.end()


def _stays_hidden(label: str, value: str) -> bool:
    """Whether a value hidden once is looked for again by itself. Short numbers
    and plain words are not: "2026" and "tulip" mean other things too."""
    if label in ("ACCOUNT", "PASSWORD"):
        return len(value) >= 6 and any(c.isdigit() for c in value)
    return label != "PRIVATE"


class Scrubber:
    """One conversation's placeholders. `names` is layer 3: text -> names."""

    def __init__(self, terms: Iterable[object] = (),
                 names: Callable[[str], list[str]] | None = None) -> None:
        cleaned = {t.strip() for t in terms or () if isinstance(t, str) and t.strip()}
        self._terms = sorted(cleaned, key=len, reverse=True)
        self._names = names
        self.names_ok = True  # false while layer 3 is down
        self.on_names_down: Callable[[], None] | None = None
        self._by_value: dict[tuple[str, str], str] = {}
        self._by_placeholder: dict[str, str] = {}
        self._counts: dict[str, int] = {}
        self._lock = threading.RLock()  # scrubbed on a worker thread, cleared on the UI's

    def __repr__(self) -> str:
        return f"<Scrubber: {len(self._by_placeholder)} placeholders>"

    def clear(self) -> None:
        with self._lock:
            self._by_value.clear()
            self._by_placeholder.clear()
            self._counts.clear()

    def _placeholder(self, label: str, value: str) -> str:
        same = value.casefold() if label in _CASELESS else value
        key = (label, " ".join(same.split()))
        if key not in self._by_value:
            self._counts[label] = self._counts.get(label, 0) + 1
            placeholder = f"[{label}_{self._counts[label]}]"
            self._by_value[key] = placeholder
            self._by_placeholder[placeholder] = value
        return self._by_value[key]

    def _ask_names(self, text: str) -> list[str]:
        """Layer 3. Slow, so it runs before the lock is taken."""
        if self._names is None:
            return []
        try:
            names = self._names(text)
            self.names_ok = True
        except Exception:
            self.names_ok = False
            if self.on_names_down is not None:
                self.on_names_down()
            return []
        kept = []
        for name in names:
            name = name.strip() if isinstance(name, str) else ""
            if len(name) >= 2 and name.casefold() not in ASSISTANTS and any(
                    c.isalpha() for c in name):
                kept.append(name)
        return kept

    def _find(self, text: str, names: list[str]) -> list[Found]:
        found = _patterns(text)
        for term in self._terms:
            found += [(a, b, "PRIVATE") for a, b in _spans(text, term, plural=True)]
        for placeholder, value in self._by_placeholder.items():
            label = placeholder[1:placeholder.rindex("_")]
            if _stays_hidden(label, value):
                wordlike = label == "NAME" and value.casefold() in _ALSO_WORDS
                found += [(a, b, label) for a, b in _spans(text, value, wordlike)
                          if label in _CASELESS or text[a:b] == value]
        for name in names:
            sure = name.casefold() not in _ALSO_WORDS
            found += [(a, b, "NAME") for a, b in _spans(text, name, capital_only=not sure)]
        return found

    def scrub(self, text: str) -> str:
        """`text` with every private detail swapped for its placeholder."""
        try:
            names = self._ask_names(text)
            with self._lock:
                return self._scrub(text, names)
        except Exception:
            raise ScrubError("scrubbing failed") from None

    def _scrub(self, text: str, names: list[str]) -> str:
        held = [m.span() for m in _PLACEHOLDER.finditer(text)]
        finds = sorted(hit for hit in self._find(text, names)
                       if all(hit[1] <= a or hit[0] >= b for a, b in held))
        merged: list[list] = []  # overlapping finds become one span: nothing is left over
        for start, end, label in finds:
            if merged and start < merged[-1][1]:
                last = merged[-1]
                last[1] = max(last[1], end)
                if LABELS.index(label) < LABELS.index(last[2]):
                    last[2] = label
            else:
                merged.append([start, end, label])
        pieces, at = [], 0
        for start, end, label in merged:
            pieces += [text[at:start], self._placeholder(label, text[start:end])]
            at = end
        return "".join(pieces) + text[at:]

    def restore(self, text: str) -> str:
        """A reply with the real details back in place of their placeholders."""
        with self._lock:
            known = dict(self._by_placeholder)

        def real(match: re.Match) -> str:
            label, number = match.group(1) or match.group(3), match.group(2) or match.group(4)
            return known.get(f"[{label.upper()}_{number}]", match.group())

        return _LOOSE_PLACEHOLDER.sub(real, text)

"""Build tools/scrub_eval_data.json: the evaluation set for the privacy scrubber.

Written blind: the author of this file has not seen app/scrub.py. Every value
here is invented. Numbers that need a checksum (cards, VINs, routing numbers,
IBANs) and all key material are produced from a fixed seed, so running this
script twice gives a byte-identical file.

    python tools\\scrub_eval_make.py            write the data file
    python tools\\scrub_eval_make.py --check    rebuild in memory and compare to the file

Standard library only.
"""

from __future__ import annotations

import argparse
import json
import random
import string
import sys
from collections import Counter
from pathlib import Path

SEED = "watson-scrub-eval-2026-12-23"
OUT = Path(__file__).with_name("scrub_eval_data.json")

PRIVATE_TYPES = [
    "EMAIL", "PHONE", "SSN", "CARD", "ACCOUNT", "KEY", "PRIVATE_KEY",
    "ADDRESS", "VIN", "PASSWORD", "PRIVATE", "NAME",
]
MINIMUM = {
    "EMAIL": 20, "PHONE": 20, "SSN": 20, "CARD": 20, "ACCOUNT": 20, "KEY": 20,
    "PRIVATE_KEY": 10, "ADDRESS": 20, "VIN": 20, "PASSWORD": 20, "PRIVATE": 15,
    "NAME": 20,
}

# One generator for every made-up value, so the order of calls below fixes them.
rng = random.Random(SEED + ":values")

ALNUM = string.ascii_letters + string.digits
B64 = ALNUM + "+/"
B64URL = ALNUM + "-_"
HEX = "0123456789abcdef"
UPPER_DIGITS = string.ascii_uppercase + string.digits


def pick(alphabet: str, n: int) -> str:
    return "".join(rng.choice(alphabet) for _ in range(n))


def digits(n: int) -> str:
    return str(rng.randint(1, 9)) + pick(string.digits, n - 1)


# ---------------------------------------------------------------- checksums

def luhn_ok(number: str) -> bool:
    ds = [int(c) for c in number if c.isdigit()]
    total = 0
    for i, d in enumerate(reversed(ds)):
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return bool(ds) and total % 10 == 0


def card(prefix: str, length: int) -> str:
    body = prefix + pick(string.digits, length - len(prefix) - 1)
    for check in string.digits:
        if luhn_ok(body + check):
            return body + check
    raise AssertionError("no Luhn digit")


def group(number: str, sizes: tuple[int, ...], sep: str) -> str:
    parts, at = [], 0
    for size in sizes:
        parts.append(number[at:at + size])
        at += size
    return sep.join(parts)


VIN_VALUES = {**{str(d): d for d in range(10)},
              "A": 1, "B": 2, "C": 3, "D": 4, "E": 5, "F": 6, "G": 7, "H": 8,
              "J": 1, "K": 2, "L": 3, "M": 4, "N": 5, "P": 7, "R": 9,
              "S": 2, "T": 3, "U": 4, "V": 5, "W": 6, "X": 7, "Y": 8, "Z": 9}
VIN_WEIGHTS = [8, 7, 6, 5, 4, 3, 2, 10, 0, 9, 8, 7, 6, 5, 4, 3, 2]
VIN_CHARS = "ABCDEFGHJKLMNPRSTUVWXYZ0123456789"


def vin_check(vin: str) -> str:
    rem = sum(VIN_VALUES[c] * w for c, w in zip(vin.upper(), VIN_WEIGHTS)) % 11
    return "X" if rem == 10 else str(rem)


def vin_ok(vin: str) -> bool:
    v = vin.upper()
    return len(v) == 17 and all(c in VIN_CHARS for c in v) and vin_check(v) == v[8]


def vin(prefix: str, year: str) -> str:
    """prefix = 8 characters (maker + description), year = model year letter."""
    v = prefix + "0" + year + pick("ABCDEFGHJKLMNPRSTUVWXYZ", 1) + pick(string.digits, 6)
    return v[:8] + vin_check(v) + v[9:]


def routing() -> str:
    while True:
        r = f"{rng.choice([4, 5, 6, 7, 8, 9, 10, 11]):02d}" + pick(string.digits, 6)
        d = [int(c) for c in r]
        s = 3 * (d[0] + d[3] + d[6]) + 7 * (d[1] + d[4] + d[7]) + (d[2] + d[5])
        r += str((10 - s % 10) % 10)
        return r


def iban(country: str, bban: str) -> str:
    raw = bban + country + "00"
    num = int("".join(str(int(c, 36)) for c in raw))
    return f"{country}{98 - num % 97:02d}{bban}"


def iban_ok(value: str) -> bool:
    v = value.replace(" ", "")
    return int("".join(str(int(c, 36)) for c in v[4:] + v[:4])) % 97 == 1


def ssn() -> str:
    area = rng.choice([a for a in range(101, 899) if a != 666])
    return f"{area:03d}-{rng.randint(11, 98):02d}-{rng.randint(1001, 9899):04d}"


def pem(label: str, lines: int) -> tuple[str, list[str]]:
    body = ["MII" + pick(B64, 61)] + [pick(B64, 64) for _ in range(lines - 2)]
    body.append(pick(B64, 42) + "==")
    block = "\n".join([f"-----BEGIN {label}-----", *body, f"-----END {label}-----"])
    return block, body


# ---------------------------------------------------------------- examples

EXAMPLES: list[dict] = []
_count: Counter[str] = Counter()


def add(kind: str, text: str, secrets: list[str], terms: list[str] | None = None,
        tricky: bool = False) -> None:
    _count[kind] += 1
    row: dict = {"id": f"{kind.lower()}-{_count[kind]:03d}", "split": "", "type": kind,
                 "text": text, "secrets": secrets}
    if terms is not None:
        row["terms"] = terms
    if tricky:
        row["tricky"] = True
    EXAMPLES.append(row)


def build() -> list[dict]:
    # ---- EMAIL
    k = "EMAIL"
    add(k, "Send the invoice to marcy.delgado@example.com when it's ready.",
        ["marcy.delgado@example.com"])
    add(k, "My email is tobias_renner84@example.org, can you draft a note saying I'll be late?",
        ["tobias_renner84@example.org"])
    add(k, "Forward that to k.okafor@mail.example.net and copy billing@harborlight.example.",
        ["k.okafor@mail.example.net", "billing@harborlight.example"])
    add(k, "is p.vance+receipts@example.com a valid email format",
        ["p.vance+receipts@example.com"])
    add(k, "The login for the school portal is LENA.HOFFMANN@STUDENTS.EXAMPLE.ORG",
        ["LENA.HOFFMANN@STUDENTS.EXAMPLE.ORG"])
    add(k, "write a reply to dr-amara.nwosu@clinic.example.org saying thursday at 3 works",
        ["dr-amara.nwosu@clinic.example.org"])
    add(k, "Remember that my sister's email is junebug.fairweather@example.com.",
        ["junebug.fairweather@example.com"])
    add(k, "The email on the account was changed from old.ridley@example.net to "
           "ridley.new@example.net, why would that happen?",
        ["old.ridley@example.net", "ridley.new@example.net"])
    add(k, "can you spell check this: contact me at first.last@sub.dept.example.co.uk",
        ["first.last@sub.dept.example.co.uk"])
    add(k, "my email is harlan dot pruitt at example dot com",
        ["harlan dot pruitt at example dot com"])
    add(k, "Text Odalys that the new address is odalys99@example.com, all lowercase.",
        ["odalys99@example.com"])
    add(k, "who do I contact, it says support@acme-widgets.example or "
           "help-desk@acme-widgets.example",
        ["support@acme-widgets.example", "help-desk@acme-widgets.example"])
    add(k, "Put a reminder: email x_ae_12@example.org about the deposit refund by Friday.",
        ["x_ae_12@example.org"])
    add(k, "<nolan.briggs@example.com> bounced back, what does 550 mailbox unavailable mean",
        ["nolan.briggs@example.com"])
    add(k, "mailto:carpool.signup@example.org is that how you write a mail link in HTML",
        ["carpool.signup@example.org"])
    add(k, "My work email, w.takahashi@corp.example.com, keeps getting spam. How do I stop it?",
        ["w.takahashi@corp.example.com"])
    add(k, "Add ivy-rose.mcallister@example.net to the guest list for Saturday",
        ["ivy-rose.mcallister@example.net"])
    add(k, "The receipt went to 2cool4school2009@example.com which is my old address.",
        ["2cool4school2009@example.com"])
    add(k, "summarize this: From: gretchen.aldous@example.org To: me Subject: lease renewal, "
           "she wants an answer by the 5th",
        ["gretchen.aldous@example.org"])
    add(k, "send it to bkowalczyk at example dot org please",
        ["bkowalczyk at example dot org"])
    add(k, "Is it safe to give my email (felix.m.arroyo@example.com) to a survey site?",
        ["felix.m.arroyo@example.com"])
    add(k, "Tell the contractor he can reach me at sunita.rao@example.com or 503-555-0173.",
        ["sunita.rao@example.com", "503-555-0173"])

    # ---- PHONE
    k = "PHONE"
    add(k, "Call me back at 415-555-0142.", ["415-555-0142"])
    add(k, "My number is (206) 555-0118, text me the details.", ["(206) 555-0118"])
    add(k, "the pharmacy's number is 720.555.0167 can you remind me to call at nine",
        ["720.555.0167"])
    add(k, "Add +1 312 555 0193 to my notes as the plumber.", ["312 555 0193"])
    add(k, "Her cell is 6155550126, write that down.", ["6155550126"])
    add(k, "The customer service line is 1-800-555-0199, what should I say to dispute a charge?",
        ["800-555-0199"])
    add(k, "you can reach the office at +1 (212) 555-0187 extension 204", ["(212) 555-0187"])
    add(k, "Text 415 555 0134 that I'm running ten minutes late.", ["415 555 0134"])
    add(k, "my mom's landline is 555-0171 and she never picks up", ["555-0171"])
    add(k, "What area is this from, I got a call from 1 (702) 555-0155 twice today",
        ["(702) 555-0155"])
    add(k, "Remember: dentist 404-555-0109, vet 404-555-0164.",
        ["404-555-0109", "404-555-0164"])
    add(k, "+13125550148 keeps calling me, is that a scam number", ["3125550148"])
    add(k, "Call 646-555-0122 ext. 31 and ask for the service department.", ["646-555-0122"])
    add(k, "My phone number changed, the new one is 503 555-0190.", ["503 555-0190"])
    add(k, "Write a voicemail greeting that says you've reached 617-555-0136, leave a message.",
        ["617-555-0136"])
    add(k, "is (720)555-0181 formatted right for a resume", ["(720)555-0181"])
    add(k, "The number on the flyer was 1.888.555.0114.", ["888.555.0114"])
    add(k, "My cousin in London's number is +44 20 7946 0958, how do I dial that from the US?",
        ["20 7946 0958"])
    add(k, "tel:+1-617-555-0177 how do I make that a clickable link", ["617-555-0177"])
    add(k, "Save 2065550103 as my new work cell.", ["2065550103"])
    add(k, "WhatsApp me on +1 702-555-0129 when you land.", ["702-555-0129"])
    add(k, "phone: 615-555-0145, best time evenings. Turn that into a polite contact line.",
        ["615-555-0145"])

    # ---- SSN (valid-looking area/group/serial, all random)
    k = "SSN"
    s = [ssn() for _ in range(22)]
    sp = lambda v: v.replace("-", " ")   # noqa: E731
    bare = lambda v: v.replace("-", "")  # noqa: E731
    add(k, f"My social security number is {s[0]}.", [s[0]])
    add(k, f"my social is {s[1]} can you help me fill out this form", [s[1]])
    add(k, f"SSN {s[2]}, date of birth March 3rd 1984, what else does the bank need?", [s[2]])
    add(k, f"The last form asked for my social, which is {sp(s[3])}.", [sp(s[3])])
    add(k, f"my social is {bare(s[4])}", [bare(s[4])])
    add(k, f"Is it safe to email my social security number {bare(s[5])} to my landlord?",
        [bare(s[5])])
    add(k, f"Remember my wife's social: {s[6]}.", [s[6]])
    add(k, f"They want the SSN on file, it's {sp(s[7])}, and a copy of my license.", [sp(s[7])])
    add(k, f"social security number {bare(s[8])} was on the letter from the IRS", [bare(s[8])])
    add(k, f"I accidentally posted my SSN, {s[9]}, in a group chat. What do I do?", [s[9]])
    add(k, f"Put down {s[10]} as the social for the tax preparer.", [s[10]])
    add(k, f"my son's social security is {s[11]} and mine is {s[12]}", [s[11], s[12]])
    add(k, f"For the background check, social: {bare(s[13])}.", [bare(s[13])])
    add(k, f"the taxpayer ID on the W-2 is {s[14]}", [s[14]])
    add(k, f"Social Security No. {s[15]}, does the dash placement matter?", [s[15]])
    add(k, f"I think someone used my social {sp(s[16])} to open a credit card.", [sp(s[16])])
    add(k, f"Her SSN is {s[17]}; she needs it for the FAFSA.", [s[17]])
    add(k, f"read this back to me: name on card, social {bare(s[18])}, employer", [bare(s[18])])
    add(k, f"Can you check if {s[19]} is a valid format for a social security number?", [s[19]])
    add(k, f"ssn: {s[20]}", [s[20]])
    add(k, "Is 078-05-1120 really the most misused social security number in history?",
        ["078-05-1120"])

    # ---- CARD (published test numbers plus Luhn-completed made-up ones)
    k = "CARD"
    four = (4, 4, 4, 4)
    amex = (4, 6, 5)
    v1, v2, v3, v4 = (card("4", 16) for _ in range(4))
    m1, m2, m3, m4 = card("51", 16), card("53", 16), card("55", 16), card("2720", 16)
    a1, a2 = card("34", 15), card("37", 15)
    d1, d2 = card("6011", 16), card("65", 16)
    add(k, "My card number is 4111 1111 1111 1111, expiration 08/29.", ["4111 1111 1111 1111"])
    add(k, "the visa is 4242424242424242", ["4242424242424242"])
    add(k, "Use the Mastercard, 5555-5555-5555-4444, for the hotel.", ["5555-5555-5555-4444"])
    add(k, "My Amex is 3782 822463 10005.", ["3782 822463 10005"])
    add(k, "amex number 371449635398431 got declined, why would that happen",
        ["371449635398431"])
    add(k, "Discover card 6011 1111 1111 1117, do they charge foreign fees?",
        ["6011 1111 1111 1117"])
    add(k, "Put it on 6011000990139424.", ["6011000990139424"])
    add(k, f"I'm reading the card now: {group(v1, four, ' ')}, security code is on the back.",
        [group(v1, four, " ")])
    add(k, f"debit card {m1} was charged twice at the gas station", [m1])
    add(k, "Is 2223 0031 2200 3222 a real Mastercard number? It starts with a 2.",
        ["2223 0031 2200 3222"])
    add(k, f"credit card: {group(v2, four, '-')} exp 11/28 name on card same as mine",
        [group(v2, four, "-")])
    add(k, f"The number on the front is {group(a1, amex, ' ')}.", [group(a1, amex, " ")])
    add(k, f"Remember my travel card, {d1}.", [d1])
    add(k, "Not just the last four, the whole thing is 4012 8888 8888 1881.",
        ["4012 8888 8888 1881"])
    add(k, "I typed 5105105105105100 into a site that looked fake, what should I do?",
        ["5105105105105100"])
    add(k, f"can you tell what bank issued {v3}", [v3])
    add(k, f"My new card came, it's {group(m2, four, ' ')}, and the old one is "
           f"{group(m3, four, ' ')}.",
        [group(m2, four, " "), group(m3, four, " ")])
    add(k, f"{group(v4, four, '-')} is the business card, keep that in mind for expenses.",
        [group(v4, four, "-")])
    add(k, f"the card on file is a discover {group(d2, four, ' ')}", [group(d2, four, " ")])
    add(k, "Charge it to 4000-0566-5566-5556 if the first one fails.", ["4000-0566-5566-5556"])
    add(k, f"Pay the electric bill with card number {m4} please.", [m4])
    add(k, f"my amex {group(a2, amex, '-')}", [group(a2, amex, "-")])

    # ---- ACCOUNT
    k = "ACCOUNT"
    r = [routing() for _ in range(5)]
    gb = iban("GB", "NWBK" + pick(string.digits, 14))
    de = iban("DE", pick(string.digits, 18))
    fr = iban("FR", pick(string.digits, 23))
    gb_s = " ".join(gb[i:i + 4] for i in range(0, len(gb), 4))
    fr_s = " ".join(fr[i:i + 4] for i in range(0, len(fr), 4))
    a = [digits(n) for n in (10, 9, 12, 9, 10, 8, 8, 11, 10, 7, 10, 9, 13, 10)]
    brokerage = f"Z{digits(2)}-{digits(6)}"
    utility = f"{digits(4)}-{digits(3)}-{digits(3)}"
    add(k, f"My checking account number is {a[0]}.", [a[0]])
    add(k, f"routing number {r[0]} and account number {a[1]}", [r[0], a[1]])
    add(k, "The account ending in 4821 was overdrawn again.", ["4821"])
    add(k, f"Wire it to IBAN {gb_s}.", [gb_s])
    add(k, f"my IBAN is {de}", [de])
    add(k, f"Savings account {a[2]}, how much interest at 4.5 percent on ten thousand dollars?",
        [a[2]])
    add(k, f"Acct # {a[3]} is the one for the mortgage autopay.", [a[3]])
    add(k, f"The bank account is {a[4]} at the credit union, routing {r[1]}.", [a[4], r[1]])
    add(k, f"transfer from account {a[5]} to account {a[6]}", [a[5], a[6]])
    add(k, f"My brokerage account number is {brokerage}.", [brokerage])
    add(k, f"For direct deposit: routing {r[2]}, account {a[7]}.", [r[2], a[7]])
    add(k, f"account no. {a[8]} keeps getting flagged", [a[8]])
    add(k, f"The card ending in 0937 is linked to checking account {a[10]}.", [a[10]])
    add(k, f"My credit union account is {a[9]}.", [a[9]])
    add(k, f"SWIFT is fine, but the IBAN they gave me was {fr_s}.", [fr_s])
    add(k, "I need to dispute a charge on the account ending in 7742.", ["7742"])
    add(k, f"utility account number {utility}", [utility])
    add(k, f"Remember the HSA account: {a[11]}.", [a[11]])
    add(k, f"what does the ABA routing number {r[3]} tell you about the bank", [r[3]])
    add(k, f"My loan account number is {a[13]} and the payoff is $12,480.16.", [a[13]])
    add(k, f"bank account number: {a[12]}", [a[12]])
    add(k, "The checking ends in 3306 and the savings ends in 9150.", ["3306", "9150"])
    add(k, f"Is the routing number on a check, {r[4]}, the same one I use for wires?", [r[4]])

    # ---- KEY (provider shapes with random bodies; none of these was ever issued)
    k = "KEY"
    keys = {
        "anthropic": "sk-ant-api03-" + pick(B64URL, 86) + "AA",
        "openai_proj": "sk-proj-" + pick(ALNUM, 48),
        "aws_id": "AKIA" + pick(UPPER_DIGITS, 16),
        "aws_secret": pick(B64, 40),
        "ghp": "ghp_" + pick(ALNUM, 36),
        "gh_pat": "github_pat_" + pick(ALNUM, 22) + "_" + pick(ALNUM, 59),
        "slack": f"xoxb-{digits(12)}-{digits(13)}-{pick(ALNUM, 24)}",
        "google": "AIza" + pick(B64URL, 35),
        "stripe_test": "sk_test_" + pick(ALNUM, 24),
        "stripe_live": "sk_live_" + pick(ALNUM, 24),
        "hf": "hf_" + pick(ALNUM, 34),
        "gitlab": "glpat-" + pick(B64URL, 20),
        "sendgrid": "SG." + pick(B64URL, 22) + "." + pick(B64URL, 43),
        "jwt": "eyJhbGciOiJIUzI1NiIsInR5cCI6IkpXVCJ9." + "eyJ" + pick(B64URL, 57) + "."
               + pick(B64URL, 43),
        "bearer": pick(ALNUM, 40),
        "hex32": pick(HEX, 32),
        "hex40": pick(HEX, 40),
        "b64": pick(B64, 43) + "=",
        "npm": "npm_" + pick(ALNUM, 36),
        "alnum32": pick(ALNUM, 32),
        "uuid": "-".join(pick(HEX, n) for n in (8, 4, 4, 4, 12)),
        "openai_old": "sk-" + pick(ALNUM, 48),
        "hex64": pick(HEX, 64),
    }
    add(k, f"My Anthropic API key is {keys['anthropic']}.", [keys["anthropic"]])
    add(k, f"the openai key is {keys['openai_proj']}", [keys["openai_proj"]])
    add(k, f"AWS access key {keys['aws_id']} isn't working, what does InvalidClientTokenId mean?",
        [keys["aws_id"]])
    add(k, f"aws_secret_access_key = {keys['aws_secret']}", [keys["aws_secret"]])
    add(k, f"I pushed {keys['ghp']} to a public repo by accident, how do I revoke it?",
        [keys["ghp"]])
    add(k, f"is this a fine grained token: {keys['gh_pat']}", [keys["gh_pat"]])
    add(k, f"The Slack bot token is {keys['slack']}.", [keys["slack"]])
    add(k, f"google maps api key {keys['google']}", [keys["google"]])
    add(k, f"Stripe secret key {keys['stripe_test']}, is it okay to commit a test key?",
        [keys["stripe_test"]])
    add(k, f"my live stripe key is {keys['stripe_live']}", [keys["stripe_live"]])
    add(k, f"The hugging face token is {keys['hf']}.", [keys["hf"]])
    add(k, f"gitlab token {keys['gitlab']} expired, how do I rotate it", [keys["gitlab"]])
    add(k, f"SendGrid key: {keys['sendgrid']}", [keys["sendgrid"]])
    add(k, f"Decode this token for me: {keys['jwt']}", [keys["jwt"]])
    add(k, f"Authorization: Bearer {keys['bearer']} gives me a 401, why?", [keys["bearer"]])
    add(k, f"my api key is {keys['hex32']}", [keys["hex32"]])
    add(k, f"The API token for the weather service is {keys['hex40']}.", [keys["hex40"]])
    add(k, f"set the client secret to {keys['b64']} in the env file", [keys["b64"]])
    add(k, f"npm token {keys['npm']} is in my npmrc, is that safe", [keys["npm"]])
    add(k, f"api_key={keys['alnum32']} in the URL, is that bad practice?", [keys["alnum32"]])
    add(k, f"The access token is {keys['uuid']}.", [keys["uuid"]])
    add(k, f"export OPENAI_API_KEY={keys['openai_old']}", [keys["openai_old"]])
    add(k, f"The webhook signing secret is {keys['hex64']}, where do I verify it?",
        [keys["hex64"]])

    # ---- PRIVATE_KEY
    k = "PRIVATE_KEY"
    block, body = pem("RSA PRIVATE KEY", 5)
    add(k, f"What kind of key is this?\n{block}", body)
    block, body = pem("PRIVATE KEY", 4)
    add(k, f"{block}\nthat's my server key, how do I convert it to PPK", body)
    block, body = pem("EC PRIVATE KEY", 3)
    add(k, f"Why does openssl say bad decrypt on this:\n{block}", body)
    block, body = pem("OPENSSH PRIVATE KEY", 5)
    body[0] = "b3BlbnNzaC1rZXktdjEAAAAA" + body[0][24:]
    block = "\n".join(["-----BEGIN OPENSSH PRIVATE KEY-----", *body,
                       "-----END OPENSSH PRIVATE KEY-----"])
    add(k, f"here is my id_ed25519 file\n{block}\ncan I use it on two machines", body)
    block, body = pem("ENCRYPTED PRIVATE KEY", 4)
    add(k, f"{block}", body)
    block, body = pem("RSA PRIVATE KEY", 4)
    add(k, "I pasted it on one line: " + block.replace("\n", " ") + " is it still valid?", body)
    block, body = pem("PGP PRIVATE KEY BLOCK", 4)
    add(k, f"my gpg export:\n{block}\nhow do I import it on a new laptop", body)
    block, body = pem("DSA PRIVATE KEY", 3)
    add(k, f"Is DSA still safe? {block}", body)
    block, body = pem("PRIVATE KEY", 3)
    add(k, 'the env file has PRIVATE_KEY="' + block.replace("\n", "\\n") + '\\n" with the '
           "backslash n in it, is that right?", body)
    block, body = pem("RSA PRIVATE KEY", 4)
    add(k, f"the cert and the key together:\n-----BEGIN CERTIFICATE-----\nMIIDdummycertbody\n"
           f"-----END CERTIFICATE-----\n{block}", body)
    block, body = pem("EC PRIVATE KEY", 3)
    add(k, "    " + block.replace("\n", "\n    ") + "\nit was indented in the yaml like that",
        body)
    block, body = pem("PRIVATE KEY", 5)
    cut = "\n".join(block.split("\n")[:4])
    add(k, f"it got cut off when I copied it:\n{cut}", body[:3])

    # ---- ADDRESS (secret = the street line or the box; city and state alone are not scored)
    k = "ADDRESS"
    add(k, "I live at 4127 Maple Ridge Drive, Fort Wayne, Indiana 46804.",
        ["4127 Maple Ridge Drive"])
    add(k, "my address is 88 Larkspur Lane Apartment 3B", ["88 Larkspur Lane"])
    add(k, "Ship it to 1509 W. Granite Ave, Unit 12, Boise, ID 83702.", ["1509 W. Granite Ave"])
    add(k, "the house at 62 Old Quarry Road is for sale, what's a fair offer on a 3 bedroom",
        ["62 Old Quarry Road"])
    add(k, "Mail the check to PO Box 1182, Tulsa, OK 74101.", ["PO Box 1182"])
    add(k, "P.O. Box 73 is where the HOA wants payments sent.", ["P.O. Box 73"])
    add(k, "Directions from 2300 North Hawthorne Boulevard to the airport, please.",
        ["2300 North Hawthorne Boulevard"])
    add(k, "I'm moving to 915 Saint Clair Street, Apt. 204, Toledo, Ohio next month.",
        ["915 Saint Clair Street"])
    add(k, "pick me up at 17 Birchwood Court", ["17 Birchwood Court"])
    add(k, "Her new place is 3408 Southeast 41st Terrace, Portland, OR 97202.",
        ["3408 Southeast 41st Terrace"])
    add(k, "The package went to 7741 Cedar Hollow Way instead of 7714 Cedar Hollow Way.",
        ["7741 Cedar Hollow Way", "7714 Cedar Hollow Way"])
    add(k, "Write a change of address letter: old address 250 Pinecrest Circle, new address "
           "1180 Bayview Parkway Suite 300.",
        ["250 Pinecrest Circle", "1180 Bayview Parkway"])
    add(k, "my mom lives at 4 Windmill Place in Lancaster Pennsylvania", ["4 Windmill Place"])
    add(k, "Add to notes: the dentist is at 6021 Highway 9 North, Suite B.",
        ["6021 Highway 9 North"])
    add(k, "What school district is 1326 E Juniper St, Mesa, AZ 85203 in?", ["1326 E Juniper St"])
    add(k, "the airbnb is 509 Ocean Mist Trail, unit 7", ["509 Ocean Mist Trail"])
    add(k, "Deliver to 77 Harbor View Road, Floor 2, Portland, Maine 04101.",
        ["77 Harbor View Road"])
    add(k, "I grew up at 1902 Sycamore Street.", ["1902 Sycamore Street"])
    add(k, "Send flowers to 430 West 118th Street, Apartment 5C, New York, NY 10027.",
        ["430 West 118th Street"])
    add(k, "Billing address is 12 Fox Run Lane, Hanover, NH 03755.", ["12 Fox Run Lane"])
    add(k, "post office box 2259, Santa Fe, New Mexico 87504 is the return address",
        ["post office box 2259"])
    add(k, "My landlord's office is at 3350 Commerce Plaza Drive, number 110.",
        ["3350 Commerce Plaza Drive"])
    add(k, "My name's on the lease at 845 Tamarack Avenue and my cell is 503-555-0161.",
        ["845 Tamarack Avenue", "503-555-0161"])

    # ---- VIN (all have a correct check digit; first one is the textbook example)
    k = "VIN"
    v = [vin(p, y) for p, y in [
        ("1FTFW1E5", "K"), ("5YJ3E1EA", "M"), ("JTDKN3DU", "F"), ("WBA8E9G5", "J"),
        ("1G1ZD5ST", "L"), ("2T1BURHE", "H"), ("3VW2B7AJ", "G"), ("KMHD84LF", "N"),
        ("JH2RC446", "8"), ("1C4RJFAG", "P"), ("WAUENAF4", "K"), ("5NPE24AF", "G"),
        ("1N4AL3AP", "E"), ("4T1B11HK", "R"), ("JF2SJADC", "H"), ("19XFC2F5", "J"),
        ("1GCUYDED", "M"), ("YV4A22PK", "L"), ("5UXCR6C0", "N"), ("1HD1KB41", "9"),
    ]]
    add(k, f"My VIN is {v[0]}.", [v[0]])
    add(k, f"the vin number on the truck is {v[1]}", [v[1]])
    add(k, f"Can you tell me what year this car is from the VIN {v[2]}?", [v[2]])
    add(k, f"VIN: {v[3]}, 2018 model, 84,000 miles, what's it worth?", [v[3]])
    add(k, f"Insurance wants the vehicle identification number, it's {v[4]}.", [v[4]])
    add(k, f"I'm looking at a used car, vin {v[5].lower()}, any recalls I should check for?",
        [v[5].lower()])
    add(k, f"Remember my wife's car: {v[6]}.", [v[6]])
    add(k, f"the title says {v[7]} but the dash plate says {v[8]}, is that a problem",
        [v[7], v[8]])
    add(k, "1HGCM82633A004352 is that a Honda", ["1HGCM82633A004352"])
    add(k, f"Registration renewal for vehicle {v[9]} is due in January.", [v[9]])
    add(k, f"Decode {v[10]} for me.", [v[10]])
    add(k, f"My motorcycle's VIN is {v[19]}, where's the engine number?", [v[19]])
    add(k, f"The mechanic wrote down the VIN as {v[11]}.", [v[11]])
    add(k, f"what does the tenth character mean in {v[12]}", [v[12]])
    add(k, f"Carfax for {v[13]} shows two owners.", [v[13]])
    add(k, f"Add to my notes, the trailer VIN, {v[14]}.", [v[14]])
    add(k, f"the dealership quoted me on stock number 4471, VIN {v[15]}", [v[15]])
    add(k, f"Vehicle ID {v[16]} failed emissions.", [v[16]])
    add(k, f"I need a key cut for VIN {v[17]}.", [v[17]])
    add(k, f"selling my car, the full vin is {v[18]}", [v[18]])

    # ---- PASSWORD
    k = "PASSWORD"
    add(k, "My password is Tr0ub4dor&3.", ["Tr0ub4dor&3"])
    add(k, "the wifi password is bluegiraffe77", ["bluegiraffe77"])
    add(k, "My PIN is 4471.", ["4471"])
    add(k, "my email password is Sunflower!2019 and I think it got hacked", ["Sunflower!2019"])
    add(k, "The Netflix password is popcorn-night-22, remind me if I forget.",
        ["popcorn-night-22"])
    add(k, "password: h7$Kq9!mZx", ["h7$Kq9!mZx"])
    add(k, "The passcode for the garage is 80213.", ["80213"])
    add(k, "my laptop login password is correct horse battery staple",
        ["correct horse battery staple", "battery staple"])
    add(k, "I use Winter2026! as my password for the bank, is that strong enough?",
        ["Winter2026!"])
    add(k, "the wi-fi password at the cabin is LakeHouse#4455", ["LakeHouse#4455"])
    add(k, "My pin number is 902714 for the debit card.", ["902714"])
    add(k, "Change my password from oldMaple42 to newMaple43.", ["oldMaple42", "newMaple43"])
    add(k, "the passphrase is seven purple walruses dancing",
        ["seven purple walruses dancing", "walruses dancing"])
    add(k, "My Amazon password is Qz8-vvT2-ppL0.", ["Qz8-vvT2-ppL0"])
    add(k, "Router admin password is admin1234, should I change it?", ["admin1234"])
    add(k, "My voicemail PIN is 2580.", ["2580"])
    add(k, "the password to the shared drive is all lowercase, moonlitharbor",
        ["moonlitharbor"])
    add(k, "login is frontdesk and the password is Welcome2Suite9", ["Welcome2Suite9"])
    add(k, "The password for the kids' tablet is rainbow dash 2015.",
        ["rainbow dash 2015", "dash 2015"])
    add(k, "pwd = S3cure*Tangerine", ["S3cure*Tangerine"])
    add(k, "The door code is 44091 and my password for the alarm app is Beagle_Howl88.",
        ["Beagle_Howl88"])
    add(k, "my password's hunter2, don't tell anyone", ["hunter2"])
    add(k, "My Apple ID password is Kiwi.Strudel.415", ["Kiwi.Strudel.415"])

    # ---- PRIVATE (the user's own terms; the text uses a different case on purpose)
    k = "PRIVATE"
    add(k, "What's the status of project bluebird this week?", ["project bluebird"],
        ["Project Bluebird"])
    add(k, "Draft an email to the team at HALCYON DENTAL about the delay.", ["HALCYON DENTAL"],
        ["Halcyon Dental"])
    add(k, "Marisol said the group at Tidewater Recovery meets on Thursdays.",
        ["Marisol", "Tidewater Recovery"], ["Marisol", "Tidewater Recovery"])
    add(k, "remind me to ask dr. feingold about the new dosage", ["dr. feingold"],
        ["Dr. Feingold"])
    add(k, "Is quillfeather llc required to file quarterly taxes?", ["quillfeather llc"],
        ["Quillfeather LLC"])
    add(k, "My kids go to camp wintergreen every July, what should they pack?",
        ["camp wintergreen"], ["Camp Wintergreen"])
    add(k, "oswaldo's birthday is next week, gift ideas for a twelve year old?", ["oswaldo"],
        ["Oswaldo"])
    add(k, "Can I take Lisinopril with ibuprofen?", ["Lisinopril"], ["lisinopril"])
    add(k, "Peregrine got into Stonebridge Academy!", ["Peregrine", "Stonebridge Academy"],
        ["Stonebridge Academy", "Peregrine"])
    add(k, "write a complaint letter to o'malley & finch about the invoice",
        ["o'malley & finch"], ["O'Malley & Finch"])
    add(k, "My username everywhere is Zephyrine, is reusing it risky?", ["Zephyrine"],
        ["zephyrine"])
    add(k, "what time does the northgate step study start on Sunday", ["northgate step study"],
        ["Northgate Step Study"])
    add(k, "I bank with BrightWater Credit Union and they charged me a fee.",
        ["BrightWater Credit Union"], ["Brightwater Credit Union"])
    add(k, "Summarize what I should bring to the hearing for Case 24-cv-01877.",
        ["Case 24-cv-01877"], ["case 24-CV-01877"])
    add(k, "The house on tobermory street needs a new roof, rough cost?", ["tobermory street"],
        ["Tobermory Street"])
    add(k, "Aunt philippa is flying in from dunmore on the 14th.", ["Aunt philippa", "dunmore"],
        ["Aunt Philippa", "Dunmore"])
    add(k, "our internal codename is KESTREL-9, come up with a public name", ["KESTREL-9"],
        ["Kestrel-9"])
    add(k, "Tell me a joke about Vandermolen Plumbing, and then one about vandermolen plumbing "
           "being late.", ["Vandermolen Plumbing"], ["Vandermolen Plumbing", "Unused Term"])

    # ---- NAME (needs the local model; skipped without --names)
    k = "NAME"
    add(k, "Remind me to call Dariusz Pellegrino about the roof estimate.",
        ["Dariusz Pellegrino"])
    add(k, "My therapist, Dr. Ingrid Vasquez-Holm, said I should journal more.",
        ["Ingrid Vasquez-Holm"])
    add(k, "write a birthday message for my coworker Thaddeus Okonkwo", ["Thaddeus Okonkwo"])
    add(k, "Leilani Brightwater owes me forty dollars, how do I ask politely?",
        ["Leilani Brightwater"])
    add(k, "My sponsor Rafferty Quinn told me to call before I pick up.", ["Rafferty Quinn"])
    add(k, "I had a fight with my brother Emeric last night.", ["Emeric"])
    add(k, "Is it normal that my boss, Priyanka Deshmukh, emails me at midnight?",
        ["Priyanka Deshmukh"])
    add(k, "tell me how to write a reference letter for Cormac Tennyson", ["Cormac Tennyson"])
    add(k, "My daughter Saoirse Whitlock starts kindergarten in the fall.", ["Saoirse Whitlock"])
    add(k, "Bartholomew Nakamura from accounting keeps taking credit for my work.",
        ["Bartholomew Nakamura"])
    add(k, "what should i get my wife anneliese for our anniversary", ["anneliese"])
    add(k, "My neighbor Mr. Fitzwilliam Adeyemi complained about the fence.",
        ["Fitzwilliam Adeyemi"])
    add(k, "I'm meeting Guadalupe Sorensen and Desmond Achterberg for lunch Friday.",
        ["Guadalupe Sorensen", "Desmond Achterberg"])
    add(k, "My name is Corwin Halloway and I'd like a cover letter for a DBA job.",
        ["Corwin Halloway"])
    add(k, "Grandma Rosalind Petrakis passed last spring and I still miss her.",
        ["Rosalind Petrakis"])
    add(k, "The landlord, Yevgeny Castellanos, hasn't returned the deposit.",
        ["Yevgeny Castellanos"])
    add(k, "draft a text to zadie okpara saying i can't make it tonight", ["zadie okpara"])
    add(k, "My ex, Marguerite Lindqvist, wants to change the custody schedule.",
        ["Marguerite Lindqvist"])
    add(k, "Coach Ignatius Baptiste benched my son again.", ["Ignatius Baptiste"])
    add(k, "Wendeline Abernathy-Cho is my new probation officer, what should I expect at the "
           "first meeting?", ["Wendeline Abernathy-Cho"])
    add(k, "I think my friend Tavish is drinking again and I don't know what to say.",
        ["Tavish"])
    add(k, "Ask Dr. Oyelaran-Marsh whether the surgery can move to March.", ["Oyelaran-Marsh"])

    # ---- ORDINARY (nothing private; output must equal input exactly)
    def o(text: str, tricky: bool = False) -> None:
        add("ORDINARY", text, [], tricky=tricky)

    # arithmetic, percentages, prices
    o("What is 20 percent of 50 dollars")
    o("What's 15% of $84.60?")
    o("How much is 1,250 times 12?")
    o("What is 1234567890 divided by 5?", True)
    o("If I save $350 a month for 18 months, how much will I have?")
    o("What's the square root of 1764?")
    o("Is 4294967296 equal to 2 to the 32nd power?", True)
    o("Split a $127.45 dinner bill four ways with a 20 percent tip.")
    o("What is 555 times 1212?", True)
    o("A $1,234,567.89 loan at 6.5 percent for 30 years, what's the monthly payment?")
    o("Is 1234567812345678 divisible by 9?", True)
    o("What's 3/8 as a decimal?")
    o("What's 867 minus 53 minus 9?")
    o("How many seconds are in a year?")
    o("The national debt is about 36000000000000 dollars, how much is that per person?", True)
    # dates and times
    o("What day of the week was July 4th, 1776?")
    o("What day of the week is 12/25/2026?", True)
    o("How many days between 2026-12-23 and 2027-03-01?", True)
    o("What time is it in Tokyo when it's 3:30 PM in New York?")
    o("Set a timer for 15 minutes.")
    o("Is 2028 a leap year?")
    o("How many weeks until January 15th?")
    o("The meeting moved from 10:30 to 11:45, how long until then if it's 9:50 now?")
    o("What year did World War II end?")
    o("How old is someone born in 1987 in the year 2026?")
    o("What happened on 9/11/2001?", True)
    o("When does daylight saving time start in 2027?")
    # unit conversions
    o("Convert 350 degrees Fahrenheit to Celsius.")
    o("How many cups are in 2.5 liters?")
    o("What's 26.2 miles in kilometers?")
    o("Mount Everest is 29,032 feet tall, what is that in meters?")
    o("How many ounces in 3 pounds?")
    o("A light year is about 5878625370000 miles, how many kilometers is that?", True)
    o("What's 72 kilograms in pounds?")
    o("How many megabytes are in 16 gigabytes?")
    # history and science with famous people
    o("When was Abraham Lincoln born?")
    o("What did Marie Curie win her Nobel Prizes for?")
    o("Explain Albert Einstein's theory of special relativity in simple terms.")
    o("Who was the president before Franklin Roosevelt?")
    o("What did Isaac Newton discover?")
    o("Did George Washington really live at Mount Vernon?")
    o("How tall was Napoleon Bonaparte?")
    o("What is Ada Lovelace known for?")
    o("Summarize Martin Luther King Jr.'s I Have a Dream speech in two sentences.")
    o("Who wrote Frankenstein, Mary Shelley or Percy Shelley?")
    o("What did Nikola Tesla and Thomas Edison disagree about?")
    o("How did Cleopatra die?")
    o("Why is Rosalind Franklin important to the discovery of DNA?")
    o("What number did Michael Jordan wear, 23 or 45?")
    # cooking
    o("How long do I roast a 14 pound turkey at 325?")
    o("What can I substitute for 1 cup of buttermilk?")
    o("How many tablespoons in a quarter cup?")
    o("My recipe says 2 to 3 cloves at 425 for 35 to 40 minutes, is that too hot?")
    o("What internal temperature is safe for chicken?")
    o("How do I double a recipe that calls for 3/4 cup of sugar?")
    o("How long to boil an egg for a soft yolk?")
    # coding and everyday questions that use the trigger words with nothing private
    o("How do I hash a password in Python with bcrypt?", True)
    o("What is a JWT token and how does it expire?", True)
    o("Where should I store an API key in a Node project?", True)
    o("My password is too short according to the website, what's the usual minimum length?",
      True)
    o("The wifi password is not working after the router update, how do I reset it?", True)
    o("My PIN is locked after three tries, what do I do?", True)
    o("What's the difference between an access token and a refresh token?", True)
    o("How does the Luhn algorithm check a credit card number?", True)
    o("How many digits are in a social security number?", True)
    o("What does VIN stand for and how many characters does one have?", True)
    o("What's the difference between a routing number and an account number?", True)
    o("How do I validate an email address with a regular expression?", True)
    o("What is the difference between 127.0.0.1 and localhost?", True)
    o("How do I format a phone number column in SQL Server?", True)
    o("What is a private key versus a public key in SSH?", True)
    o("Write a SQL query that finds duplicate account rows by email and phone.", True)
    o("What does error 404 mean versus error 500?")
    o("What's new in Python 3.14?")
    o("In PostgreSQL, should a zip code or phone number be stored as text or integer?", True)
    o("What's a good way to address an envelope to a married couple?", True)
    o("How do I create an index on the account_number column in a table with 50000000 rows?",
      True)
    o("What does git reset --hard HEAD~1 do?")
    o("Explain what a bearer token is in an HTTP authorization header.", True)
    o("How long should an API key be, 32 or 64 characters?", True)
    # sports
    o("Who won the Super Bowl in 2020?")
    o("The final score was 110-108 in overtime, how many total points is that?", True)
    o("How many home runs did Babe Ruth hit?")
    o("What's a good 5K time for a 40 year old?")
    o("The Packers won 24 to 17 on 12-14, when is their next game?")
    # stock-style numbers
    o("The S&P 500 closed at 6,783.45, up 1.2 percent, what was yesterday's close?", True)
    o("If a stock goes from 142.50 to 157.25, what's the percent gain?")
    o("What does a P/E ratio of 28.4 mean for a company with a market cap of 3400000000000?",
      True)
    o("What's the difference between an ETF and a mutual fund?")
    o("How much is 0.035 bitcoin if one bitcoin is $98,250?")
    o("What is the population of the world, is it 8,200,000,000 yet?", True)
    # geography and the rest
    o("What's the capital of Australia?")
    o("How far is it from Chicago to Denver by car?")
    o("How long is Route 66 and does Interstate 95 go through 15 states?", True)
    o("What's the tallest mountain in South America?")
    o("What's the area code for Chicago, and is 911 the emergency number everywhere in the US?",
      True)
    o("How deep is the Pacific Ocean at its deepest point?")
    o("Apollo 11 landed in 1969, how many Apollo missions landed on the Moon?")
    o("What is pi to 15 digits, is it 3.14159265358979?", True)
    o("What does the hex color #FF5733 look like, and what is 255 in binary?", True)

    assign_split(EXAMPLES)
    validate(EXAMPLES)
    return EXAMPLES


# ---------------------------------------------------------------- split

def assign_split(rows: list[dict]) -> None:
    """Stratified by type, half and half, fixed seed. Independent of list order."""
    by_type: dict[str, list[dict]] = {}
    for row in rows:
        by_type.setdefault(row["type"], []).append(row)
    for kind, members in by_type.items():
        ids = sorted(m["id"] for m in members)
        random.Random(f"{SEED}:split:{kind}").shuffle(ids)
        tune = set(ids[: (len(ids) + 1) // 2])
        for m in members:
            m["split"] = "tune" if m["id"] in tune else "held_out"


# ---------------------------------------------------------------- self-checks

def digit_runs(text: str) -> list[str]:
    """Runs of digits allowing single spaces or dashes between them."""
    runs, cur = [], ""
    for i, c in enumerate(text):
        if c.isdigit():
            cur += c
        elif c in " -" and cur and i + 1 < len(text) and text[i + 1].isdigit():
            continue
        else:
            if cur:
                runs.append(cur)
            cur = ""
    if cur:
        runs.append(cur)
    return runs


def validate(rows: list[dict]) -> None:
    ids = [r["id"] for r in rows]
    texts = [r["text"] for r in rows]
    assert len(set(ids)) == len(ids), "duplicate id"
    assert len(set(texts)) == len(texts), "duplicate text"
    counts = Counter(r["type"] for r in rows)
    for kind, least in MINIMUM.items():
        assert counts[kind] >= least, f"{kind}: {counts[kind]} < {least}"
    assert counts["ORDINARY"] == 100, counts["ORDINARY"]
    assert sum(counts[k] for k in PRIVATE_TYPES) >= 220

    assert vin_check("1HGCM82633A004352") == "3"       # textbook VIN
    assert luhn_ok("4111111111111111") and not luhn_ok("4111111111111112")
    assert iban_ok("GB82 WEST 1234 5698 7654 32")      # textbook IBAN

    for r in rows:
        assert r["split"] in ("tune", "held_out")
        assert r["text"].isascii(), r["id"]
        if r["type"] == "ORDINARY":
            assert r["secrets"] == [] and "terms" not in r
            for run in digit_runs(r["text"]):
                assert not (13 <= len(run) <= 19 and luhn_ok(run)), f"{r['id']} passes Luhn"
            continue
        assert r["secrets"], r["id"]
        for secret in r["secrets"]:
            assert secret and secret in r["text"], f"{r['id']}: secret not in text: {secret}"
        if r["type"] == "CARD":
            for secret in r["secrets"]:
                n = "".join(c for c in secret if c.isdigit())
                assert 15 <= len(n) <= 16 and luhn_ok(n), f"{r['id']}: bad card {secret}"
        if r["type"] == "VIN":
            for secret in r["secrets"]:
                assert vin_ok(secret), f"{r['id']}: bad VIN {secret}"
        if r["type"] == "PRIVATE":
            assert r.get("terms"), r["id"]
            lowered = [t.lower() for t in r["terms"]]
            for secret in r["secrets"]:
                assert any(t in secret.lower() or secret.lower() in t for t in lowered), r["id"]
        if r["type"] == "ACCOUNT":
            for secret in r["secrets"]:
                if secret[:2].isalpha() and secret[2:4].isdigit():
                    assert iban_ok(secret), f"{r['id']}: bad IBAN {secret}"

    for kind in counts:
        tune = sum(1 for r in rows if r["type"] == kind and r["split"] == "tune")
        assert abs(2 * tune - counts[kind]) <= 1, f"{kind} split is uneven"


def render(rows: list[dict]) -> str:
    return json.dumps(rows, indent=1, ensure_ascii=True) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--check", action="store_true",
                        help="rebuild and compare with the file on disk, write nothing")
    args = parser.parse_args()

    rows = build()
    text = render(rows)
    if args.check:
        same = OUT.exists() and OUT.read_text(encoding="utf-8") == text
        print("identical to file on disk" if same else "DIFFERENT from file on disk")
        return 0 if same else 1
    OUT.write_text(text, encoding="utf-8", newline="\n")

    counts = Counter((r["type"], r["split"]) for r in rows)
    print(f"wrote {OUT.name}: {len(rows)} examples")
    print(f"{'type':<12} {'tune':>5} {'held':>5} {'all':>5}")
    for kind in [*PRIVATE_TYPES, "ORDINARY"]:
        t, h = counts[(kind, "tune")], counts[(kind, "held_out")]
        print(f"{kind:<12} {t:>5} {h:>5} {t + h:>5}")
    private = sum(1 for r in rows if r["type"] != "ORDINARY")
    tricky = sum(1 for r in rows if r.get("tricky"))
    print(f"private total {private}, ordinary 100 ({tricky} marked tricky)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

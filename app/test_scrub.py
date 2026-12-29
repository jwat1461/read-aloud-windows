"""Silent tests for the scrubber: invented details only, no model, no network."""

from __future__ import annotations

import ast
import json
import queue
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import claude_chat
import scrub
import settings
import voice_commands as vc
from claude_chat import ClaudeChat
from local_chat import LocalChat
from scrub import Scrubber
from voice_control import VoiceControl

APP = Path(__file__).parent


def scrubbed(text: str, **kwargs) -> str:
    return Scrubber(**kwargs).scrub(text)


class PatternTests(unittest.TestCase):
    def check(self, text: str, secret: str, label: str) -> None:
        out = scrubbed(text)
        self.assertNotIn(secret, out, text)
        self.assertIn(f"[{label}_1]", out, text)

    def test_emails(self) -> None:
        self.check("send it to pat.doe+work@example.org today", "pat.doe+work@example.org", "EMAIL")
        self.check("my email is pat doe at example dot com", "pat doe at example dot com", "EMAIL")

    def test_phones(self) -> None:
        for phone in ("555-867-5309", "(555) 867-5309", "555.867.5309", "+1 555 867 5309",
                      "5558675309", "867-5309"):
            self.check(f"call me on {phone} after lunch", phone, "PHONE")

    def test_ssns(self) -> None:
        self.check("my social is 078-05-1120 okay", "078-05-1120", "SSN")
        self.check("social security number 078 05 1120", "078 05 1120", "SSN")
        self.check("my ssn is 078051120", "078051120", "SSN")

    def test_cards_need_a_valid_check_digit(self) -> None:
        self.check("the card is 4111 1111 1111 1111 exp soon", "4111 1111 1111 1111", "CARD")
        self.check("card 5500-0000-0000-0004", "5500-0000-0000-0004", "CARD")
        self.check("amex 378282246310005", "378282246310005", "CARD")
        self.assertNotIn("[CARD", scrubbed("order number 4111 1111 1111 1112 shipped"))

    def test_bank_and_account_numbers_near_account_words(self) -> None:
        self.check("my checking account number is 000123456789", "000123456789", "ACCOUNT")
        self.check("routing number 021000021 for the wire", "021000021", "ACCOUNT")
        self.check("the account ending in 4821 was charged", "4821", "ACCOUNT")
        self.check("IBAN GB29NWBK60161331926819", "GB29NWBK60161331926819", "ACCOUNT")

    def test_api_keys_and_tokens(self) -> None:
        for key in ("sk-ant-api03-AbCdEfGhIjKlMnOpQrStUvWxYz0123456789",
                    "ghp_AbCdEfGhIjKlMnOpQrStUvWxYz0123456789",
                    "AKIAIOSFODNN7EXAMPLE",
                    # made up; built in two pieces so secret scanners don't flag the file
                    "xoxb-" + "123456789012-abcdefghijklmnop",
                    "eyJhbGciOiJIUzI1NiJ9.eyJzdWIiOiIxMjM0NTY3ODkwIn0.abcDEF123456ghiJKL"):
            self.check(f"here is the thing {key} use it", key, "KEY")
        self.check("the api key is 9f8e7d6c5b4a39281706f5e4d3c2b1a0", "9f8e7d6c5b4a39281706f5e4d3c2b1a0",
                   "KEY")

    def test_private_key_blocks(self) -> None:
        block = ("-----BEGIN RSA PRIVATE KEY-----\nMIIEinventedinventedinvented\n"
                 "-----END RSA PRIVATE KEY-----")
        out = scrubbed(f"what is wrong with\n{block}\nthanks")
        self.assertNotIn("MIIE", out)
        self.assertIn("[PRIVATE_KEY_1]", out)
        self.assertTrue(out.endswith("thanks"))

    def test_street_addresses(self) -> None:
        self.check("I live at 742 Evergreen Terrace now", "742 Evergreen Terrace", "ADDRESS")
        self.check("ship to 1600 North Elm Street, Apt 4B, Springfield, IL 62704 please",
                   "1600 North Elm Street, Apt 4B, Springfield, IL 62704", "ADDRESS")
        self.check("mail goes to PO Box 1234", "PO Box 1234", "ADDRESS")

    def test_vins(self) -> None:
        self.check("the VIN is 1HGCM82633A004352 on the title", "1HGCM82633A004352", "VIN")

    def test_passwords_stated_in_speech(self) -> None:
        self.check("my password is hunter2 for the wifi", "hunter2", "PASSWORD")
        self.check("the wifi password is BlueHorse99", "BlueHorse99", "PASSWORD")
        self.check("my PIN is 4821", "4821", "PASSWORD")
        self.check('the passphrase is "correct horse battery staple" okay',
                   "correct horse battery staple", "PASSWORD")


class TunedPatternTests(unittest.TestCase):
    """Shapes the tuning half of the eval showed were missed (other values here)."""

    def gone(self, text: str, *secrets: str) -> None:
        out = scrubbed(text)
        for secret in secrets:
            self.assertNotIn(secret, out, text)

    def test_phones_from_other_countries_and_cues_after_the_number(self) -> None:
        self.gone("her Paris line is +33 1 42 68 53 00 I think", "1 42 68 53 00")
        self.gone("ring +61 2 9374 4000 tomorrow", "2 9374 4000")
        self.gone("put 3125550188 in as his mobile", "3125550188")

    def test_account_numbers_with_letters(self) -> None:
        self.gone("my policy number is QX4-771902 with them", "QX4-771902")
        self.gone("member id: AB1234567", "AB1234567")

    def test_keys_named_as_keys(self) -> None:
        self.gone("the test key is sk_test_Zq81LmNoP44rStUv", "sk_test_Zq81LmNoP44rStUv")
        self.gone("my deploy key is dk9A77bQx2LmP0", "dk9A77bQx2LmP0")

    def test_private_key_blocks_of_every_kind(self) -> None:
        pgp = ("-----BEGIN PGP PRIVATE KEY BLOCK-----\nlQOYBGinventedAAA+bbb/ccc\n"
               "-----END PGP PRIVATE KEY BLOCK-----")
        out = scrubbed(f"import this {pgp} please")
        self.assertEqual(out, "import this [PRIVATE_KEY_1] please")
        literal = pgp.replace("\n", "\\n")
        self.assertEqual(scrubbed(f"import this {literal} please"),
                         "import this [PRIVATE_KEY_1] please")
        cut = "-----BEGIN OPENSSH PRIVATE KEY-----\nb3BlbnNzaC1rZXktinventedAAAA\nAAAAB3NzaC1inventedBBBB"
        out = scrubbed(f"why does this fail {cut}")
        self.assertNotIn("b3Blbn", out)
        self.assertNotIn("AAAAB3", out)

    def test_highways_and_spelled_out_post_office_boxes(self) -> None:
        self.gone("the shop is at 410 Route 66 West now", "410 Route 66 West")
        self.gone("send it to 88 County Road 12", "88 County Road 12")
        self.gone("post office box 771 is where it goes", "post office box 771")
        self.gone("I am at 12 Oak Street North today", "12 Oak Street North")

    def test_passwords_said_other_ways(self) -> None:
        self.gone("I use Autumn2025? as my password for email", "Autumn2025?")
        self.gone("switch the password from redFox11 to redFox12 please", "redFox11", "redFox12")
        self.gone("the passphrase is nine green otters singing", "nine green otters singing")
        self.gone("the wifi password is all uppercase, STARLITBAY", "STARLITBAY")
        self.gone("my password's tiger77, keep it quiet", "tiger77")
        self.gone("tiger77 is my password", "tiger77")

    def test_spoken_emails_with_dots_in_the_name(self) -> None:
        self.gone("write to rosa dot lind at example dot org", "rosa", "lind", "example")

    def test_questions_about_these_things_stay_as_they_are(self) -> None:
        for text in ("what is 3125550188 divided by 4",
                     "which is my password manager of choice",
                     "this is my password problem again",
                     "take Route 66 west for 12 miles",
                     "should I use a passphrase as my password",
                     "change my password from time to time, is that wise",
                     "the key is to practice every day",
                     "what is the key to a 2048 game"):
            self.assertEqual(scrubbed(text), text)


class ReviewTests(unittest.TestCase):
    """What the read-only review proved against the first version."""

    def gone(self, text: str, *secrets: str, **kwargs) -> None:
        out = scrubbed(text, **kwargs)
        for secret in secrets:
            self.assertNotIn(secret, out, text)

    def test_overlapping_finds_are_merged_not_dropped(self) -> None:
        self.gone("My SSN is 078-05-1120 Please drive safely", "078-05", "1120")
        self.gone("call 555-867-5309 Main Street office", "555-867", "5309")

    def test_spoken_passwords_of_several_words(self) -> None:
        self.gone("my passphrase is correct horse battery staple", "horse battery staple")
        self.gone("the wifi password is blue horse 99", "blue", "horse 99")
        self.gone("my password is Summer 2024!", "Summer", "2024!")
        self.gone("my password is my dogs name Rex123", "Rex123")
        self.gone("use the password hunter2 to log in", "hunter2")
        self.gone("my password, hunter2, is weak", "hunter2")
        self.assertEqual(scrubbed("my password is hunter2 for the wifi"),
                         "my password is [PASSWORD_1] for the wifi")

    def test_the_name_check_does_not_hold_up_new_chat(self) -> None:
        release = threading.Event()

        def slow(text: str) -> list[str]:
            release.wait(5)
            return []

        box = Scrubber(names=slow)
        worker = threading.Thread(target=box.scrub, args=("ask Dana",))
        worker.start()
        time.sleep(0.05)
        started = time.monotonic()
        box.clear()
        box.restore("[EMAIL_1]")
        waited = time.monotonic() - started
        release.set()
        worker.join()
        self.assertLess(waited, 0.2)

    def test_ordinary_numbers_the_review_found_changed(self) -> None:
        for text in (
            "what is the largest number, 2147483647 or 4294967295",
            "my savings is 150000 dollars",
            "In 2025 my loan was 300000 dollars",
            "the customer count was 2000000",
            "policy 2024 2025 changes",
            "social media had 123456789 users",
            "the secret is 12/25/2026",
            "PIN is 4 digits",
            "the password is twelve characters long",
            "what are the 10 Best Way to learn SQL",
            "Chapter 12 The Long Way home",
            "who is at example dot com",
            "my password is expiring soon",
            "in 1969 Abbey Road was released",
        ):
            self.assertEqual(scrubbed(text), text)

    def test_a_hidden_value_does_not_spread_to_ordinary_words(self) -> None:
        box = Scrubber(names=lambda text: ["May", "Will"] if "May" in text else [])
        box.scrub("tell May and Will I said hi")
        text = "what will the weather be, and may I ask why"
        self.assertEqual(box.scrub(text), text)
        box = Scrubber()
        box.scrub("the card ending in 2026 was charged")
        self.assertEqual(box.scrub("how many days until December 25, 2026"),
                         "how many days until December 25, 2026")

    def test_more_shapes_of_the_listed_types(self) -> None:
        self.gone("my address is 742 evergreen terrace", "742 evergreen terrace")
        self.gone("5558675309 is my cell", "5558675309")
        self.gone("078051120 is my social", "078051120")
        self.gone("my number is 867 5309", "867 5309")
        self.gone("account number 1234 5678 9012 3456 7890 1234", "1234 5678", "7890 1234")
        self.gone("pat underscore doe at example dot com", "pat", "doe")
        self.gone("the vin is 1hgcm82633a004352", "1hgcm82633a004352")
        self.gone("are the bluebirds late, and Blue Bird too", "bluebirds", "Blue Bird",
                  terms=["blue bird", "bluebird"])

    def test_a_placeholder_written_loosely_is_still_restored(self) -> None:
        box = Scrubber()
        box.scrub("write to pat@example.org")
        self.assertEqual(box.restore("Email EMAIL_1, then (EMAIL_1) and [EMAIL 1]."),
                         "Email pat@example.org, then (pat@example.org) and pat@example.org.")
        self.assertEqual(box.restore("see EMAIL_7 and STEP_1"), "see EMAIL_7 and STEP_1")


class AfterHeldOutTests(unittest.TestCase):
    """Shapes the held-out half missed. Fixed afterwards; that score stands as it was."""

    def gone(self, text: str, *secrets: str) -> None:
        out = scrubbed(text)
        for secret in secrets:
            self.assertNotIn(secret, out, text)

    def test_a_routing_number_a_few_words_later(self) -> None:
        self.gone("the routing number printed on my check, 021000021, is that right", "021000021")

    def test_keys_and_passwords_written_as_assignments(self) -> None:
        self.gone("secret_access_key = Qx7/abCdEfGh+IjKlMnOp/QrStUvWx12YzAb", "Qx7/abCdEfGh")
        self.gone("api_key=Lm4nOpQrStUvWxYz0123AbCd in the query string", "Lm4nOpQrStUvWxYz0123AbCd")
        self.gone("pwd = M0ss*Lantern", "M0ss*Lantern")
        self.gone("PASSWORD: opensesame!", "opensesame!")

    def test_a_second_address_in_the_same_sentence(self) -> None:
        self.gone("it went to 12 Birch Hollow Way instead of 21 Birch Hollow Way",
                  "12 Birch Hollow Way", "21 Birch Hollow Way")

    def test_passwords_with_a_place_or_a_plain_first_word(self) -> None:
        self.gone("the wifi password at the lake house is Pine#Cone88", "Pine#Cone88")
        self.gone("my work login password is correct orange turtle lamp", "orange turtle lamp")

    def test_talk_about_assignments_and_passwords_stays(self) -> None:
        for text in ("my password is not working at all today",
                     "my password is too short for this site",
                     "set key = value in the config file",
                     "what does token = null mean in this code"):
            self.assertEqual(scrubbed(text), text)


class SecondReviewTests(unittest.TestCase):
    """What the second read-only review proved."""

    def gone(self, text: str, *secrets: str) -> None:
        out = scrubbed(text)
        for secret in secrets:
            self.assertNotIn(secret, out, text)

    def test_the_word_is_inside_another_word_is_not_a_joiner(self) -> None:
        self.gone("I set the password to swordfish", "swordfis")
        self.gone("change the password for the bank to Paris2024x now", "Paris")
        text = "What is the password to this website?"
        self.assertEqual(scrubbed(text), text)

    def test_ordinary_words_in_a_reply_are_not_restored(self) -> None:
        box = Scrubber()
        box.scrub("my api key is sk-abcdefghij0123456789, email dana@example.com, "
                  "my password is hunter2, call 305-555-0142")
        for reply in ("Press key 1 on the keypad", "Send email 1 today",
                      "Type your new password 1 more time", "Hold the phone 1 inch away",
                      "Step 1, then Version 2, then TODO_1"):
            self.assertEqual(box.restore(reply), reply)
        self.assertEqual(box.restore("write EMAIL_1 or [email_1] or [EMAIL 1]"),
                         "write dana@example.com or dana@example.com or dana@example.com")

    def test_more_ways_of_saying_private_things(self) -> None:
        self.gone("my email is jsmith at gmail.com", "jsmith")
        self.gone("change my password to hunter2", "hunter2")
        self.gone("my password will be hunter2", "hunter2")
        self.gone("log in with hunter2 as password", "hunter2")
        self.gone("our passwords are tiger7 and lion8", "tiger7", "lion8")
        self.gone("pwd=abc123", "abc123")
        self.gone("passwd: tiger7", "tiger7")
        self.gone("my pin is 44 17", "44", "17")
        self.gone("my card number is 4111 1111 1111 1112", "1111 1112")
        self.gone("the card is 4111, 1111, 1111, 1111", "1111, 1111")
        self.gone("the account number is z93-263181", "z93-263181")
        self.gone("send the package to 12 oak street", "12 oak street")
        self.gone("secret=correcthorsebattery", "correcthorsebattery")
        self.gone("the api key is ABCD-EFGH-IJKL-MNOP", "ABCD-EFGH")

    def test_everyday_questions_the_second_review_found_changed(self) -> None:
        for text in (
            "The warranty ends in 2027",
            "The customer has no idea the price is 1999",
            "My battery is at 50 percent by the way",
            "The team is at 5 wins in a row",
            "In 1926 Route 66 opened",
            "top 10 Wall Street movies",
            "3 of 9 Supreme Court justices",
            "is there a phone for 800-1200 dollars",
            "What is 100 200 3000 added together",
            "I like to shop at amazon dot com",
            "Is a JWT token base64-encoded",
            "Which key is ctrl+shift+f12",
            "My password was stolen last week",
            "should I lengthen my password from 8 to 16 characters",
            "is AES-256 good for my password database",
            "Is Swift 5 2023 or 2024",
        ):
            self.assertEqual(scrubbed(text), text)

    def test_a_long_token_named_without_is_and_a_place_that_is_somewhere(self) -> None:
        self.gone("my deploy token dk9A77bQx2LmP0Zr41TT expired", "dk9A77bQx2LmP0Zr41TT")
        self.gone("the cabin is 12 Pine Ridge Trail, unit 3", "12 Pine Ridge Trail")

    def test_hard_everyday_questions_from_the_blind_tune_half(self) -> None:
        for text in ('in Python what does api_key = os.environ.get("API_KEY") do',
                     "why is token = getToken(user) undefined",
                     "who starred in 21 Jump Street",
                     "what's at 1600 Pennsylvania Avenue",
                     "what is at 4 Privet Drive in Harry Potter"):
            self.assertEqual(scrubbed(text), text)
        self.gone("I live at 21 Jump Street", "21 Jump Street")
        self.gone("my house is at 4 Privet Drive", "4 Privet Drive")

    def test_places_asked_about_after_the_hard_held_out_score(self) -> None:
        for text in ("where is 10 Downing Street", "what's the plot of 10 Cloverfield Lane"):
            self.assertEqual(scrubbed(text), text)
        self.gone("my office is 10 Downing Street", "10 Downing Street")

    def test_two_passwords_that_differ_only_in_case_stay_apart(self) -> None:
        box = Scrubber()
        text = "my old password is Tiger77x and my new password is tiger77x"
        out = box.scrub(text)
        self.assertIn("[PASSWORD_1]", out)
        self.assertIn("[PASSWORD_2]", out)
        self.assertEqual(box.restore(out), text)

    def test_a_known_name_in_lowercase_stays_hidden_when_the_check_is_down(self) -> None:
        replies = iter([["Dana"], OSError("down")])

        def once(text: str) -> list[str]:
            reply = next(replies)
            if isinstance(reply, Exception):
                raise reply
            return reply

        box = Scrubber(names=once)
        box.scrub("Dana called")
        self.assertEqual(box.scrub("tell dana I am late"), "tell [NAME_1] I am late")

    def test_round_trips(self) -> None:
        for text in ("write to pat@example.org about step 1 and email 1",
                     "my password is hunter2 for the wifi, phone 1 is 555-867-5309",
                     "the VIN is 1HGCM82633A004352 and my PIN is 4821",
                     "ship to 742 Evergreen Terrace, call (555) 867-5309"):
            box = Scrubber()
            self.assertEqual(box.restore(box.scrub(text)), text)


class OrdinaryTextTests(unittest.TestCase):
    def test_ordinary_numbers_dates_and_prices_arrive_unchanged(self) -> None:
        for text in (
            "What is 20 percent of 50 dollars",
            "what is 1234567 times 89",
            "how many days until December 25, 2026",
            "the meeting is on 12/25/2026 at 3:30 pm",
            "convert 72 degrees fahrenheit to celsius",
            "a house costs $450,000 at 6.5 percent over 30 years, what is the payment",
            "what happened in 1969",
            "is 4 times 250 equal to 1000",
            "how do I reset a password on Windows",
            "what makes a strong password",
            "how far is 26.2 miles in kilometers",
            "the population is 8,336,817 people",
            "what is the 3 way handshake in TCP",
            "explain what an API key is",
            "what time is it in Tokyo at 9 am Eastern",
            "[2026-12-22 23:10, session 3] You: what is the capital of France",
        ):
            self.assertEqual(scrubbed(text), text)

    def test_the_assistants_own_names_stay(self) -> None:
        names = lambda text: ["Watson", "Claude", "Dana Whitfield"]  # noqa: E731
        out = scrubbed("Watson, ask Claude to email Dana Whitfield", names=names)
        self.assertEqual(out, "Watson, ask Claude to email [NAME_1]")


class ListTests(unittest.TestCase):
    def test_my_own_terms_are_matched_without_regard_to_case(self) -> None:
        out = scrubbed("is project bluebird late, and is BLUEBIRD over budget",
                       terms=["Project Bluebird", "bluebird"])
        self.assertEqual(out, "is [PRIVATE_1] late, and is [PRIVATE_2] over budget")

    def test_a_term_inside_another_word_is_left_alone(self) -> None:
        self.assertEqual(scrubbed("the art of cartography", terms=["art"]),
                         "the [PRIVATE_1] of cartography")

    def test_blank_and_non_text_terms_are_ignored(self) -> None:
        self.assertEqual(scrubbed("nothing to hide", terms=["", "  ", None, 7]), "nothing to hide")


class NameTests(unittest.TestCase):
    def test_names_the_model_finds_are_swapped(self) -> None:
        out = scrubbed("tell Dana Whitfield that Dana is late",
                       names=lambda text: ["Dana Whitfield", "Dana"])
        self.assertEqual(out, "tell [NAME_1] that [NAME_2] is late")

    def test_a_name_heard_in_lowercase_is_still_swapped(self) -> None:
        out = scrubbed("what should i get my sister marisol", names=lambda text: ["marisol"])
        self.assertEqual(out, "what should i get my sister [NAME_1]")

    def test_a_lowercase_everyday_word_is_not_taken_for_a_name(self) -> None:
        text = "will you tell me if it may rain in june"
        self.assertEqual(scrubbed(text, names=lambda t: ["will", "may", "june"]), text)

    def test_the_model_is_shown_examples_of_public_and_private_names(self) -> None:
        connection = mock.Mock()
        connection.getresponse.return_value = SimpleNamespace(
            status=200, read=lambda: json.dumps({"message": {"content": '{"names": []}'}}).encode())
        with mock.patch("scrub.http.client.HTTPConnection", return_value=connection):
            scrub.model_names("anything", "tiny")
        messages = json.loads(connection.request.call_args.args[2])["messages"]
        self.assertGreaterEqual(len(messages), 6)
        self.assertEqual(messages[-1], {"role": "user", "content": "anything"})
        self.assertIn('"names": []', messages[2]["content"])

    def test_only_spans_that_really_appear_are_accepted(self) -> None:
        box = Scrubber(names=lambda text: ["Zed Nobody", "", 5, "x"])
        self.assertEqual(box.scrub("tell them it is late"), "tell them it is late")

    def test_a_model_that_fails_leaves_the_other_layers_working(self) -> None:
        def down(text: str) -> list[str]:
            raise OSError("ollama is not running")

        box = Scrubber(terms=["bluebird"], names=down)
        out = box.scrub("email pat@example.org about Bluebird and Dana")
        self.assertEqual(out, "email [EMAIL_1] about [PRIVATE_1] and Dana")
        self.assertFalse(box.names_ok)

    def test_names_ok_comes_back_when_the_model_does(self) -> None:
        replies = iter([OSError("down"), ["Dana"]])

        def flaky(text: str) -> list[str]:
            reply = next(replies)
            if isinstance(reply, Exception):
                raise reply
            return reply

        box = Scrubber(names=flaky)
        box.scrub("ask Dana")
        self.assertFalse(box.names_ok)
        self.assertEqual(box.scrub("ask Dana"), "ask [NAME_1]")
        self.assertTrue(box.names_ok)

    def test_a_name_found_once_is_swapped_later_without_the_model(self) -> None:
        replies = iter([["Dana"], OSError("down")])

        def once(text: str) -> list[str]:
            reply = next(replies)
            if isinstance(reply, Exception):
                raise reply
            return reply

        box = Scrubber(names=once)
        box.scrub("ask Dana")
        self.assertEqual(box.scrub("did Dana answer"), "did [NAME_1] answer")


class ModelNamesTests(unittest.TestCase):
    """The Ollama call, against a stand-in for the HTTP connection."""

    def _reply(self, payload: object, status: int = 200):
        connection = mock.Mock()
        connection.getresponse.return_value = SimpleNamespace(
            status=status, read=lambda: json.dumps(payload).encode())
        return connection

    def test_it_asks_ollama_on_this_machine_with_a_schema_and_a_4_second_limit(self) -> None:
        connection = self._reply({"message": {"content": '{"names": ["Dana Whitfield"]}'}})
        with mock.patch("scrub.http.client.HTTPConnection", return_value=connection) as opened:
            self.assertEqual(scrub.model_names("tell Dana Whitfield", "tiny"), ["Dana Whitfield"])
        host, port = opened.call_args.args
        self.assertEqual((host, port), ("127.0.0.1", 11434))
        self.assertLessEqual(opened.call_args.kwargs["timeout"], 4)
        body = json.loads(connection.request.call_args.args[2])
        self.assertEqual(body["model"], "tiny")
        self.assertEqual(body["format"]["properties"]["names"]["type"], "array")
        self.assertFalse(body["stream"])

    def test_a_bad_reply_raises_rather_than_passing_as_no_names(self) -> None:
        for payload in ({"message": {"content": "not json"}}, {"error": "no such model"},
                        {"message": {"content": '{"names": "Dana"}'}}):
            with mock.patch("scrub.http.client.HTTPConnection",
                            return_value=self._reply(payload)):
                with self.assertRaises(OSError):
                    scrub.model_names("tell Dana", "tiny")


class ConversationTests(unittest.TestCase):
    def test_placeholders_stay_the_same_through_one_conversation(self) -> None:
        box = Scrubber()
        first = box.scrub("write to pat@example.org")
        second = box.scrub("and cc lee@example.org, not PAT@example.org")
        self.assertEqual(first, "write to [EMAIL_1]")
        self.assertEqual(second, "and cc [EMAIL_2], not [EMAIL_1]")

    def test_the_reply_gets_the_real_details_back(self) -> None:
        box = Scrubber()
        box.scrub("write to pat@example.org or call 555-867-5309")
        reply = "I would email [EMAIL_1] first. If [email_1] is quiet, call [PHONE_1]."
        self.assertEqual(
            box.restore(reply),
            "I would email pat@example.org first. If pat@example.org is quiet, call 555-867-5309.")

    def test_a_placeholder_nobody_made_is_left_as_it_is(self) -> None:
        self.assertEqual(Scrubber().restore("see [EMAIL_9] and [NOTE_1]"), "see [EMAIL_9] and [NOTE_1]")

    def test_text_that_already_holds_a_placeholder_is_not_scrubbed_twice(self) -> None:
        box = Scrubber()
        once = box.scrub("write to pat@example.org")
        self.assertEqual(box.scrub(once), once)

    def test_new_chat_clears_the_map(self) -> None:
        box = Scrubber()
        box.scrub("write to pat@example.org")
        box.clear()
        self.assertEqual(box.restore("[EMAIL_1]"), "[EMAIL_1]")
        self.assertEqual(box.scrub("write to lee@example.org"), "write to [EMAIL_1]")

    def test_the_map_is_never_shown_by_repr_or_str(self) -> None:
        box = Scrubber(terms=["bluebird"])
        box.scrub("write to pat@example.org about bluebird")
        for shown in (repr(box), str(box)):
            self.assertNotIn("pat@example.org", shown)
            self.assertNotIn("bluebird", shown.lower())

    def test_scrub_py_writes_and_logs_nothing(self) -> None:
        tree = ast.parse((APP / "scrub.py").read_text(encoding="utf-8"))
        imported = {alias.name.split(".")[0] for node in ast.walk(tree)
                    if isinstance(node, ast.Import) for alias in node.names} | {
                        node.module.split(".")[0] for node in ast.walk(tree)
                        if isinstance(node, ast.ImportFrom) and node.module}
        self.assertLessEqual(imported, {"__future__", "http", "json", "re", "collections", "threading"})
        calls = {node.func.id for node in ast.walk(tree)
                 if isinstance(node, ast.Call) and isinstance(node.func, ast.Name)}
        self.assertFalse(calls & {"open", "print"})


class RobustnessTests(unittest.TestCase):
    def test_long_odd_input_does_not_stall(self) -> None:
        """Remembered context can be thousands of characters of anything."""
        for text in ("1-" * 10000, "1 " * 10000, "Aa " * 7000, "a at b " * 3000,
                     "a.b" * 7000, "ab12" * 5000, "x@" * 10000, "account number " * 1500):
            started = time.monotonic()
            Scrubber(terms=["fox"]).scrub(text)
            self.assertLess(time.monotonic() - started, 1.0, text[:12])

    def test_two_threads_agree_on_the_placeholders(self) -> None:
        box = Scrubber()
        texts = [f"write to person{n}@example.org" for n in range(200)]
        results: dict[int, list[str]] = {}

        def work(worker: int) -> None:
            results[worker] = [box.scrub(text) for text in texts]

        threads = [threading.Thread(target=work, args=(n,)) for n in range(4)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(results[0], results[1])
        self.assertEqual(results[0], results[3])
        self.assertEqual(len({out for out in results[0]}), 200)
        for text, out in zip(texts, results[0]):
            self.assertEqual(box.restore(out), text)


class Recorder:
    """Stands in for the `claude` command line: records what would be sent."""

    def __init__(self, reply: str = "ok") -> None:
        self.sent: list[str] = []
        self.reply = reply

    def __call__(self, command, *, input, **kwargs):  # noqa: A002
        self.sent.append(input)
        return SimpleNamespace(stdout=json.dumps(
            {"result": self.reply, "session_id": "s1", "is_error": False}))


class ChokePointTests(unittest.TestCase):
    def ask(self, chat: ClaudeChat, question: str, recorder: Recorder) -> tuple[bool, str]:
        with mock.patch("claude_chat.subprocess.run", recorder):
            chat.ask(question)
            return chat.replies.get(timeout=5)

    def chat(self, **kwargs) -> ClaudeChat:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        return ClaudeChat(["claude"], Path(folder.name), scrubber=Scrubber(**kwargs))

    def test_the_question_is_scrubbed_and_the_answer_restored(self) -> None:
        recorder = Recorder("Email [EMAIL_1] tonight.")
        ok, text = self.ask(self.chat(), "should I write to pat@example.org", recorder)
        self.assertEqual(recorder.sent, ["should I write to [EMAIL_1]"])
        self.assertEqual((ok, text), (True, "Email pat@example.org tonight."))

    def test_the_remembered_context_is_scrubbed_too(self) -> None:
        chat = self.chat(terms=["bluebird"])
        chat.background = lambda: "Summary: Bluebird ships Friday; pat@example.org owns it.\n\n"
        recorder = Recorder()
        self.ask(chat, "who owns it", recorder)
        self.assertEqual(recorder.sent,
                         ["Summary: [PRIVATE_1] ships Friday; [EMAIL_1] owns it.\n\nwho owns it"])

    def test_the_note_about_a_local_answer_is_scrubbed_too(self) -> None:
        recorder = Recorder()
        note = '(The local model answered "call 555-867-5309" with: done)\n\nwhat next'
        self.ask(self.chat(), note, recorder)
        self.assertNotIn("555-867-5309", recorder.sent[0])
        self.assertIn("[PHONE_1]", recorder.sent[0])

    def test_an_ordinary_question_arrives_unchanged(self) -> None:
        recorder = Recorder()
        self.ask(self.chat(), "What is 20 percent of 50 dollars", recorder)
        self.assertEqual(recorder.sent, ["What is 20 percent of 50 dollars"])

    def test_if_the_scrubber_raises_nothing_is_sent(self) -> None:
        chat = self.chat()
        chat.scrubber.scrub = mock.Mock(side_effect=RuntimeError("boom"))
        recorder = Recorder()
        ok, text = self.ask(chat, "write to pat@example.org", recorder)
        self.assertEqual(recorder.sent, [])
        self.assertFalse(ok)
        self.assertNotIn("pat@example.org", text)

    def test_a_chat_without_a_scrubber_cannot_be_made(self) -> None:
        chat = ClaudeChat(["claude"])
        self.assertIsInstance(chat.scrubber, Scrubber)
        with self.assertRaises(ValueError):
            ClaudeChat(["claude"], scrubber=None)

    def test_new_chat_clears_the_placeholders(self) -> None:
        chat = self.chat()
        self.ask(chat, "write to pat@example.org", Recorder())
        chat.reset()
        self.assertEqual(chat.scrubber.restore("[EMAIL_1]"), "[EMAIL_1]")

    def test_a_name_check_that_is_down_is_reported_and_the_rest_still_sent(self) -> None:
        def down(text: str) -> list[str]:
            raise OSError("no model")

        chat = self.chat(names=down)
        recorder = Recorder()
        ok, _text = self.ask(chat, "write to pat@example.org about Dana", recorder)
        self.assertTrue(ok)
        self.assertEqual(recorder.sent, ["write to [EMAIL_1] about Dana"])
        self.assertIn("name check", chat.notices.get_nowait().lower())

    def test_claude_is_told_what_the_placeholders_are(self) -> None:
        self.assertIn("[EMAIL_1]", claude_chat.SYSTEM_PROMPT)

    def test_there_is_one_way_out_to_claude(self) -> None:
        """Only claude_chat may start the command line, in one place, and that
        place takes its text from the scrubber."""
        source = (APP / "claude_chat.py").read_text(encoding="utf-8")
        tree = ast.parse(source)
        runs = [node for node in ast.walk(tree) if isinstance(node, ast.Call)
                and ast.unparse(node.func) in ("subprocess.run", "subprocess.Popen")]
        self.assertEqual(len(runs), 1)
        sent = {kw.arg: ast.unparse(kw.value) for kw in runs[0].keywords}["input"]
        self.assertEqual(sent, "safe")
        send = next(node for node in ast.walk(tree)
                    if isinstance(node, ast.FunctionDef) and node.name == "_send")
        self.assertIn(runs[0], list(ast.walk(send)))
        made = [ast.unparse(node.value) for node in ast.walk(send)
                if isinstance(node, ast.Assign) and ast.unparse(node.targets[0]) == "safe"]
        self.assertEqual(made, ["self.scrubber.scrub(text)"])
        for other in APP.glob("*.py"):
            if other.name.startswith("test_") or other.name == "claude_chat.py":
                continue
            code = other.read_text(encoding="utf-8")
            for banned in ("anthropic.com", "api.anthropic", "claude -p", 'which("claude")',
                           "which('claude')", "claude.exe", "claude.cmd"):
                self.assertNotIn(banned, code, other.name)
            other_tree = ast.parse(code)
            wrapped = {id(arg) for node in ast.walk(other_tree)
                       if isinstance(node, ast.Call) and ast.unparse(node.func) == "ClaudeChat"
                       for arg in node.args[:1] for arg in ast.walk(arg)}
            for node in ast.walk(other_tree):
                if isinstance(node, ast.Name) and node.id == "claude_command":
                    self.assertIn(id(node), wrapped,
                                  f"{other.name}: the claude command is used outside ClaudeChat")

    def test_a_question_cancelled_during_the_name_check_is_not_sent(self) -> None:
        release = threading.Event()

        def slow(text: str) -> list[str]:
            release.wait(5)
            return []

        chat = self.chat(names=slow)
        recorder = Recorder()
        with mock.patch("claude_chat.subprocess.run", recorder):
            chat.ask("write to pat@example.org")
            time.sleep(0.05)
            chat.reset()  # "new chat" while the name check is still running
            release.set()
            time.sleep(0.3)
        self.assertEqual(recorder.sent, [])
        self.assertTrue(chat.replies.empty())

    def test_a_failing_memory_still_gets_an_answer(self) -> None:
        chat = self.chat()
        chat.background = mock.Mock(side_effect=OSError("disk"))
        ok, _text = self.ask(chat, "hello there", Recorder())
        self.assertFalse(ok)


class FakeChat:
    def __init__(self) -> None:
        self.asked: list[str] = []
        self.replies: queue.Queue = queue.Queue()
        self.notices: queue.Queue = queue.Queue()
        self.available = True
        self.background = None

    def ask(self, question: str, **marks) -> None:
        self.asked.append(question)

    def cancel(self) -> None:
        pass

    def reset(self) -> None:
        pass


class LocalStaysLocalTests(unittest.TestCase):
    def control(self) -> VoiceControl:
        reader = mock.MagicMock()
        reader.prefs = {"voice_mode": "off", "chat_model": "tiny", "memory_folder": "",
                        "private_terms": ["bluebird"], "voice_debug": False}
        reader.state_name = "idle"
        with mock.patch("voice_control.claude_command", return_value=["claude"]), \
                mock.patch("voice_control.vc.load_learned", return_value={}):
            control = VoiceControl(reader)
        control.claude_open = lambda: True
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        control.chat.work_dir = Path(folder.name)
        return control

    def test_hey_watson_local_never_reaches_claude(self) -> None:
        control = self.control()
        recorder = Recorder()
        control.local = FakeChat()
        with mock.patch("claude_chat.subprocess.run", recorder):
            for prefix in ("Hey Watson, local, ", "Hey Watson local "):
                self.assertIsNotNone(vc.private_question(prefix + "anything at all", True), prefix)
            control._heard("Hey Watson, local, what is my password hunter2 for", "always")
        self.assertEqual(recorder.sent, [])
        self.assertEqual(control.local.asked, ["what is my password hunter2 for"])
        self.assertIsNotNone(vc.private_question("Hey Watson, local, anything", True))

    def test_a_private_local_answer_is_not_noted_for_claude(self) -> None:
        control = self.control()
        control.local = FakeChat()
        control.local.last_question = "what is my password"
        control._heard("Hey Watson, local, what is my password", "always")
        control._answer("Watson", True, "It is hunter2.")
        self.assertEqual(control._note, "")

    def test_when_the_scrubber_fails_the_local_model_answers_instead(self) -> None:
        control = self.control()
        control.local = FakeChat()
        control.chat.scrubber.scrub = mock.Mock(side_effect=RuntimeError("boom"))
        recorder = Recorder()
        with mock.patch("claude_chat.subprocess.run", recorder):
            control._heard("Hey Watson, should I write to pat@example.org today", "always")
            ok, text = control.chat.replies.get(timeout=5)
        control._answer("Claude", ok, text)
        self.assertEqual(recorder.sent, [])
        self.assertEqual(control.local.asked, ["should I write to pat@example.org today"])

    def test_the_note_about_a_local_answer_is_scrubbed_on_its_way_to_claude(self) -> None:
        control = self.control()
        control.local = FakeChat()
        control.local.last_question = "what is the plumber's number"
        recorder = Recorder("LOCAL: what is the plumber's number")
        with mock.patch("claude_chat.subprocess.run", recorder):
            control._heard("Hey Watson, what is the plumber's number", "always")
            control._answer("Claude", *control.chat.replies.get(timeout=5))
            control._answer("Watson", True, "It is 555-867-5309, at pat@example.org.")
            control._heard("Hey Watson, and when do they open", "always")
            control.chat.replies.get(timeout=5)
        self.assertIn("The local model answered", recorder.sent[1])
        self.assertNotIn("555-867-5309", recorder.sent[1])
        self.assertNotIn("pat@example.org", recorder.sent[1])

    def test_a_local_answer_meant_for_claude_never_sees_private_turns(self) -> None:
        seen: list[list[dict]] = []

        def send(messages: list[dict], model: str) -> str:
            seen.append(messages)
            return "fine"

        local = LocalChat("tiny", send=send)
        local.background = lambda: "PRIVATE MEMORY: the safe code is tulip"
        local.public_background = lambda: "PUBLIC MEMORY: likes tea"
        local.ask("my safe code is tulip, is that guessable", private=True)
        local.replies.get(timeout=5)
        local.ask("what is an index")
        local.replies.get(timeout=5)
        local.ask("hi there friend", for_claude=True)
        local.replies.get(timeout=5)
        told = json.dumps(seen[2])
        self.assertNotIn("tulip", told)
        self.assertIn("PUBLIC MEMORY", told)
        self.assertIn("what is an index", told)
        self.assertIn("tulip", json.dumps(seen[1]))  # its own conversation keeps everything

    def test_voice_control_marks_local_questions_for_the_local_model(self) -> None:
        control = self.control()
        calls: list[dict] = []
        control.local.ask = lambda question, **marks: calls.append(marks)
        control._ask_local("hi there", passed=True)
        control._ask_local("secret thing", passed=False, private=True)
        control._ask_local("covering for Claude", passed=False)
        self.assertEqual(calls, [{"private": False, "for_claude": True},
                                 {"private": True, "for_claude": False},
                                 {"private": False, "for_claude": True}])

    def test_only_a_local_question_shows_the_local_model_private_things(self) -> None:
        control = self.control()
        calls: list[dict] = []
        control.local.ask = lambda question, **marks: calls.append(marks)
        control.claude_open = lambda: False
        control._heard("Hey Watson, what was that code again", "always")  # Claude is closed
        self.assertEqual(calls, [{"private": False, "for_claude": True}])

    def test_fillers_before_local_still_keep_it_local(self) -> None:
        for said in ("Hey Watson, um, local, what is my pin 4417",
                     "Hey Watson, okay local what is my pin 4417",
                     "Hey Watson, keep this local, what is my pin 4417",
                     "Hey Watson, please ask the local model what is my pin 4417",
                     "Hey Watson, locally, what is my pin 4417"):
            self.assertIsNotNone(vc.private_question(said, True), said)
        self.assertIsNone(vc.private_question("Hey Watson, what local news is there", True))
        self.assertIsNone(vc.private_question("Hey Watson, find a local plumber for me", True))

    def test_calling_watson_by_name_ends_the_local_follow_up(self) -> None:
        control = self.control()
        calls: list[str] = []
        control.local.ask = lambda question, **marks: calls.append(question)
        control.chat.ask = lambda question: calls.append("CLAUDE " + question)
        control._heard("Hey Watson, local, what is my pin 4417 for", "always")
        control._heard("Hey Watson", "always")
        control._heard("what is an index in a database", "always", 1.0)
        self.assertEqual(calls[-1], "CLAUDE what is an index in a database")

    def test_voice_control_builds_the_chat_with_my_private_terms(self) -> None:
        control = self.control()
        self.assertEqual(control.chat.scrubber.scrub("is Bluebird late"), "is [PRIVATE_1] late")

    def test_the_name_check_notice_reaches_the_status_line(self) -> None:
        control = self.control()
        control.chat.notices.put("Name check is off: sent with patterns and your list only")
        control.poll()
        control.reader._set_status.assert_called_with(
            "Name check is off: sent with patterns and your list only")


class SettingsTests(unittest.TestCase):
    def load(self, stored: dict) -> dict:
        stand_in = SimpleNamespace(read_text=lambda encoding: json.dumps(stored))
        with mock.patch.object(settings, "SETTINGS_PATH", stand_in):
            return settings.load()

    def test_private_terms_default_to_none(self) -> None:
        self.assertEqual(settings.DEFAULTS["private_terms"], [])

    def test_private_terms_are_read_as_a_list_of_text(self) -> None:
        self.assertEqual(self.load({"private_terms": ["Bluebird", " ", 5, "Dana W"]})["private_terms"],
                         ["Bluebird", "Dana W"])

    def test_private_terms_that_are_not_a_list_are_rejected(self) -> None:
        self.assertEqual(self.load({"private_terms": "bluebird"})["private_terms"], [])


if __name__ == "__main__":
    unittest.main()

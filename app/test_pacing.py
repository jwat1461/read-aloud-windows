"""Tests for adaptive pace: the scorer, the SSML it becomes, and its settings.

Silent and fast. The live checks against SAPI itself are in test_engine.

    python -m unittest test_pacing -v
"""

import copy
import json
import math
import re
import tempfile
import unittest
from pathlib import Path

import pacing
import settings

CFG = settings.ADAPTIVE_PACE_DEFAULTS

# A tiny frequency table, so the scorer tests do not move when the bundled
# list is regenerated.
TABLE = {
    "the": 7.7, "cat": 4.6, "sat": 4.2, "on": 7.0, "mat": 3.6, "a": 7.4,
    "we": 6.8, "measured": 4.0, "value": 4.9, "was": 7.0, "and": 7.4,
    "it": 7.3, "is": 7.4, "study": 5.0, "results": 4.9, "report": 5.0,
    "score": 4.9, "in": 7.4, "of": 7.4, "this": 7.0, "again": 5.5,
    "happy": 5.2, "large": 5.1, "were": 6.8, "fine": 5.4, "agreed": 4.5,
    "not": 6.9, "an": 6.6, "issue": 5.0, "absent": 3.7, "residuals": 2.0,
}

PLAIN = "The cat sat on the mat and the cat was happy."
RARE = "The heteroscedasticity of the residuals was a leptokurtic nuisance."


def score(text, seen=None, config=CFG, boundary=None):
    return pacing.score_chunk(text, set() if seen is None else seen, config, boundary, TABLE)


class TermNormalization(unittest.TestCase):
    """Addendum 6: the rule, stated in normalize_term's docstring."""

    def test_lowercase_and_surrounding_punctuation(self):
        self.assertEqual(pacing.normalize_term("“Kurtosis,”"), "kurtosis")
        self.assertEqual(pacing.normalize_term("(ANOVA)"), "anova")
        self.assertEqual(pacing.normalize_term("Median."), "median")

    def test_simple_plurals_fold_onto_the_singular(self):
        for plural, singular in [("medians", "median"), ("variances", "variance"),
                                 ("studies", "study"), ("boxes", "box"),
                                 ("classes", "class"), ("matches", "match"),
                                 ("wishes", "wish"), ("quartiles", "quartile")]:
            self.assertEqual(pacing.normalize_term(plural), singular, plural)

    def test_words_that_only_look_plural_are_kept(self):
        for word in ("class", "bonus", "basis", "gas", "its"):
            self.assertEqual(pacing.normalize_term(word), word)

    def test_possessive_is_the_same_term(self):
        self.assertEqual(pacing.normalize_term("Pearson's"), "pearson")

    def test_plural_and_singular_count_as_one_term_across_chunks(self):
        seen = set()
        first = score("The kurtogram was large.", seen)
        again = score("Kurtograms were large.", seen)
        self.assertEqual(first.features.rare_first, 1)
        self.assertEqual(again.features.rare_first, 0)
        self.assertEqual(again.features.rare_repeat, 1)


class Classify(unittest.TestCase):
    def test_token_kinds(self):
        cases = {
            "0.05": "number", "1,000": "number", "95%": "number", "$4000": "number",
            "2nd": "number", "ANOVA": "acronym", "PDFs": "acronym", "σ": "symbol",
            "≤": "symbol", "x=3": "code", "snake_case": "code", "camelCase": "code",
            "os.path": "code", "f(x)": "code", "sha256": "code", "e.g": "word",
            "z-score": "word", "don't": "word", "Hello": "word",
        }
        for token, kind in cases.items():
            self.assertEqual(pacing.classify(token), kind, token)


class Scorer(unittest.TestCase):
    def test_rare_words_read_slower_than_common_ones(self):
        self.assertLess(score(RARE).multiplier, score(PLAIN).multiplier)

    def test_plain_prose_is_lifted_above_the_base_rate(self):
        self.assertGreater(score(PLAIN).multiplier, 1.0)

    def test_numbers_and_acronyms_slow_the_rate(self):
        plain = score("We measured the value and it was a report.")
        dense = score("We measured 0.05 and ANOVA was 1.96 in NIH data.")
        self.assertLess(dense.multiplier, plain.multiplier)
        self.assertTrue(dense.features.has_numbers)
        self.assertEqual(dense.features.tokens, 4)

    def test_numbers_and_acronyms_get_a_short_pause_after(self):
        text = "We measured 0.05 and ANOVA was fine."
        pace = score(text)
        after = {text[:at].split()[-1] for at, _ms in pace.breaks}
        self.assertEqual(after, {"0.05", "ANOVA"})
        self.assertTrue(all(ms == CFG["pauses_ms"]["token"] for _at, ms in pace.breaks))

    def test_no_token_pause_where_punctuation_already_pauses(self):
        pace = score("The value was 0.05, and it was 1.96.")
        self.assertEqual(pace.breaks, ())

    def test_a_rare_term_is_slowed_the_first_time_only(self):
        seen = set()
        first = score("The leptokurtosis was a mat.", seen)
        repeat = score("The leptokurtosis was a mat.", seen)
        self.assertEqual(first.features.rare_first, 1)
        self.assertEqual(repeat.features.rare_first, 0)
        self.assertEqual(repeat.features.rare_repeat, 1)
        self.assertLess(first.multiplier, repeat.multiplier)
        # A repeat reads like the same chunk with no rare word in it at all.
        self.assertAlmostEqual(repeat.multiplier, score("The cat was a mat.").multiplier)

    def test_seen_terms_are_per_read(self):
        self.assertEqual(score(RARE, set()).multiplier, score(RARE, set()).multiplier)

    def test_long_sentences_with_clauses_slow_and_lengthen_clause_pauses(self):
        short = score("The cat sat, and the cat was happy.")
        long_text = ("The cat sat on the mat, and the cat was happy on the mat; "
                     "the cat sat on the mat again, and the cat was happy again, "
                     "and the cat sat on the mat.")
        long = score(long_text)
        self.assertLess(long.multiplier, short.multiplier)
        self.assertEqual(short.breaks, ())
        self.assertGreater(len(long.breaks), 0)
        self.assertTrue(all(ms > CFG["pauses_ms"]["clause"] for _at, ms in long.breaks))

    def test_list_separators_are_not_clauses(self):
        pace = score("33; 42; 49; 53; 55; 61; 63; 67; 68; 69; 72; 73; 74; 78; 80; 81; 85; 88; 90; 91; 94; 96")
        self.assertEqual(pace.features.clauses, 0)

    def test_paragraph_and_heading_breaks_pause_before(self):
        self.assertEqual(score(PLAIN).pause_before_ms, 0)
        self.assertEqual(score(PLAIN, boundary="paragraph").pause_before_ms,
                         CFG["pauses_ms"]["paragraph"])
        self.assertEqual(score(PLAIN, boundary="heading").pause_before_ms,
                         CFG["pauses_ms"]["heading"])

    def test_clamps_at_the_low_end(self):
        cfg = copy.deepcopy(CFG)
        cfg["weights"].update(rarity=5.0, tokens=5.0)
        pace = score("The 0.05 ANOVA σ heteroscedasticity leptokurtic.", config=cfg)
        self.assertEqual(pace.clamped, "low")
        self.assertEqual(pace.multiplier, cfg["min_multiplier"])
        self.assertLess(pace.raw, cfg["min_multiplier"])

    def test_clamps_at_the_high_end(self):
        cfg = copy.deepcopy(CFG)
        cfg["weights"]["bias"] = 1.0
        pace = score(PLAIN, config=cfg)
        self.assertEqual(pace.clamped, "high")
        self.assertEqual(pace.multiplier, cfg["max_multiplier"])
        self.assertGreater(pace.raw, cfg["max_multiplier"])

    def test_signals_combine_in_log_space_once(self):
        """Addendum 4: the multiplier is exp(bias - sum of capped signals)."""
        cfg = copy.deepcopy(CFG)
        cfg["min_multiplier"], cfg["max_multiplier"] = 0.01, 4.0
        base = score("The cat sat on the mat.", config=cfg).raw
        tokens = score("The 0.05 sat on the 1.96.", config=cfg).raw
        # Every signal is capped at its weight, so nothing can go below this.
        floor = math.exp(cfg["weights"]["bias"] - sum(
            v for k, v in cfg["weights"].items() if k != "bias"))
        self.assertAlmostEqual(base, math.exp(cfg["weights"]["bias"]))
        self.assertLess(tokens, base)
        self.assertGreaterEqual(score(RARE + " 0.05 ANOVA σ; x, y, z", config=cfg).raw, floor)

    def test_deterministic(self):
        text = "The p-value was 0.05, and ANOVA agreed; heteroscedasticity was not an issue."
        runs = [score(text) for _ in range(3)]
        self.assertEqual(runs[0], runs[1])
        self.assertEqual(runs[1], runs[2])

    def test_uses_the_bundled_list_by_default(self):
        table = pacing.frequencies()
        self.assertGreater(len(table), 40_000)
        self.assertGreater(table["the"], 7.0)
        self.assertLess(pacing.zipf("heteroscedasticity"), CFG["rare_zipf"])
        self.assertGreater(pacing.zipf("z-score"), CFG["rare_zipf"])

    def test_the_bundled_list_carries_its_license(self):
        head = pacing.FREQ_PATH.read_text("utf-8").split("\n", 14)[:14]
        text = "\n".join(head)
        self.assertIn("CC BY-SA 4.0", text)
        self.assertIn("wordfreq", text)
        self.assertIn("SUBTLEX", text)


class Boundaries(unittest.TestCase):
    def test_paragraph_heading_and_nothing(self):
        source = "Intro line here.\n\nMeasures of Spread\n\nThe body starts. It goes on."
        spans = [(0, 16), (18, 36), (38, 55), (56, 68)]
        self.assertEqual(pacing.boundaries(source, spans),
                         [None, "paragraph", "heading", None])


class Steps(unittest.TestCase):
    def test_steps_at_base_three(self):
        lo, hi = CFG["min_multiplier"], CFG["max_multiplier"]
        self.assertEqual(pacing.choose_step(1.0, 3, lo, hi), 0)
        self.assertEqual(pacing.choose_step(0.80, 3, lo, hi), -2)
        self.assertEqual(pacing.choose_step(0.90, 3, lo, hi), -1)
        self.assertEqual(pacing.choose_step(1.11, 3, lo, hi), 1)
        self.assertEqual(pacing.choose_step(1.25, 3, lo, hi), 2)

    def test_five_levels_inside_the_clamp_at_base_three(self):
        lo, hi = CFG["min_multiplier"], CFG["max_multiplier"]
        levels = {pacing.choose_step(lo * (hi / lo) ** (i / 200), 3, lo, hi) for i in range(201)}
        self.assertEqual(levels, {-2, -1, 0, 1, 2})

    def test_a_step_never_lands_outside_the_bounds(self):
        lo, hi = CFG["min_multiplier"], CFG["max_multiplier"]
        for base in range(-10, 11):
            for m in (lo, 0.9, 1.0, 1.1, hi):
                step = pacing.choose_step(m, base, lo, hi)
                rate = base + step
                self.assertTrue(-10 <= rate <= 10)
                ratio = pacing.SAPI_SPEED[rate] / pacing.SAPI_SPEED[base]
                self.assertGreaterEqual(ratio, lo - pacing.STEP_TOLERANCE, (base, m))
                self.assertLessEqual(ratio, hi + pacing.STEP_TOLERANCE, (base, m))

    def test_prosody_percent_is_three_to_the_step_over_ten(self):
        self.assertEqual(pacing.prosody_open(2), "<prosody rate='+24.6%'>")
        self.assertEqual(pacing.prosody_open(-2), "<prosody rate='-19.7%'>")

    def test_breaks_are_corrected_for_rate_and_overhead(self):
        self.assertEqual(pacing._request_ms(300, 0), 245)
        self.assertEqual(pacing._request_ms(300, 3), round(245 * pacing.SAPI_SPEED[3]))


class Render(unittest.TestCase):
    TEXT = 'The p-value was 0.05 & "ANOVA" <agreed>; heteroscedasticity was absent.'

    def _check_map(self, text, rendered):
        mapped = [o for o in rendered.offsets if o >= 0]
        # Every source character appears, in order, and nothing else does.
        self.assertEqual(sorted(set(mapped)), list(range(len(text))))
        self.assertEqual(mapped, sorted(mapped))
        self.assertEqual(len(rendered.offsets), len(rendered.body))
        # The body is well-formed XML once the server wraps it.
        import xml.dom.minidom
        xml.dom.minidom.parseString(pacing.SPEAK_OPEN.format(lang="en-US") + rendered.body + "</speak>")

    def test_offset_map_covers_the_source_exactly(self):
        pace = score(self.TEXT, boundary="paragraph")
        rendered = pacing.render(self.TEXT, pace, 3, CFG, prefix="Brief:", suffix="End of brief.")
        self._check_map(self.TEXT, rendered)
        self.assertIn("<break", rendered.body)
        self.assertIn("&amp;", rendered.body)
        self.assertIn("&lt;agreed&gt;", rendered.body)

    def test_every_word_start_maps_back_to_the_same_word(self):
        pace = score(self.TEXT)
        rendered = pacing.render(self.TEXT, pace, 3, CFG)
        where = {src: pos for pos, src in rendered.progress}
        for m in re.finditer(r"\S+", self.TEXT):
            self.assertEqual(rendered.source_offset(where[m.start()]), m.start())

    def test_positions_follow_sapis_counting(self):
        """The positions SAPI reported for this exact body in the spike:
        tags count in full, entities count once inside a text run, and each
        run restarts at its raw offset."""
        text = 'aa & bb < cc dd "ee" ff'
        b = pacing.SsmlBody(text)
        for i in range(len(text)):
            if i == text.index("dd"):
                b.tag('<break time="100ms"/>')
            b.source(i)
        r = b.build()
        self.assertEqual(r.body, 'aa &amp; bb &lt; cc <break time="100ms"/>dd &quot;ee&quot; ff')
        reported = {0: "aa", 3: "&", 5: "bb", 10: "cc", 41: "dd", 45: "ee", 49: "ff"}
        for pos, word in reported.items():
            self.assertTrue(text.startswith(word, r.source_offset(pos)), (pos, word))

    def test_markup_positions_resolve_to_the_next_source_character(self):
        text = "The cat sat."
        b = pacing.SsmlBody(text)
        for i in range(4):
            b.source(i)
        b.tag("<break time='200ms'/>")
        for i in range(4, len(text)):
            b.source(i)
        r = b.build()
        self.assertEqual(r.source_offset(4), 4)   # inside the break tag
        self.assertEqual(r.source_offset(len(r.body) + 5), -1)

    def test_step_zero_has_no_prosody(self):
        cfg = copy.deepcopy(CFG)
        cfg["weights"]["bias"] = 0.0
        pace = score("The cat sat on the mat.", config=cfg)
        rendered = pacing.render("The cat sat on the mat.", pace, 3, cfg)
        self.assertEqual(rendered.step, 0)
        self.assertEqual(rendered.body, "The cat sat on the mat.")


class PacerThread(unittest.TestCase):
    PIECES = ["The cat sat.", "The leptokurtosis was 0.05.", "The cat sat again."]

    def test_the_first_chunk_goes_out_plain_and_unscored(self):
        pacer = pacing.Pacer(self.PIECES, [None] * 3, CFG, TABLE)
        kind, rendered = pacer.utterance(0, 3)
        self.assertEqual((kind, rendered), ("text", None))
        pacer.join(5)
        self.assertTrue(all(s is not None for s in pacer.scores))

    def test_later_chunks_are_paced_once_scored(self):
        pacer = pacing.Pacer(self.PIECES, [None] * 3, CFG, TABLE)
        pacer.utterance(0, 3)
        pacer.join(5)
        kind, rendered = pacer.utterance(1, 3)
        self.assertEqual(kind, "ssml")
        self.assertIn("0.05", rendered.body)

    def test_a_chunk_not_yet_scored_is_read_plain_and_counted(self):
        pacer = pacing.Pacer(self.PIECES, [None] * 3, CFG, TABLE)
        pacer._thread = object()   # started, but nothing has been scored
        self.assertEqual(pacer.utterance(2, 3), ("text", None))
        self.assertEqual(pacer.late, 1)

    def test_summary_is_numbers_only(self):
        pacer = pacing.Pacer(self.PIECES, [None] * 3, CFG, TABLE)
        pacer.utterance(0, 3)
        pacer.join(5)
        pacer.utterance(1, 3)
        summary = pacer.summary()
        self.assertEqual(summary["chunks"], 3)
        self.assertEqual(summary["scored"], 3)
        for value in summary.values():
            self.assertNotIsInstance(value, str)


class ServerContract(unittest.TestCase):
    def test_the_server_wraps_ssml_with_the_same_opener(self):
        """SpeakProgress positions are only mappable if pacing.py knows the
        exact <speak> opener speech_server.ps1 puts in front of the body."""
        script = " ".join(Path(__file__).with_name("speech_server.ps1").read_text("utf-8").split())
        before, after = pacing.SPEAK_OPEN.split("{lang}")
        expected = f'$open = "{before}" + $synth.Voice.Culture.Name + "{after}"'
        self.assertIn(expected, script)


class SettingsSection(unittest.TestCase):
    def setUp(self):
        self._real = settings.SETTINGS_PATH
        settings.SETTINGS_PATH = Path(tempfile.mkdtemp()) / "settings.json"

    def tearDown(self):
        settings.SETTINGS_PATH = self._real

    def _load(self, stored):
        settings.SETTINGS_PATH.write_text(json.dumps(stored), "utf-8")
        return settings.load()

    def test_off_by_default(self):
        self.assertFalse(settings.DEFAULTS["adaptive_pace"]["enabled"])
        self.assertEqual(settings.load()["adaptive_pace"], CFG)

    def test_a_missing_section_falls_back_to_defaults(self):
        values = self._load({"rate": 3, "voice": "x"})
        self.assertEqual(values["adaptive_pace"], CFG)
        self.assertEqual(settings.warnings, [])

    def test_bounds_are_in_settings(self):
        self.assertEqual(CFG["min_multiplier"], 0.80)
        self.assertEqual(CFG["max_multiplier"], 1.25)

    def test_a_partial_section_keeps_the_rest(self):
        values = self._load({"adaptive_pace": {"enabled": True, "weights": {"rarity": 0.5}}})
        section = values["adaptive_pace"]
        self.assertTrue(section["enabled"])
        self.assertEqual(section["weights"]["rarity"], 0.5)
        self.assertEqual(section["weights"]["tokens"], CFG["weights"]["tokens"])
        self.assertEqual(section["pauses_ms"], CFG["pauses_ms"])

    def test_pauses_under_75_ms_are_rejected(self):
        values = self._load({"adaptive_pace": {"pauses_ms": {"token": 74, "clause": 75}}})
        self.assertEqual(values["adaptive_pace"]["pauses_ms"]["token"], CFG["pauses_ms"]["token"])
        self.assertEqual(values["adaptive_pace"]["pauses_ms"]["clause"], 75)
        self.assertEqual(len(settings.warnings), 1)
        self.assertIn("pauses_ms.token", settings.warnings[0])

    def test_bad_values_are_rejected_one_key_at_a_time(self):
        values = self._load({"adaptive_pace": {
            "min_multiplier": 1.5, "max_multiplier": "fast", "rare_zipf": 3.0,
            "weights": "heavy", "saturation": {"rarity": 0},
        }})
        section = values["adaptive_pace"]
        self.assertEqual(section["min_multiplier"], CFG["min_multiplier"])
        self.assertEqual(section["max_multiplier"], CFG["max_multiplier"])
        self.assertEqual(section["rare_zipf"], 3.0)
        self.assertEqual(section["weights"], CFG["weights"])
        self.assertEqual(section["saturation"], CFG["saturation"])
        self.assertEqual(len(settings.warnings), 4)

    def test_a_section_that_is_not_an_object_is_the_defaults(self):
        values = self._load({"adaptive_pace": True})
        self.assertEqual(values["adaptive_pace"], CFG)
        self.assertEqual(len(settings.warnings), 1)


if __name__ == "__main__":
    unittest.main()

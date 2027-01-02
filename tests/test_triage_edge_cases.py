import unittest

from simulation import triage


class TriageEdgeCaseTests(unittest.TestCase):
    """Routine messages must survive encode/decode unchanged, whatever they contain."""

    CASES = [
        "",
        "hello",
        "नमस्ते, see you at 5 🙂",
        "x" * 500,
        "line one\nline two\ttabbed",
        # too short for zlib to shrink, so they go on air uncompressed
        "hi",
        "ok",
        "Z",
        "🙂",
    ]

    def test_routine_roundtrip(self):
        for text in self.CASES:
            with self.subTest(text=text[:20]):
                r = triage.encode(text)
                self.assertNotEqual(r.intent, triage.INTENT_SOS)
                self.assertEqual(triage.decode(r.encoded), text)

    def test_roundtrip_with_slm_disabled(self):
        for text in self.CASES + list(triage.EMERGENCY_CORPUS[:3]):
            with self.subTest(text=text[:20]):
                r = triage.encode(text, slm_enabled=False)
                self.assertEqual(triage.decode(r.encoded), text)

    def test_repetitive_text_is_compressed(self):
        text = "meet at the library " * 20
        r = triage.encode(text)
        self.assertLess(len(r.encoded), len(text.encode("utf-8")))

    def test_people_count_is_capped_at_one_byte(self):
        self.assertEqual(triage._people_count("999 people stranded near gate"), 255)

    def test_people_count_reads_number_words(self):
        self.assertEqual(triage._people_count("Two people trapped under the stairs"), 2)
        self.assertEqual(triage._people_count("SOS, twelve students stranded near the gate"), 12)
        self.assertEqual(triage._people_count("one person unconscious"), 1)
        # "someone" / "anyone" contain "one" but are not a count
        self.assertEqual(triage._people_count("someone injured near block B"), 0)
        r = triage.encode("SOS fire, three people trapped and bleeding")
        self.assertIn("people=3", triage.decode(r.encoded))

    def test_people_count_reads_a_single_person(self):
        # "1 person" and "1 student" used to count as nobody, so the SOS went out without
        # saying anyone was there, while "2 people" was carried.
        self.assertEqual(triage._people_count("SOS 1 person trapped under the stairs"), 1)
        self.assertEqual(triage._people_count("1 student unconscious near block B"), 1)
        self.assertEqual(triage._people_count("12 students stranded"), 12)
        r = triage.encode("Help! 1 person trapped in the collapsed building, bleeding badly!")
        self.assertEqual(r.intent, triage.INTENT_SOS)
        self.assertIn("people=1", triage.decode(r.encoded))

    def test_empty_blob_decodes_to_empty_string(self):
        self.assertEqual(triage.decode(b""), "")

    def test_truncated_sos_packet_decodes_without_crashing(self):
        # The mesh radio drops bytes; a clipped SOS packet must still yield a partial alert,
        # not raise IndexError.
        full = triage.encode("SOS fire, 3 people trapped and bleeding").encoded
        self.assertIn("people=3", triage.decode(full))
        for cut in range(1, len(full)):
            out = triage.decode(full[:cut])
            self.assertTrue(out.startswith("EMERGENCY_SOS:"), f"len {cut}: {out!r}")
        # A header that claims more tokens than survived is clamped to what is there.
        self.assertEqual(triage.decode(bytes([0x82, 9, 1])), "EMERGENCY_SOS: SOS")


class MedicalAttackTests(unittest.TestCase):
    """'heart attack' and friends are medical, not violence."""

    def test_heart_attack_is_not_violence(self):
        for text in ("My dad is having a heart attack, need a doctor",
                     "panic attack in room 12, please come",
                     "Asthma attack near the gym, she can't breathe"):
            with self.subTest(text=text):
                _, _, tokens = triage.classify(text)
                self.assertNotIn("VIOLENCE", tokens)

    def test_heart_attack_still_medical(self):
        _, _, tokens = triage.classify("heart attack at the canteen")
        self.assertIn("MEDICAL", tokens)

    def test_real_attack_still_violence(self):
        for text in ("someone is attacking people with a knife", "heart attack and a gun attack outside"):
            with self.subTest(text=text):
                _, _, tokens = triage.classify(text)
                self.assertIn("VIOLENCE", tokens)

    def test_stems_match_only_at_the_start_of_a_word(self):
        # "begun" holds "gun": substring search read it as a weapon.
        for text in ("The lecture has begun, come to hall 2", "The quiz has begun!"):
            with self.subTest(text=text):
                self.assertEqual(triage.classify(text)[2], [])
        for text, token in (("a man with a gun at the gate", "VIOLENCE"), ("gunshots near block A", "VIOLENCE"),
                            ("she is bleeding", "BLEEDING"), ("two injured", "INJURED")):
            with self.subTest(text=text):
                self.assertIn(token, triage.classify(text)[2])


if __name__ == "__main__":
    unittest.main()

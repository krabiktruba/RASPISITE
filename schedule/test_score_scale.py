"""Перевод баллов в пятибалльную оценку (Django не нужен)."""

import unittest

from schedule import score_scale as scale


class FivePointTests(unittest.TestCase):
    def test_bounds(self):
        cases = {
            100: 5, 90: 5, 89: 4, 70: 4, 69: 3, 50: 3, 49: 2, 0: 2,
        }

        for score, mark in cases.items():
            with self.subTest(score=score):
                self.assertEqual(scale.five_point(score), mark)

    def test_no_score(self):
        self.assertIsNone(scale.five_point(None))
        self.assertIsNone(scale.five_point(""))
        self.assertIsNone(scale.five_point("abc"))
        self.assertIsNone(scale.five_point(True))

    def test_numbers_as_text_and_floats(self):
        self.assertEqual(scale.five_point("92"), 5)
        self.assertEqual(scale.five_point(69.9), 3)

    def test_words_and_text(self):
        self.assertEqual(scale.five_word(75), "хорошо")
        self.assertEqual(scale.five_word(None), "")
        self.assertEqual(scale.score_text(92), "92 из 100 (5, отлично)")
        self.assertEqual(scale.score_text(None), "")


if __name__ == "__main__":
    unittest.main()

"""Настройки сайта: проверка значений, границы оценок, архив (раунд 85). Без Django."""

import unittest
from unittest import mock

from schedule import archive_names, score_scale, site_settings


class DefaultsTests(unittest.TestCase):
    def test_every_default_is_inside_its_limits(self):
        for definition in site_settings.DEFINITIONS:
            self.assertLessEqual(definition.low, definition.default, definition.key)
            self.assertLessEqual(definition.default, definition.high, definition.key)

    def test_keys_are_unique_and_short(self):
        keys = [definition.key for definition in site_settings.DEFINITIONS]

        self.assertEqual(len(keys), len(set(keys)))
        self.assertTrue(all(len(key) <= 40 for key in keys))

    def test_the_old_values_stay_the_defaults(self):
        self.assertEqual(site_settings.BY_KEY["move_window_days"].default, 14)
        self.assertEqual(site_settings.BY_KEY["mark_edit_days"].default, 0)
        self.assertEqual(
            [site_settings.BY_KEY[key].default
             for key in ("five_5_from", "five_4_from", "five_3_from")],
            [90, 70, 50],
        )

    def test_everything_has_text_for_the_page(self):
        for definition in site_settings.DEFINITIONS:
            self.assertTrue(definition.label and definition.hint and definition.section)


class ValidateTests(unittest.TestCase):
    def test_empty_fields_mean_standard(self):
        self.assertEqual(site_settings.validate({}), ({}, {}))
        self.assertEqual(site_settings.validate({"move_window_days": "  "}), ({}, {}))

    def test_a_good_value(self):
        values, errors = site_settings.validate({"move_window_days": " 30 "})

        self.assertEqual(values, {"move_window_days": 30})
        self.assertEqual(errors, {})

    def test_junk_and_range(self):
        _, errors = site_settings.validate(
            {"move_window_days": "abc", "archive_years": "0", "mark_edit_days": "-1"}
        )

        self.assertEqual(set(errors), {"move_window_days", "archive_years", "mark_edit_days"})
        self.assertIn("От 1 до 75", errors["archive_years"])

    def test_decimal_is_not_a_whole_number(self):
        _, errors = site_settings.validate({"move_window_days": "1.5"})

        self.assertIn("move_window_days", errors)

    def test_bounds_must_decrease(self):
        _, errors = site_settings.validate(
            {"five_5_from": "60", "five_4_from": "70", "five_3_from": "50"}
        )

        self.assertIn("five_4_from", errors)

    def test_one_changed_bound_is_checked_against_the_standard_ones(self):
        _, errors = site_settings.validate({"five_3_from": "75"})

        self.assertIn("five_4_from", errors)

        _, errors = site_settings.validate({"five_3_from": "60"})

        self.assertEqual(errors, {})

    def test_equal_bounds_are_refused(self):
        _, errors = site_settings.validate(
            {"five_5_from": "80", "five_4_from": "80", "five_3_from": "50"}
        )

        self.assertTrue(errors)


class BoundsTests(unittest.TestCase):
    def setUp(self):
        self.addCleanup(setattr, score_scale, "bounds_provider", None)

    def test_without_a_provider_the_defaults_work(self):
        self.assertEqual(score_scale.five_point(90), 5)
        self.assertEqual(score_scale.five_point(89.9), 4)
        self.assertEqual(score_scale.five_point(49), 2)

    def test_the_provider_changes_the_scale(self):
        score_scale.bounds_provider = lambda: ((85, 5), (65, 4), (45, 3))

        self.assertEqual(score_scale.five_point(85), 5)
        self.assertEqual(score_scale.five_point(84), 4)
        self.assertEqual(score_scale.five_point(45), 3)
        self.assertEqual(score_scale.five_point(44), 2)

    def test_connect_uses_the_site_settings(self):
        values = {"five_5_from": 95, "five_4_from": 75, "five_3_from": 55}

        with mock.patch.object(site_settings, "_stored", return_value=values):
            site_settings.connect()

            self.assertEqual(site_settings.bounds(), ((95, 5), (75, 4), (55, 3)))
            self.assertEqual(score_scale.five_point(94), 4)

    def test_a_broken_stored_set_falls_back_to_the_defaults(self):
        values = {"five_5_from": 50, "five_4_from": 70, "five_3_from": 90}

        with mock.patch.object(site_settings, "_stored", return_value=values):
            self.assertEqual(site_settings.bounds(), score_scale.DEFAULT_BOUNDS)


class GetTests(unittest.TestCase):
    def test_a_stored_value_wins(self):
        with mock.patch.object(site_settings, "_stored", return_value={"archive_years": 7}):
            self.assertEqual(site_settings.get("archive_years"), 7)

    def test_a_missing_or_out_of_range_value_is_the_default(self):
        with mock.patch.object(
            site_settings, "_stored", return_value={"archive_years": 999}
        ):
            self.assertEqual(site_settings.get("archive_years"), 5)
            self.assertEqual(site_settings.get("move_window_days"), 14)

    def test_an_unknown_key_is_an_error(self):
        with self.assertRaises(KeyError):
            site_settings.get("nope")


class GraduatedNameTests(unittest.TestCase):
    def test_the_year_is_read_from_the_name(self):
        self.assertEqual(archive_names.graduated_year("ПО-407 (вып. 2027)"), 2027)
        self.assertEqual(archive_names.graduated_year("ПО-407 (вып. 2027) "), 2027)

    def test_ordinary_names_have_no_year(self):
        for name in ("ПО-407", "", None, "ПО-407 (вып. 27)", "(вып. 2027) ПО-407"):
            self.assertIsNone(archive_names.graduated_year(name), name)

    def test_keep_until(self):
        self.assertEqual(archive_names.keep_until(2027, 5), 2032)


if __name__ == "__main__":
    unittest.main()

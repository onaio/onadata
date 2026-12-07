# -*- coding: utf-8 -*-
"""Tests for onadata.libs.stepup.fields."""

from django.test import SimpleTestCase

from onadata.libs.stepup.fields import str_field


class StrFieldTestCase(SimpleTestCase):
    """str_field reads one stripped string value from request parameters."""

    def test_string_is_stripped(self):
        """A string value comes back without surrounding whitespace."""
        self.assertEqual(str_field({"code": " 123456 "}, "code"), "123456")

    def test_an_integer_is_read_as_its_text(self):
        """A JSON number, such as a TOTP code, reads as its digits."""
        self.assertEqual(str_field({"code": 123456}, "code"), "123456")

    def test_absent_and_non_string_values_are_empty(self):
        """An absent key, null, bool, float, list or object reads as empty."""
        for value in (None, True, False, 1.5, ["a"], {"a": 1}):
            with self.subTest(value=value):
                self.assertEqual(str_field({"code": value}, "code"), "")
        self.assertEqual(str_field({}, "code"), "")

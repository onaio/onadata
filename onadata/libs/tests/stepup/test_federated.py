# -*- coding: utf-8 -*-
"""Tests for onadata.libs.stepup.federated."""

from unittest.mock import patch

from django.core.exceptions import ImproperlyConfigured
from django.test import SimpleTestCase

from oidc.utils import CacheWriteFailed

from onadata.libs.stepup.federated import START_FAILURES, start_step_up

BUILD = "onadata.libs.stepup.federated.build_step_up_url"


class _User:
    pk = 42


class StartStepUpTestCase(SimpleTestCase):
    """start_step_up hands the provider call what the callback needs."""

    def test_passes_audience_and_user_through_the_state(self):
        """The audience and user pk travel in the context; the result is returned."""
        with patch(BUILD, return_value=("https://idp/authorize", "s1")) as build:
            result = start_step_up("kc", "delete-account", _User())
        build.assert_called_once_with(
            "kc", context={"audience": "delete-account", "user_pk": 42}
        )
        self.assertEqual(result, ("https://idp/authorize", "s1"))

    def test_provider_failures_propagate_as_start_failures(self):
        """Each provider failure reaches the caller and is one it catches."""
        for error in (
            ValueError(),
            KeyError("STEP_UP"),
            TypeError(),
            ImproperlyConfigured(),
            CacheWriteFailed(),
        ):
            with self.subTest(error=type(error).__name__):
                with patch(BUILD, side_effect=error):
                    with self.assertRaises(START_FAILURES):
                        start_step_up("kc", "delete-account", _User())

    def test_start_failures_do_not_cover_unexpected_errors(self):
        """An unrelated error is not swallowed as a start failure."""
        self.assertNotIsInstance(RuntimeError(), START_FAILURES)

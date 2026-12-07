# -*- coding: utf-8 -*-
"""Tests for onadata.libs.stepup.sentry."""

from django.test import SimpleTestCase

from onadata.libs.stepup.sentry import FILTERED, scrub_step_up_secrets


def _event(**request):
    return {"message": "boom", "request": request}


class ScrubStepUpSecretsTestCase(SimpleTestCase):
    """The before_send hook drops step-up secrets and keeps everything else."""

    def test_grant_header_is_filtered_in_any_case(self):
        """The grant header is filtered whatever its case; others are kept."""
        event = _event(
            headers={"x-step-up-grant": "live-grant", "Accept": "application/json"}
        )
        result = scrub_step_up_secrets(event, {})
        self.assertEqual(result["request"]["headers"]["x-step-up-grant"], FILTERED)
        self.assertEqual(result["request"]["headers"]["Accept"], "application/json")

    def test_secret_query_values_are_filtered(self):
        """code, state and grant in the query string are filtered."""
        event = _event(query_string="code=123456&state=abc&grant=g&page=2")
        result = scrub_step_up_secrets(event, {})
        query = result["request"]["query_string"]
        for secret in ("123456", "abc", "=g&"):
            self.assertNotIn(secret, query)
        self.assertIn("page=2", query)

    def test_secret_body_values_are_filtered(self):
        """code, state and grant in a parsed body are filtered."""
        event = _event(data={"code": "123456", "grant": "g", "name": "kept"})
        result = scrub_step_up_secrets(event, {})
        self.assertEqual(
            result["request"]["data"],
            {"code": FILTERED, "grant": FILTERED, "name": "kept"},
        )

    def test_event_without_secrets_is_unchanged(self):
        """An event with no request, or with a raw body, passes through as is."""
        plain = {"message": "boom"}
        raw = _event(headers={"Accept": "*/*"}, data="raw body", query_string="")
        self.assertEqual(scrub_step_up_secrets(plain, {}), {"message": "boom"})
        self.assertEqual(
            scrub_step_up_secrets(raw, {}),
            _event(headers={"Accept": "*/*"}, data="raw body", query_string=""),
        )

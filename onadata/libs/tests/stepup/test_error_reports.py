# -*- coding: utf-8 -*-
"""Tests for onadata.libs.stepup.error_reports."""

from django.test import RequestFactory, SimpleTestCase
from django.test.utils import override_settings

from rest_framework.request import Request

from onadata.libs.stepup.error_reports import StepUpExceptionReporterFilter


class TestStepUpExceptionReporterFilter(SimpleTestCase):
    """The filter also covers the DRF ``Request`` a viewset frame holds."""

    @override_settings(DEBUG=False)
    def test_a_drf_request_is_shown_without_the_callback_code(self):
        """A DRF ``Request`` local shows its path but not the code."""
        http_request = RequestFactory().get("/callback", {"code": "authz-code-7d1e"})

        shown = str(
            StepUpExceptionReporterFilter().cleanse_special_types(
                http_request, Request(http_request)
            )
        )

        self.assertIn("/callback", shown)
        self.assertNotIn("authz-code-7d1e", shown)

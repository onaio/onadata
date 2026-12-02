# -*- coding: utf-8 -*-
"""Error reports that hide the credentials the step-up callback receives."""

from oidc.error_reports import CallbackExceptionReporterFilter
from rest_framework.request import Request


class StepUpExceptionReporterFilter(CallbackExceptionReporterFilter):
    """Also hides them in a DRF ``Request`` in the traceback.

    A DRF ``Request`` is not an ``HttpRequest``, so the parent filter shows its
    ``repr``, which carries the full query.
    """

    def cleanse_special_types(self, request, value):
        if isinstance(value, Request):
            value = value._request  # pylint: disable=protected-access
        return super().cleanse_special_types(request, value)

# -*- coding: utf-8 -*-
"""Keep step-up secrets out of Sentry events.

Sentry filters only standard credential headers. Set
``before_send=scrub_step_up_secrets`` in ``sentry_sdk.init`` so a live grant,
code or state on a failed request does not reach Sentry.
"""

from urllib.parse import parse_qsl, urlencode

FILTERED = "[Filtered]"
GRANT_HEADER_NAME = "x-step-up-grant"
HIDDEN_FIELDS = frozenset({"code", "state", "grant"})


def _scrub_headers(headers):
    return {
        name: FILTERED if name.lower() == GRANT_HEADER_NAME else value
        for name, value in headers.items()
    }


def _scrub_fields(data):
    return {
        name: FILTERED if name in HIDDEN_FIELDS else value
        for name, value in data.items()
    }


def _scrub_query(query_string):
    pairs = parse_qsl(query_string, keep_blank_values=True)
    return urlencode(
        [(name, FILTERED if name in HIDDEN_FIELDS else value) for name, value in pairs]
    )


def scrub_step_up_secrets(event, hint):  # pylint: disable=unused-argument
    """A Sentry ``before_send`` hook that filters step-up secrets."""
    request = event.get("request")
    if not isinstance(request, dict):
        return event
    scrubbed = dict(request)
    if isinstance(request.get("headers"), dict):
        scrubbed["headers"] = _scrub_headers(request["headers"])
    if isinstance(request.get("data"), dict):
        scrubbed["data"] = _scrub_fields(request["data"])
    if isinstance(request.get("query_string"), str) and request["query_string"]:
        scrubbed["query_string"] = _scrub_query(request["query_string"])
    return {**event, "request": scrubbed}

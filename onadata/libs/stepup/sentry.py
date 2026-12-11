# -*- coding: utf-8 -*-
"""Keep step-up secrets out of Sentry events.

Sentry filters only standard credential headers. Set
``before_send=scrub_step_up_secrets`` in ``sentry_sdk.init`` so a live grant,
code or state on a failed request, or in the local variables of an error's
frames, does not reach Sentry.
"""

from urllib.parse import parse_qsl, urlencode

FILTERED = "[Filtered]"
GRANT_HEADER_NAME = "x-step-up-grant"
HIDDEN_FIELDS = frozenset({"code", "state", "grant"})
# Local names in onadata.libs.stepup.gate that hold a presented grant.
HIDDEN_LOCALS = HIDDEN_FIELDS | {"presented", "from_body"}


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


def _hides_local(name):
    return name in HIDDEN_LOCALS or "grant" in name.lower()


def _scrub_frame(frame):
    if not isinstance(frame, dict) or not isinstance(frame.get("vars"), dict):
        return frame
    return {
        **frame,
        "vars": {
            name: FILTERED if _hides_local(str(name)) else value
            for name, value in frame["vars"].items()
        },
    }


def _scrub_stacktraces(section):
    if not isinstance(section, dict) or not isinstance(section.get("values"), list):
        return section
    values = []
    for value in section["values"]:
        stacktrace = value.get("stacktrace") if isinstance(value, dict) else None
        if isinstance(stacktrace, dict) and isinstance(stacktrace.get("frames"), list):
            frames = [_scrub_frame(frame) for frame in stacktrace["frames"]]
            value = {**value, "stacktrace": {**stacktrace, "frames": frames}}
        values.append(value)
    return {**section, "values": values}


def scrub_step_up_secrets(event, hint):  # pylint: disable=unused-argument
    """A Sentry ``before_send`` hook that filters step-up secrets."""
    event = {
        **event,
        **{
            section: _scrub_stacktraces(event[section])
            for section in ("exception", "threads")
            if section in event
        },
    }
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

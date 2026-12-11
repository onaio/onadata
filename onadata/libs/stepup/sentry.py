# -*- coding: utf-8 -*-
"""Keep step-up secrets out of Sentry events.

Sentry filters only standard credential headers. Set
``before_send=scrub_step_up_secrets`` in ``sentry_sdk.init`` so that a live
grant, code, state or nonce does not reach Sentry. The hook reads the whole
event: the request, the local variables of each frame, and the breadcrumbs.
"""

import re

FILTERED = "[Filtered]"
#: Names whose values are hidden: the OIDC callback parameters and tokens,
#: the local names in onadata.libs.stepup that hold a grant or a verifier,
#: and the TOTP seed and code. Sentry ignores ``sensitive_variables``, so
#: ``func_args``, where that decorator keeps the arguments, is hidden too.
HIDDEN_NAMES = frozenset(
    {
        "code",
        "state",
        "grant",
        "nonce",
        "sid",
        "session_state",
        "code_verifier",
        "verifier",
        "client_secret",
        "id_token",
        "id_token_hint",
        "access_token",
        "refresh_token",
        "presented",
        "from_body",
        "key",
        "bin_key",
        "token",
        "otp_token",
        "func_args",
    }
)
# A value shorter than this is hidden only under its own name. It is not
# looked for in other text, so that a word such as "published" stays.
# States, codes and grants are longer.
_MIN_SECRET_LENGTH = 16
_NAMES = "|".join(sorted(HIDDEN_NAMES))
_QUERY_PAIR = re.compile(rf"(?<![A-Za-z0-9_])({_NAMES})=[^&\s#'\"]*")
# A pair in a repr or JSON, such as {'code': ['x']} or "state": "y".
_QUOTED_PAIR = re.compile(rf"""(['"])({_NAMES})\1(\s*:\s*\[?\s*)(['"])[^'"]*\4""")
# The cache key of a step-up state ends with the state itself. With
# ``send_default_pii``, a Redis breadcrumb carries the state record after the
# key, so the rest of the text is hidden too.
_STATE_KEY = re.compile(r"(oidc:step-up[^:\s'\"]*:)[A-Za-z0-9_\-]+.*", re.DOTALL)


def _hides(name) -> bool:
    text = str(name).lower()
    return text in HIDDEN_NAMES or "grant" in text


# Common names whose values are hidden where they occur, but not looked for
# in other text, because they often hold ordinary data such as a form id.
_NOT_SEARCHED = frozenset({"key", "bin_key", "token", "otp_token", "grant_type"})


def _searched(name) -> bool:
    return _hides(name) and str(name).lower() not in _NOT_SEARCHED


def _secrets_in(value, found):
    if isinstance(value, dict):
        for name, item in value.items():
            if _searched(name) and isinstance(item, str):
                found.add(item.strip("'\""))
            _secrets_in(item, found)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _secrets_in(item, found)
    return found


def _scrub_text(text, secrets):
    # Before the found values: a state replaced in the key stops the key
    # from matching, and the record after it would stay.
    text = _STATE_KEY.sub(rf"\1{FILTERED}", text)
    for secret in secrets:
        text = text.replace(secret, FILTERED)
    text = _QUERY_PAIR.sub(rf"\1={FILTERED}", text)
    return _QUOTED_PAIR.sub(rf"\1\2\1\3\4{FILTERED}\4", text)


def _scrub(value, secrets):
    if isinstance(value, dict):
        return {
            name: FILTERED if _hides(name) else _scrub(item, secrets)
            for name, item in value.items()
        }
    if isinstance(value, list):
        return [_scrub(item, secrets) for item in value]
    if isinstance(value, tuple):
        return tuple(_scrub(item, secrets) for item in value)
    if isinstance(value, str):
        return _scrub_text(value, secrets)
    return value


def scrub_step_up_secrets(event, hint):  # pylint: disable=unused-argument
    """A Sentry ``before_send`` hook that filters step-up secrets."""
    found = _secrets_in(event, set())
    secrets = sorted(
        (secret for secret in found if len(secret) >= _MIN_SECRET_LENGTH),
        key=len,
        reverse=True,
    )
    return _scrub(event, secrets)

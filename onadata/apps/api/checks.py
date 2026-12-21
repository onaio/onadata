# -*- coding: utf-8 -*-
"""System checks for the API app."""

from collections.abc import Collection

from django.conf import settings
from django.core.cache import DEFAULT_CACHE_ALIAS, caches
from django.core.cache.backends.dummy import DummyCache
from django.core.cache.backends.filebased import FileBasedCache
from django.core.cache.backends.locmem import LocMemCache
from django.core.checks import (  # pylint: disable=redefined-builtin
    Error,
    Tags,
    Warning,
    register,
)

from cryptography.fernet import Fernet
from oauth2_provider.settings import oauth2_settings
from oauthlib.openid.connect.core.request_validator import RequestValidator

from onadata.apps.api.step_up_routes import ROUTE_AUDIENCES


@register(Tags.security)
# pylint: disable=unused-argument
def two_factor_encryption_keys_check(app_configs, **kwargs):
    """Refuse to start when two-factor is on but its keys are unusable.

    ``ENABLE_TWO_FACTOR`` and ``TWO_FACTOR_FIELD_ENCRYPTION_KEYS`` are set
    independently; with no valid key every enrolment and login would raise at
    runtime, so surface it as a startup error instead of a first-request 500.
    """
    if not getattr(settings, "ENABLE_TWO_FACTOR", False):
        return []
    keys = getattr(settings, "TWO_FACTOR_FIELD_ENCRYPTION_KEYS", None) or []
    if not keys:
        return [
            Error(
                "ENABLE_TWO_FACTOR is on but TWO_FACTOR_FIELD_ENCRYPTION_KEYS "
                "is empty.",
                hint="Set at least one Fernet key so the authenticator seed "
                "and recovery codes can be encrypted at rest.",
                id="api.E001",
            )
        ]
    errors = []
    for key in keys:
        try:
            Fernet(key)
        except (ValueError, TypeError):
            errors.append(
                Error(
                    "A TWO_FACTOR_FIELD_ENCRYPTION_KEYS entry is not a valid "
                    "Fernet key.",
                    hint="Each key must be a url-safe base64-encoded 32-byte "
                    "value, e.g. from Fernet.generate_key().",
                    id="api.E002",
                )
            )
    return errors


@register(Tags.security)
# pylint: disable=unused-argument
def two_factor_support_email_check(app_configs, **kwargs):
    """Refuse to start when two-factor is on but SUPPORT_EMAIL is unset.

    The notification emails address the owner to SUPPORT_EMAIL; without it
    ``get_two_factor_email_data`` raises, which a repeated-failure alert would
    turn into a request-time 500. Surface it as a startup error instead.
    """
    if not getattr(settings, "ENABLE_TWO_FACTOR", False):
        return []
    if not getattr(settings, "SUPPORT_EMAIL", ""):
        return [
            Error(
                "ENABLE_TWO_FACTOR is on but SUPPORT_EMAIL is unset.",
                hint="Set SUPPORT_EMAIL to the address the two-factor "
                "notification emails should point account owners to.",
                id="api.E003",
            )
        ]
    return []


@register(Tags.security)
# pylint: disable=unused-argument
def two_factor_secret_key_check(app_configs, **kwargs):
    """Refuse to start when two-factor is on but SECRET_KEY is the default.

    The remember-device cookie is signed with SECRET_KEY; the shipped default
    is public, so leaving it in place lets anyone forge a cookie that skips the
    second factor.
    """
    if not getattr(settings, "ENABLE_TWO_FACTOR", False):
        return []
    insecure_default = getattr(settings, "INSECURE_DEFAULT_SECRET_KEY", None)
    if insecure_default and settings.SECRET_KEY == insecure_default:
        return [
            Error(
                "ENABLE_TWO_FACTOR is on but SECRET_KEY is the shipped default.",
                hint="Override SECRET_KEY (e.g. from the environment); the "
                "remember-device cookie is signed with it.",
                id="api.E004",
            )
        ]
    return []


PROMPT_NONE_HOOKS = ("validate_silent_authorization", "validate_silent_login")


@register(Tags.security)
# pylint: disable=unused-argument
def oidc_prompt_none_check(app_configs, **kwargs):
    """Refuse to start when OIDC is on but the validator can't answer prompt=none.

    ``OAUTH2_VALIDATOR_CLASS`` is chosen per deployment; one that leaves
    oauthlib's silent-authentication hooks unimplemented turns every
    ``prompt=none`` request into a 500, so surface it as a startup error.
    """
    if not oauth2_settings.OIDC_ENABLED:
        return []
    validator_class = oauth2_settings.OAUTH2_VALIDATOR_CLASS
    missing = [
        hook
        for hook in PROMPT_NONE_HOOKS
        if getattr(validator_class, hook, None) is getattr(RequestValidator, hook)
    ]
    if not missing:
        return []
    return [
        Error(
            f"OAUTH2_VALIDATOR_CLASS {validator_class.__module__}."
            f"{validator_class.__qualname__} does not implement "
            f"{', '.join(missing)}.",
            hint="Include onadata.libs.authentication.OIDCPromptNoneMixin in "
            "the validator so OpenID Connect prompt=none requests are answered "
            "instead of raising a 500.",
            id="api.E005",
        )
    ]


def _grant_cache_messages():
    """Grants live in the default cache, so every worker must share it."""
    grant_cache = caches[DEFAULT_CACHE_ALIAS]
    hint = "Use a cache that all workers share, such as Redis."
    if isinstance(grant_cache, DummyCache):
        return [
            Error(
                "TWO_FACTOR_STEP_UP_ENFORCED is set but the default cache is "
                "DummyCache, so no step-up grant can be spent.",
                hint=hint,
                id="api.E007",
            )
        ]
    if isinstance(grant_cache, (LocMemCache, FileBasedCache)):
        return [
            Warning(
                "TWO_FACTOR_STEP_UP_ENFORCED is set but the default cache is "
                "local to one process or one host, so a grant from one worker "
                "can fail on another.",
                hint=hint,
                id="api.W001",
            )
        ]
    return []


def _is_audience_collection(value) -> bool:
    """A str is a collection too, and would become a set of its letters. An
    iterator is refused, because the first read in a worker would use it up."""
    return (
        isinstance(value, Collection)
        and not isinstance(value, str)
        and all(isinstance(item, str) for item in value)
    )


@register(Tags.security)
# pylint: disable=unused-argument
def step_up_enforced_check(app_configs, **kwargs):
    """Report a ``TWO_FACTOR_STEP_UP_ENFORCED`` list that cannot work.

    An Error stops ``migrate``, so a release job that migrates fails on it.
    """
    value = getattr(settings, "TWO_FACTOR_STEP_UP_ENFORCED", ())
    if not _is_audience_collection(value):
        return [
            Error(
                "TWO_FACTOR_STEP_UP_ENFORCED must be a collection of audience "
                f"names, not {value!r}.",
                hint='Use a frozenset, such as frozenset({"regenerate-api-key"}).',
                id="api.E008",
            )
        ]
    enforced = frozenset(value)
    if not enforced:
        return []
    messages = []
    unknown = sorted(enforced - ROUTE_AUDIENCES)
    if unknown:
        messages.append(
            Error(
                f"TWO_FACTOR_STEP_UP_ENFORCED lists {', '.join(map(repr, unknown))}, "
                "which no step-up route uses.",
                hint="List only audiences from onadata.apps.api.step_up_routes.",
                id="api.E006",
            )
        )
    messages.extend(_grant_cache_messages())
    if not getattr(settings, "ENABLE_TWO_FACTOR", False):
        messages.append(
            Warning(
                "TWO_FACTOR_STEP_UP_ENFORCED is set but ENABLE_TWO_FACTOR is "
                "off, so no route is gated.",
                hint="Turn on ENABLE_TWO_FACTOR, or empty the list.",
                id="api.W002",
            )
        )
    return messages

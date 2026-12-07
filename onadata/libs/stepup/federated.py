# -*- coding: utf-8 -*-
"""Start a step-up against an external identity provider.

ona-oidc owns the protocol in ``oidc.stepup``. This module sets what OnaData
carries across the redirect.
"""

from django.core.exceptions import ImproperlyConfigured

from oidc.stepup import build_step_up_url
from oidc.utils import CacheWriteFailed

#: What ``start_step_up`` raises when it cannot send the user to the provider:
#: no server carries a ``STEP_UP`` block, the one that does is malformed, or
#: the cache did not store the state. A caller answers 503 for each.
START_FAILURES = (
    ValueError,
    KeyError,
    TypeError,
    ImproperlyConfigured,
    CacheWriteFailed,
)


def start_step_up(auth_server: str, audience: str, user) -> tuple[str, str]:
    """Build the authorize URL that will prove a second factor.

    Returns ``(url, state)``. The state carries the audience and the user,
    because the callback has no other way to learn them.
    """
    return build_step_up_url(
        auth_server, context={"audience": audience, "user_pk": user.pk}
    )

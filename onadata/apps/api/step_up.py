"""Demand a step-up grant on the routes in ``STEP_UP_ROUTES``.

Check early, spend late. ``initial`` refuses a request that carries no live
grant before the action runs. The action spends the grant after its last check
that can fail, so a request that fails one of the checks before the spend
keeps its grant.

A refusal is not a failed code. It never counts toward the sign-in lockout and
never alerts the owner, so a link from another site cannot lock a user out.
"""

import logging

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from django.db import transaction
from django.utils.translation import gettext as _
from django.views.decorators.debug import sensitive_variables

from rest_framework import status
from rest_framework.response import Response

from onadata.apps.api.step_up_routes import route_for
from onadata.apps.api.viewsets.totp_viewset import (
    _has_second_factor,
    _spend_grant,
    grant_is_live,
)
from onadata.apps.messaging.constants import (
    STEP_UP_REFUSED,
    STEP_UP_REQUIRED,
    STEP_UP_SKIPPED,
    STEP_UP_SPENT,
    USER,
)
from onadata.apps.messaging.serializers import send_message

GRANT_HEADER = "X-Step-Up-Token"
DIALECT = "local-totp"

logger = logging.getLogger(__name__)


class StepUpRequired(Exception):
    """Ends a gated request with the challenge for ``audience``."""

    def __init__(self, audience: str):
        super().__init__(audience)
        self.audience = audience


def enforced_audiences() -> frozenset[str]:
    """The audiences this deployment gates. Empty while two-factor is off,
    because no grant can be minted then."""
    if not getattr(settings, "ENABLE_TWO_FACTOR", False):
        return frozenset()
    return frozenset(getattr(settings, "TWO_FACTOR_STEP_UP_ENFORCED", ()))


def step_up_challenge(audience: str) -> Response:
    """The one answer to every refusal.

    It does not say why the grant failed. A client that reads "expired" on a
    401 can take it for a dead sign-in. Its own WWW-Authenticate scheme keeps
    a client from showing a password prompt or refreshing a token, neither of
    which can pass the gate.
    """
    return Response(
        {
            "error": "step_up_required",
            "audience": audience,
            "dialect": DIALECT,
            "detail": _(
                "Confirm with a current code from your authenticator app, "
                "then send the request again."
            ),
        },
        status=status.HTTP_401_UNAUTHORIZED,
        headers={
            "WWW-Authenticate": f'StepUp error="step_up_required", '
            f'audience="{audience}", dialect="{DIALECT}"'
        },
    )


class StepUpMixin:
    """Gate a viewset's actions that ``STEP_UP_ROUTES`` lists.

    Put it first in the bases, so that its ``no-store`` replaces the
    ``Cache-Control`` a caching mixin sets. A gated action calls
    ``spend_step_up`` after its last check that can fail.
    """

    step_up_route = None
    _step_up_grant = None

    def initial(self, request, *args, **kwargs):
        """Refuse a gated request that carries no live grant."""
        super().initial(request, *args, **kwargs)
        self.step_up_route = route_for(type(self), self.action)
        self._step_up_grant = self._live_grant(request)

    @sensitive_variables()
    def _live_grant(self, request):
        """The grant to spend, or None when this request needs none."""
        route = self.step_up_route
        if (
            route is None
            or route.audience not in enforced_audiences()
            or not request.user.is_authenticated
        ):
            return None
        if not _has_second_factor(request.user):
            self._send_step_up_event(request, STEP_UP_SKIPPED)
            return None
        grant = request.headers.get(GRANT_HEADER, "").strip()
        if not grant_is_live(request.user, route.audience, grant):
            self._send_step_up_event(
                request, STEP_UP_REFUSED if grant else STEP_UP_REQUIRED
            )
            raise StepUpRequired(route.audience)
        return grant

    @sensitive_variables()
    def spend_step_up(self, request):
        """Spend the grant that ``initial`` found, if the request needs one."""
        if self.step_up_route is None:
            raise ImproperlyConfigured(
                "spend_step_up runs only in an action that STEP_UP_ROUTES gates."
            )
        grant, self._step_up_grant = self._step_up_grant, None
        if grant is None:
            return
        if not _spend_grant(request.user, self.step_up_route.audience, grant):
            self._send_step_up_event(request, STEP_UP_REFUSED)
            raise StepUpRequired(self.step_up_route.audience)
        self._send_step_up_event(request, STEP_UP_SPENT)

    def handle_exception(self, exc):
        """Answer a refusal with the challenge, never a Digest prompt."""
        if isinstance(exc, StepUpRequired):
            return step_up_challenge(exc.audience)
        return super().handle_exception(exc)

    def finalize_response(self, request, response, *args, **kwargs):
        """Forbid storing the challenge and every success, because a success
        carries a new secret."""
        response = super().finalize_response(request, response, *args, **kwargs)
        if self.step_up_route is not None:
            response["Cache-Control"] = "no-store"
        return response

    def _send_step_up_event(self, request, verb: str):
        """Record a step-up outcome on the user's feed.

        The description holds the audience, the route name and the method
        only. It never holds the grant, a code or a token. A failed write is
        logged and does not change the answer.
        """
        try:
            with transaction.atomic():
                send_message(
                    instance_id=request.user.pk,
                    target_id=request.user.pk,
                    target_type=USER,
                    user=request.user,
                    message_verb=verb,
                    message_description={
                        "audience": self.step_up_route.audience,
                        "route": getattr(request.resolver_match, "url_name", None)
                        or self.action,
                        "method": request.method,
                    },
                )
        except Exception:  # pylint: disable=broad-exception-caught
            logger.exception("Failed to record %s for user %s", verb, request.user.pk)

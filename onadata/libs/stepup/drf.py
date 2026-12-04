# -*- coding: utf-8 -*-
"""Viewset mixin turning a policy decision into a step-up challenge."""

from contextlib import contextmanager, nullcontext

from django.db import transaction
from django.utils.translation import gettext_lazy as _

from multidb.pinning import pin_this_thread, this_thread_is_pinned, unpin_this_thread
from rest_framework import status
from rest_framework.exceptions import APIException, ValidationError
from rest_framework.response import Response

from onadata.apps.logger.models import Project
from onadata.libs.models.share_project import lock_project_shares
from onadata.libs.stepup.challenge import (
    STEP_UP_UNAVAILABLE,
    build_challenge,
    challenge_header,
)
from onadata.libs.stepup.gate import (
    ENROL_REQUIRED,
    ONE_GATED_CHANGE_PER_REQUEST,
    change_refusal,
    refusal_reason,
)
from onadata.libs.stepup.policy import gated_actions


@contextmanager
def gated_section(atomic=True):
    """Where the deployment gates any action, pin reads to the primary and,
    with ``atomic``, open a transaction. Elsewhere, do nothing.

    A gate locks rows on the primary, then checks them. A replica can lag
    behind a change that the lock waited for, so the check reads the primary.

    The section restores the pin itself. ``use_master`` keeps one saved state
    per thread, so a ``use_master`` inside it would leave the thread pinned.
    """
    if not gated_actions():
        yield
        return
    was_pinned = this_thread_is_pinned()
    pin_this_thread()
    try:
        with transaction.atomic() if atomic else nullcontext():
            yield
    finally:
        if not was_pinned:
            unpin_this_thread()


def locked(instance):
    """``instance``, locked and read again from its row.

    Lock through the base manager by primary key, not through the queryset of
    the view. That queryset can have an outer join, and Postgres refuses
    ``FOR UPDATE`` on the nullable side of an outer join.
    """
    # pylint: disable=protected-access
    instance.refresh_from_db(
        from_queryset=type(instance)._base_manager.select_for_update()
    )
    return instance


def locked_for_gates(instance):
    """``instance``, locked and read again where the deployment gates any
    action, or unchanged where it gates nothing. Call it in a transaction."""
    return locked(instance) if gated_actions() else instance


def lock_row(model, pk):
    """Lock the row of ``model`` with primary key ``pk`` until the transaction
    ends. Read no columns of it."""
    lock_rows(model, pk=pk)


def lock_rows(model, **lookups):
    """Lock the rows of ``model`` that match ``lookups``, in primary key order,
    until the transaction ends. Read no columns of them."""
    # pylint: disable=protected-access
    list(
        model._base_manager.select_for_update()
        .filter(**lookups)
        .order_by("pk")
        .values_list("pk", flat=True)
    )


def lock_projects(*project_pks):
    """Lock the rows of the projects ``project_pks``, in primary key order,
    until the transaction ends. None is skipped.

    A form save updates its project's row, and a project update writes the
    rows of its forms. Lock a form's project before the form, so that two such
    writes cannot deadlock."""
    lock_rows(Project, pk__in=set(project_pks) - {None})


def locked_form_for_gates(xform):
    """``locked_for_gates`` for a form, with its project locked first, as
    ``lock_projects`` explains."""
    if gated_actions():
        lock_projects(xform.project_id)
    return locked_for_gates(xform)


def lock_project_shares_for_gates(project_pk):
    """``lock_project_shares`` where the deployment gates any action. Take it
    first in the gated section of a share, after the team row in a team share.

    A gate waives a share when the target already holds the role. A downgrade
    or removal that holds the same lock cannot then commit between that check
    and the share."""
    if gated_actions():
        lock_project_shares(project_pk)


class MovedConcurrently(APIException):
    """The object moved to another project after the request read it."""

    status_code = status.HTTP_409_CONFLICT
    default_detail = _(
        "It moved to another project during this request. Send the request again."
    )
    default_code = "moved_concurrently"


def _enrol_required_body(reason, audiences) -> dict:
    """The 403 body for ``reason``, an ``EnrolRequired``. It names the
    audience refused and, when an organisation's requirement refused it, the
    organisation."""
    body = {
        "error": ENROL_REQUIRED,
        "audience": getattr(reason, "audience", audiences[0]),
    }
    organization = getattr(reason, "organization", None)
    if organization:
        body["organization"] = organization
    return body


class RequiresStepUp:
    """Refuse a gated action unless the request carries a single-use grant.

    The server decides which actions are gated.
    """

    def check_step_up(self, request, action: str, owners=(), covers=()):
        """``None`` to proceed, or a Response to return instead.

        ``owners`` and ``covers`` are as for ``refusal_reason``."""
        return self.step_up_refusal(
            request, refusal_reason(request, action, owners, covers), (action,)
        )

    def gated_change_refusal(self, request, changes, owners=(), covers=()):
        """Refuse the gated change among ``changes``, ``(action, changed)``
        pairs, to what ``owners`` own, or None to proceed.

        ``covers`` are as for ``refusal_reason``."""
        return self.step_up_refusal(
            request, *change_refusal(request, changes, owners, covers)
        )

    def step_up_refusal(self, request, reason, audiences):
        """The Response refusing ``audiences`` for ``reason``, or None when
        there is no reason."""
        if reason is None:
            return None
        if reason == ONE_GATED_CHANGE_PER_REQUEST:
            return Response(
                {"error": reason, "audiences": list(audiences)},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if reason == ENROL_REQUIRED:
            return Response(
                _enrol_required_body(reason, audiences),
                status=status.HTTP_403_FORBIDDEN,
            )
        challenge = build_challenge(audiences[0], request.user)
        if challenge["error"] == STEP_UP_UNAVAILABLE:
            return Response(
                {"error": STEP_UP_UNAVAILABLE},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return Response(
            challenge,
            status=status.HTTP_401_UNAUTHORIZED,
            headers={"WWW-Authenticate": challenge_header(challenge)},
        )

    def _locked_for_update(self, request, instance):
        """``instance`` as ``locked_for_gates`` returns it. ``gated_update``
        calls it in its gated section. An override can first lock other rows
        that the update writes."""
        return locked_for_gates(instance)

    def _project_named_in(self, request):
        """The pk of the project that ``request`` moves the object to, or None
        when it names none or an invalid one, which validation refuses."""
        data = request.data if isinstance(request.data, dict) else {}
        if "project" not in data:
            return None
        # pylint: disable=no-member
        field = self.get_serializer().fields["project"]
        try:
            return field.to_internal_value(data["project"]).pk
        except ValidationError:
            return None

    def _locked_after_its_projects(self, request, instance):
        """``instance``, locked after its project and the project that
        ``request`` moves it to, in the order of ``lock_projects``.

        Raise ``MovedConcurrently`` if a move committed before the lock left
        it in another project. Locking that project after ``instance`` could
        deadlock with a request that holds it and waits for ``instance``."""
        if not gated_actions():
            return instance
        projects = {instance.project_id, self._project_named_in(request)}
        lock_projects(*projects)
        instance = locked(instance)
        if instance.project_id not in projects:
            raise MovedConcurrently()
        return instance

    def gated_create(self, request, refusal_for):
        """DRF's create with a gate between validating and writing.

        ``refusal_for(validated_data)`` returns None to proceed or a Response
        to answer instead, as for ``gated_update``. It runs in a gated section
        with no transaction of its own. A ``refusal_for`` that locks rows needs
        the caller to open one.
        """
        # pylint: disable=no-member
        with gated_section(atomic=False):
            serializer = self.get_serializer(data=request.data)
            serializer.is_valid(raise_exception=True)
            refusal = refusal_for(serializer.validated_data)
            if refusal is not None:
                return refusal
            self.perform_create(serializer)
        headers = self.get_success_headers(serializer.data)
        return Response(
            serializer.data, status=status.HTTP_201_CREATED, headers=headers
        )

    def gated_update(self, request, refusal_for, partial=False):
        """DRF's update with a gate between validating and writing.

        ``refusal_for(instance, validated_data)`` returns None to proceed or a
        Response to answer instead. Validating first means a request the write
        would reject is answered 400 before any grant is spent.

        Where the deployment gates any action, the row stays locked from the
        gate decision to the end of the save. A concurrent change, such as an
        unpublish, cannot come between them, and the save cannot write back a
        value that the gate did not see.
        """
        # pylint: disable=no-member
        with gated_section():
            instance = self._locked_for_update(request, self.get_object())
            serializer = self.get_serializer(
                instance, data=request.data, partial=partial
            )
            serializer.is_valid(raise_exception=True)
            refusal = refusal_for(instance, serializer.validated_data)
            if refusal is not None:
                return refusal
            self.perform_update(serializer)
        if getattr(instance, "_prefetched_objects_cache", None):
            # The update can change relations the queryset prefetched.
            # pylint: disable=protected-access
            instance._prefetched_objects_cache = {}
        return Response(serializer.data)

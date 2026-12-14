# -*- coding: utf-8 -*-
"""
The /api/v1/metadata API implementation.

List, Create, Update, Delete MetaData objects.
"""
from django.contrib.contenttypes.models import ContentType
from django.db import transaction

from rest_framework import renderers, status, viewsets
from rest_framework.response import Response

from onadata.apps.api.permissions import MetaDataObjectPermissions
from onadata.apps.api.tools import get_media_file_response
from onadata.apps.logger.models import XForm
from onadata.apps.main.models.meta_data import (
    MetaData,
    linked_dataset_tag,
    type_for_form,
)
from onadata.libs.serializers.metadata_serializer import (
    MEDIA_TYPE,
    MetaDataSerializer,
)
from onadata.libs import filters
from onadata.libs.models.share_project import lock_project_shares
from onadata.libs.mixins.authenticate_header_mixin import AuthenticateHeaderMixin
from onadata.libs.mixins.cache_control_mixin import CacheControlMixin
from onadata.libs.mixins.etags_mixin import ETagsMixin
from onadata.libs.renderers.renderers import (
    MediaFileContentNegotiation,
    MediaFileRenderer,
)
from onadata.apps.api.tools import get_baseviewset_class
from onadata.libs.data import strtobool
from onadata.libs.stepup import RequiresStepUp
from onadata.libs.stepup.drf import (
    gated_section,
    lock_projects,
    lock_row,
    lock_rows,
    locked,
)
from onadata.libs.stepup.policy import (
    ADMIN_ROLE_NAMES,
    GATE_CHANGE_WEBHOOK,
    GATE_PUBLISH_DATA,
    GATE_SHARE_FORM_ADMIN,
    gated_actions,
)
from onadata.libs.stepup.sharing import appoints_admins
from onadata.libs.utils.common_tags import TEXTIT, XFORM_META_PERMS


BaseViewset = get_baseviewset_class()

PUBLIC_LINK = "public_link"

#: A reader of these types takes the first of a form's rows. A write of one
#: reads the other rows of the form, so it locks the form first.
FIRST_ROW_TYPES = frozenset({PUBLIC_LINK, TEXTIT, XFORM_META_PERMS})


def _meta_perms_slots(value):
    return dict(enumerate(value.split("|"))) if value else {}


def _introduces_admin_meta_perms(content_object, data_value):
    """Whether ``data_value`` appoints owners or managers of the form.

    Meta permissions give a form's editors, data-entry and read-only users the
    role in their slot. A slot newly set to owner or manager appoints admins,
    and so does a value that promotes a current user once applied."""
    current = MetaData.xform_meta_permission(content_object)
    old = _meta_perms_slots(current.data_value if current else "")
    names_new_admin = any(
        role in ADMIN_ROLE_NAMES and old.get(slot) != role
        for slot, role in _meta_perms_slots(data_value).items()
    )
    return names_new_admin or (
        isinstance(content_object, XForm)
        and appoints_admins(content_object, data_value)
    )


def _linked_dataset(data_type, data_value):
    """``(tag, pk)`` of the form, data view or entity list whose data a row
    holding ``data_type`` and ``data_value`` serves, or None.

    Reads the value as the media download does. Anyone who can read the host
    form's media can download that data, so a link publishes it."""
    if data_type != MEDIA_TYPE:
        return None
    tag = linked_dataset_tag(data_value)
    parts = data_value.split() if tag else []
    if len(parts) < 2:
        return None
    return tag, parts[1]


def _change_links_dataset(row, data_type, data_value):
    """Whether a change to ``row`` makes it link to data it did not link to."""
    linked = _linked_dataset(data_type, data_value)
    return linked is not None and linked != _linked_dataset(
        row.data_type, row.data_value
    )


def _is_true(value):
    """Any spelling of true, not only the ``"True"`` a public link is stored
    as, so a value a reader might accept later is gated now."""
    try:
        return bool(strtobool(str(value)))
    except ValueError:
        return False


def _turns_on_public_link(content_object, data_value):
    return _is_true(data_value) and not MetaData.public_link(content_object)


def _lock_parent(content_object, *data_types):
    """Lock the row of ``content_object`` until the transaction ends, if a
    write of ``data_types`` reads the other metadata rows of that object.

    Such writes then run one at a time, from the gate decision to the end of
    the write. Each one sees the rows that the one before it left. Only a
    gate reads those rows, so a deployment that gates nothing takes no lock.

    A write of meta permissions takes the share lock of the project before
    the project and parent locks. A repeat share checks them under that lock
    and then applies them, so they cannot change in between."""
    if (
        content_object is not None
        and FIRST_ROW_TYPES.intersection(data_types)
        and gated_actions()
    ):
        if isinstance(content_object, XForm):
            if XFORM_META_PERMS in data_types:
                lock_project_shares(content_object.project_id)
            lock_projects(content_object.project_id)
        lock_row(type(content_object), content_object.pk)


def _lock_meta_perms_rows(content_object, data_type):
    """Lock the meta permissions rows of ``content_object`` that a create of
    ``data_type`` updates in place.

    An update or delete locks its row before ``_lock_parent``. A create takes
    the same order, so that the two cannot deadlock."""
    if data_type == XFORM_META_PERMS and content_object is not None and gated_actions():
        lock_rows(
            MetaData,
            content_type=ContentType.objects.get_for_model(content_object),
            object_id=content_object.pk,
            data_type=XFORM_META_PERMS,
        )


def _first_row_after(row, of_type, data_type=None, data_value=None):
    """The value that a reader of ``of_type`` takes for the form of ``row``
    once ``row`` holds ``data_type`` and ``data_value``. With no
    ``data_type``, ``row`` is gone. None when no ``of_type`` row stays.

    The reader takes the first row in primary key order, so one row can hide
    the others."""
    others = dict(
        type_for_form(row.content_object, of_type)
        .exclude(pk=row.pk)
        .values_list("pk", "data_value")
    )
    rows = {**others, **({row.pk: data_value} if data_type == of_type else {})}
    return rows[min(rows)] if rows else None


def _change_appoints_admins(row, data_type, data_value):
    """Whether a change to ``row`` makes the meta permissions that the write
    applies to its form appoint owners or managers.

    The write applies the first row of the form, which need not be ``row``."""
    if data_type != XFORM_META_PERMS or row.content_object is None:
        return False
    applied = _first_row_after(row, XFORM_META_PERMS, data_type, data_value)
    return _introduces_admin_meta_perms(row.content_object, applied)


def _change_turns_on_public_link(row, data_type=None, data_value=None):
    """Whether a change to ``row``, or its removal, turns on the public link of
    its form."""
    if PUBLIC_LINK not in (row.data_type, data_type) or row.content_object is None:
        return False
    return _is_true(_first_row_after(row, PUBLIC_LINK, data_type, data_value)) and (
        not MetaData.public_link(row.content_object)
    )


def _changes_textit(content_object, data_value):
    """The TextIt settings carry the token and contacts a form's TextIt
    service posts submissions with."""
    return MetaData.textit(content_object) != data_value


def _change_redirects_textit(row, data_type=None, data_value=None):
    """Whether a change to ``row``, or its removal, makes different TextIt
    settings apply to its form."""
    if TEXTIT not in (row.data_type, data_type) or row.content_object is None:
        return False
    after = _first_row_after(row, TEXTIT, data_type, data_value)
    return after is not None and after != MetaData.textit(row.content_object)


def _write_changes(appoints, publishes_data, redirects_textit):
    """The ``(action, changed)`` pairs of a metadata write."""
    return (
        (GATE_SHARE_FORM_ADMIN, appoints),
        (GATE_PUBLISH_DATA, publishes_data),
        (GATE_CHANGE_WEBHOOK, redirects_textit),
    )


# pylint: disable=too-many-ancestors
class MetaDataViewSet(
    AuthenticateHeaderMixin,
    CacheControlMixin,
    ETagsMixin,
    RequiresStepUp,
    BaseViewset,
    viewsets.ModelViewSet,
):
    """
    List, Create, Update, Delete MetaData objects.
    """

    content_negotiation_class = MediaFileContentNegotiation
    filter_backends = (filters.MetaDataFilter,)
    queryset = MetaData.objects.filter(deleted_at__isnull=True).select_related()
    permission_classes = (MetaDataObjectPermissions,)
    renderer_classes = (
        renderers.JSONRenderer,
        renderers.BrowsableAPIRenderer,
        MediaFileRenderer,
    )
    serializer_class = MetaDataSerializer

    def create(self, request, *args, **kwargs):
        def refusal_for(data):
            content_object = self.get_serializer().get_content_object(data)
            data_type = data.get("data_type")
            data_value = data.get("data_value")
            _lock_meta_perms_rows(content_object, data_type)
            _lock_parent(content_object, data_type)
            return self.gated_change_refusal(
                request,
                _write_changes(
                    lambda: data_type == XFORM_META_PERMS
                    and _introduces_admin_meta_perms(content_object, data_value),
                    lambda: _linked_dataset(data_type, data_value) is not None
                    or (
                        data_type == PUBLIC_LINK
                        and _turns_on_public_link(content_object, data_value)
                    ),
                    lambda: data_type == TEXTIT
                    and _changes_textit(content_object, data_value),
                ),
            )

        with transaction.atomic():
            return self.gated_create(request, refusal_for)

    def update(self, request, *args, **kwargs):
        """An update can change the type as well as the value, so the gates
        read what the row will hold afterwards."""

        def refusal_for(instance, validated_data):
            data_type = validated_data.get("data_type", instance.data_type)
            data_value = validated_data.get("data_value", instance.data_value)
            _lock_parent(instance.content_object, instance.data_type, data_type)
            return self.gated_change_refusal(
                request,
                _write_changes(
                    lambda: _change_appoints_admins(instance, data_type, data_value),
                    lambda: _change_links_dataset(instance, data_type, data_value)
                    or _change_turns_on_public_link(instance, data_type, data_value),
                    lambda: _change_redirects_textit(instance, data_type, data_value),
                ),
            )

        return self.gated_update(
            request, refusal_for, partial=kwargs.pop("partial", False)
        )

    def destroy(self, request, *args, **kwargs):
        """A removed row can uncover another public link or TextIt row of the
        form."""
        with transaction.atomic(), gated_section(atomic=False):
            instance = locked(self.get_object())
            _lock_parent(instance.content_object, instance.data_type)
            refusal = self.gated_change_refusal(
                request,
                (
                    (
                        GATE_PUBLISH_DATA,
                        lambda: _change_turns_on_public_link(instance),
                    ),
                    (
                        GATE_CHANGE_WEBHOOK,
                        lambda: _change_redirects_textit(instance),
                    ),
                ),
            )
            if refusal is not None:
                return refusal
            self.perform_destroy(instance)
        return Response(status=status.HTTP_204_NO_CONTENT)

    def retrieve(self, request, *args, **kwargs):
        # pylint: disable=attribute-defined-outside-init
        self.object = self.get_object()
        if (
            isinstance(request.accepted_renderer, MediaFileRenderer)
            and self.object.data_file is not None
        ):

            return get_media_file_response(self.object, request)

        serializer = self.get_serializer(self.object)

        return Response(serializer.data)

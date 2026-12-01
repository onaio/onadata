# -*- coding: utf-8 -*-
"""
The /api/v1/metadata API implementation.

List, Create, Update, Delete MetaData objects.
"""
from rest_framework import renderers, status, viewsets
from rest_framework.response import Response

from onadata.apps.api.permissions import MetaDataObjectPermissions
from onadata.apps.api.tools import get_media_file_response
from onadata.apps.logger.models import XForm
from onadata.apps.main.models.meta_data import MetaData, type_for_form
from onadata.libs.serializers.metadata_serializer import MetaDataSerializer
from onadata.libs import filters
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
from onadata.libs.stepup.policy import (
    ADMIN_ROLE_NAMES,
    GATE_CHANGE_WEBHOOK,
    GATE_PUBLISH_DATA,
    GATE_SHARE_FORM_ADMIN,
)
from onadata.libs.stepup.sharing import appoints_admins
from onadata.libs.utils.common_tags import TEXTIT, XFORM_META_PERMS


BaseViewset = get_baseviewset_class()

PUBLIC_LINK = "public_link"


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


def _is_true(value):
    """Any spelling of true, not only the ``"True"`` a public link is stored
    as, so a value a reader might accept later is gated now."""
    try:
        return bool(strtobool(str(value)))
    except ValueError:
        return False


def _turns_on_public_link(content_object, data_value):
    return _is_true(data_value) and not MetaData.public_link(content_object)


def _public_link_after(row, data_type=None, data_value=None):
    """Whether the public link of the form of ``row`` is on once ``row`` holds
    ``data_type`` and ``data_value``. With no ``data_type``, ``row`` is gone.

    The reader takes the first public link row in primary key order, so one
    row can hide the others."""
    others = dict(
        type_for_form(row.content_object, PUBLIC_LINK)
        .exclude(pk=row.pk)
        .values_list("pk", "data_value")
    )
    rows = {**others, **({row.pk: data_value} if data_type == PUBLIC_LINK else {})}
    return bool(rows) and _is_true(rows[min(rows)])


def _change_turns_on_public_link(row, data_type=None, data_value=None):
    """Whether a change to ``row``, or its removal, turns on the public link of
    its form."""
    if PUBLIC_LINK not in (row.data_type, data_type) or row.content_object is None:
        return False
    return _public_link_after(row, data_type, data_value) and not (
        MetaData.public_link(row.content_object)
    )


def _changes_textit(content_object, data_value):
    """The TextIt settings carry the token and contacts a form's TextIt
    service posts submissions with."""
    return MetaData.textit(content_object) != data_value


def _write_changes(content_object, data_type, data_value, turns_on_public_link):
    """The ``(action, changed)`` pairs of a write of ``data_value`` as
    ``data_type`` on ``content_object``."""
    return (
        (
            GATE_SHARE_FORM_ADMIN,
            lambda: data_type == XFORM_META_PERMS
            and _introduces_admin_meta_perms(content_object, data_value),
        ),
        (GATE_PUBLISH_DATA, turns_on_public_link),
        (
            GATE_CHANGE_WEBHOOK,
            data_type == TEXTIT and _changes_textit(content_object, data_value),
        ),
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
            return self.gated_change_refusal(
                request,
                _write_changes(
                    content_object,
                    data_type,
                    data_value,
                    lambda: data_type == PUBLIC_LINK
                    and _turns_on_public_link(content_object, data_value),
                ),
            )

        return self.gated_create(request, refusal_for)

    def update(self, request, *args, **kwargs):
        """An update can change the type as well as the value, so the gates
        read what the row will hold afterwards."""

        def refusal_for(instance, validated_data):
            data_type = validated_data.get("data_type", instance.data_type)
            data_value = validated_data.get("data_value", instance.data_value)
            return self.gated_change_refusal(
                request,
                _write_changes(
                    instance.content_object,
                    data_type,
                    data_value,
                    lambda: _change_turns_on_public_link(
                        instance, data_type, data_value
                    ),
                ),
            )

        return self.gated_update(
            request, refusal_for, partial=kwargs.pop("partial", False)
        )

    def destroy(self, request, *args, **kwargs):
        """A removed row can uncover another public link row of the form."""
        instance = self.get_object()
        refusal = self.gated_change_refusal(
            request,
            ((GATE_PUBLISH_DATA, lambda: _change_turns_on_public_link(instance)),),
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

# -*- coding: utf-8 -*-
"""
Implements the /api/v1/restservices endpoint.
"""

from django.conf import settings
from django.utils.module_loading import import_string
from django.utils.translation import gettext as _

from rest_framework import serializers
from rest_framework.response import Response
from rest_framework.settings import api_settings
from rest_framework.viewsets import ModelViewSet

from onadata.apps.api.permissions import RestServiceObjectPermissions
from onadata.apps.api.tools import get_baseviewset_class
from onadata.apps.restservice.models import RestService
from onadata.libs import filters
from onadata.libs.mixins.authenticate_header_mixin import AuthenticateHeaderMixin
from onadata.libs.mixins.cache_control_mixin import CacheControlMixin
from onadata.libs.mixins.last_modified_mixin import LastModifiedMixin
from onadata.libs.serializers.restservices_serializer import RestServiceSerializer
from onadata.libs.serializers.textit_serializer import (
    DESTINATION_FIELDS as TEXTIT_DESTINATION_FIELDS,
)
from onadata.libs.serializers.textit_serializer import TextItSerializer
from onadata.libs.stepup import RequiresStepUp
from onadata.libs.stepup.policy import GATE_CHANGE_WEBHOOK
from onadata.libs.utils.common_tags import TEXTIT

# pylint: disable=invalid-name
BaseViewset = get_baseviewset_class()

#: Fields that set which form's data a service sends, in what format, and to
#: what URL.
DESTINATION_FIELDS = ("xform", "name", "service_url")


def get_serializer_class(name):
    """Returns a serilizer class with the given ``name``."""
    services_to_serializers = getattr(settings, "REST_SERVICES_TO_SERIALIZERS", {})
    serializer_class = services_to_serializers.get(name)

    if serializer_class:
        return import_string(serializer_class)

    if name == TEXTIT:
        return TextItSerializer

    return RestServiceSerializer


def _changes_destination(instance, validated_data) -> bool:
    if any(
        field in validated_data and validated_data[field] != getattr(instance, field)
        for field in DESTINATION_FIELDS
    ):
        return True
    if instance.name == TEXTIT:
        # The TextIt fields are not on the row, so any write to one is gated
        # without a comparison to a stored value.
        return any(field in validated_data for field in TEXTIT_DESTINATION_FIELDS)
    return False


def _a_merged_source_has_the_service(validated_data) -> bool:
    """Whether a source form of the merged dataset that gets the service
    already has it. ``propagate_merged_datasets`` copies a new service to each
    source form, and the copy would break the unique key after the gate."""
    xform = validated_data.get("xform")
    if xform is None or not xform.is_merged_dataset:
        return False
    return RestService.objects.filter(
        xform__in=xform.mergedxform.xforms.all(),
        name=validated_data.get("name"),
        service_url=validated_data.get("service_url"),
    ).exists()


# pylint: disable=too-many-ancestors
class RestServicesViewSet(
    RequiresStepUp,
    AuthenticateHeaderMixin,
    CacheControlMixin,
    LastModifiedMixin,
    BaseViewset,
    ModelViewSet,
):
    """
    This endpoint provides access to form rest services.
    """

    queryset = RestService.objects.select_related("xform").filter(
        xform__deleted_at__isnull=True,
        xform__project__organization__is_active=True,
    )
    serializer_class = RestServiceSerializer
    permission_classes = [
        RestServiceObjectPermissions,
    ]
    filter_backends = (filters.RestServiceFilter,)

    def get_serializer_class(self):
        name = self.request.data.get("name")
        serializer_class = get_serializer_class(name)

        if serializer_class:
            return serializer_class

        return super().get_serializer_class()

    def create(self, request, *args, **kwargs):
        """Add a service, which needs a grant where webhooks are gated."""
        return self.gated_create(
            request, lambda data: self._create_refusal(request, data)
        )

    def _create_refusal(self, request, validated_data):
        """Refuse a service that the save would refuse, before the gate can
        spend a grant on it, then a service without a grant."""
        if _a_merged_source_has_the_service(validated_data):
            raise serializers.ValidationError(
                {
                    api_settings.NON_FIELD_ERRORS_KEY: [
                        _("A form of this merged dataset already has this service.")
                    ]
                }
            )
        return self.check_step_up(request, GATE_CHANGE_WEBHOOK)

    def update(self, request, *args, **kwargs):
        """Change a service, which needs a grant if it changes where the
        service sends."""
        return self.gated_update(
            request,
            lambda service, data: self._update_refusal(request, service, data),
            partial=kwargs.pop("partial", False),
        )

    def _update_refusal(self, request, service, validated_data):
        """Refuse sending ``service`` somewhere else without a grant."""
        if not _changes_destination(service, validated_data):
            return None
        return self.check_step_up(request, GATE_CHANGE_WEBHOOK)

    def retrieve(self, request, *args, **kwargs):
        instance = self.get_object()

        serializer_class = get_serializer_class(instance.name)

        if serializer_class:
            serializer = serializer_class(instance)
        else:
            serializer = self.get_serializer(instance)

        return Response(serializer.data)

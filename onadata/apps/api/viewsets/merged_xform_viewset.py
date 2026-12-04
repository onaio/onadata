# -*- coding: utf-8 -*-
"""
MergedXFormViewSet: API endpoint for /api/merged-datasets
"""

import json
from contextlib import suppress

from django.db import DEFAULT_DB_ALIAS, transaction
from django.db.models import Max, Prefetch, Q, Sum
from django.db.models.functions import Coalesce
from django.http import HttpResponseBadRequest

from rest_framework import mixins, viewsets
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.settings import api_settings

from onadata.apps.api.permissions import XFormPermissions
from onadata.apps.logger.models import Instance, MergedXForm, Project, XForm
from onadata.libs import filters
from onadata.libs.pagination import StandardPageNumberPagination
from onadata.libs.permissions import require_xform_data_access
from onadata.libs.renderers import renderers
from onadata.libs.serializers.geojson_serializer import GeoJsonSerializer
from onadata.libs.serializers.merged_xform_serializer import (
    SOURCE_XFORM_FIELDS,
    MergedXFormSerializer,
)
from onadata.libs.stepup import RequiresStepUp
from onadata.libs.stepup.drf import locked_for_gates
from onadata.libs.stepup.owners import project_owners
from onadata.libs.stepup.policy import GATE_PUBLISH_DATA, GATE_TRANSFER_PROJECT
from onadata.libs.utils.bbox_tools import compute_instance_bbox
from onadata.libs.utils.cache_tools import (
    MERGED_XFORM_BBOX_CACHE,
    get_bbox_cache_ttl,
    safe_cache_get,
    safe_cache_set,
)


def _transfers_data(project, xforms):
    """A merged dataset belongs to its project's account, as a form moved
    there does. Its admins read the data of every source form through it, so
    a source form owned by another account, or kept in a project of another
    account, is handed over."""
    account = project.organization_id
    return any(xform.user_id != account for xform in xforms) or (
        Project.objects.filter(pk__in={xform.project_id for xform in xforms})
        .exclude(organization_id=account)
        .exists()
    )


def _source_owners(project, xforms):
    """The accounts owning ``project``, each of ``xforms`` and its project.
    Reads the primary, as the requirement lookup does."""
    yield from project_owners(project)
    for xform in xforms:
        yield xform.user_id
    yield from Project.objects.using(DEFAULT_DB_ALIAS).filter(
        pk__in={xform.project_id for xform in xforms}
    ).values_list("organization_id", flat=True)


def _create_owners(project, xforms):
    """The owners of what each gated action of a merge touches. A transfer
    hands every source to the project's account. A public merge publishes
    only the sources whose data is not public yet."""
    return {
        GATE_TRANSFER_PROJECT: _source_owners(project, xforms),
        GATE_PUBLISH_DATA: _source_owners(
            project, [xform for xform in xforms if not xform.shared_data]
        ),
    }


def _publishes_data(project, xforms):
    """A merged dataset in a public project is public, data included."""
    return project.shared and any(not xform.shared_data for xform in xforms)


# pylint: disable=too-many-ancestors
class MergedXFormViewSet(
    RequiresStepUp,
    mixins.CreateModelMixin,
    mixins.DestroyModelMixin,
    mixins.ListModelMixin,
    mixins.RetrieveModelMixin,
    viewsets.GenericViewSet,
):
    """
    Merged XForms viewset: create, list, retrieve, destroy
    """

    filter_backends = (
        filters.AnonDjangoObjectPermissionFilter,
        filters.PublicDatasetsFilter,
        filters.ActiveXFormOrganizationFilter,
    )
    permission_classes = [XFormPermissions]
    queryset = MergedXForm.objects.filter(
        deleted_at__isnull=True, project__organization__is_active=True
    ).order_by("pk")
    pagination_class = StandardPageNumberPagination
    serializer_class = MergedXFormSerializer
    renderer_classes = api_settings.DEFAULT_RENDERER_CLASSES + [
        renderers.StaticXMLRenderer,
        renderers.GeoJsonRenderer,
    ]

    def create(self, request, *args, **kwargs):
        with transaction.atomic():
            return self.gated_create(
                request, lambda data: self._create_refusal(request, data)
            )

    def _create_refusal(self, request, validated_data):
        # A concurrent update can make the project public, and the merge's
        # post-commit permissions then publish it. The lock, held to the
        # save, lets the gate see the current value.
        project = locked_for_gates(validated_data["project"])
        xforms = validated_data["xforms"]
        return self.gated_change_refusal(
            request,
            (
                (GATE_TRANSFER_PROJECT, lambda: _transfers_data(project, xforms)),
                (GATE_PUBLISH_DATA, lambda: _publishes_data(project, xforms)),
            ),
            owners=_create_owners(project, xforms),
        )

    def get_queryset(self):
        """Limit the queries of the actions that serialize a merged dataset"""
        queryset = super().get_queryset()
        if self.action not in ("list", "retrieve"):
            return queryset
        return queryset.defer("json", "xml", "xls").prefetch_related(
            Prefetch(
                "xforms",
                queryset=XForm.objects.filter(deleted_at__isnull=True)
                .select_related("user", "project")
                .only(*SOURCE_XFORM_FIELDS),
            )
        )

    def filter_queryset(self, queryset):
        """Scope and annotate the queryset around the filter backends.

        Guardian embeds the filtered queryset as a subquery, and an annotated
        one groups every merged dataset by all of its columns. On a detail
        route, filtering on the requested pk first limits that subquery to one
        dataset. A pk that can't convert to an integer is left for get_object to
        reject.
        """
        lookup = self.kwargs.get(self.lookup_url_kwarg or self.lookup_field)
        if str(lookup).isdecimal():
            with suppress(ValueError):
                queryset = queryset.filter(pk=lookup)
        active_xforms = Q(xforms__deleted_at__isnull=True)
        return (
            super()
            .filter_queryset(queryset)
            .annotate(
                number_of_submissions=Coalesce(
                    Sum("xforms__num_of_submissions", filter=active_xforms), 0
                ),
                latest_submission_time=Max(
                    "xforms__last_submission_time", filter=active_xforms
                ),
            )
        )

    def get_serializer_class(self):
        """
        Get appropriate serializer class
        """
        export_type = self.kwargs.get("format")
        if self.action == "data" and export_type == "geojson":
            serializer_class = GeoJsonSerializer
        else:
            serializer_class = self.serializer_class

        return serializer_class

    def list(self, request, *args, **kwargs):
        """
        List endpoint for Merged XForms
        """
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        if page:
            serializer = self.get_serializer(page, many=True)
        else:
            serializer = self.get_serializer(queryset, many=True)
        return Response(serializer.data)

    # pylint: disable=unused-argument
    @action(methods=["GET"], detail=True)
    def form(self, *args, **kwargs):
        """Return XForm JSON, XLS or XML representing"""

        fmt = kwargs["format"]
        if fmt not in ["json", "xml", "xls"]:
            return HttpResponseBadRequest(
                "400 BAD REQUEST", content_type="application/json", status=400
            )

        merged_xform = self.get_object()
        data = getattr(merged_xform, fmt)
        if fmt == "json":
            data = json.loads(data) if isinstance(data, str) else data

        return Response(data)

    # pylint: disable=unused-argument
    @action(methods=["GET"], detail=True)
    def bbox(self, request, *args, **kwargs):
        """Return the bounding box across all xforms in this merged dataset.

        Shape: ``{"bbox": [min_lng, min_lat, max_lng, max_lat] | null}``.
        Matches the xform set `form_tiles()` serves when called with
        ``merged_dataset_id``. Cached and busted whenever a submission to any
        member xform is created, edited, or deleted, and whenever a member xform
        is soft deleted or restored.
        """
        merged_xform = self.get_object()
        require_xform_data_access(request.user, merged_xform.xform_ptr)

        cache_key = f"{MERGED_XFORM_BBOX_CACHE}{merged_xform.pk}"
        cached = safe_cache_get(cache_key)
        if cached is not None:
            return Response(cached)

        xform_ids = list(
            merged_xform.xforms.filter(
                deleted_at__isnull=True,
                project__organization__is_active=True,
            ).values_list("pk", flat=True)
        )
        data = {"bbox": compute_instance_bbox(xform_ids)}
        safe_cache_set(cache_key, data, get_bbox_cache_ttl())
        return Response(data)

    # pylint: disable=unused-argument
    @action(methods=["GET"], detail=True)
    def data(self, request, *args, **kwargs):
        """Return data from the merged xforms"""
        merged_xform = self.get_object()
        require_xform_data_access(request.user, merged_xform.xform_ptr)

        export_type = self.kwargs.get("format", request.GET.get("format"))
        queryset = (
            Instance.objects.filter(
                xform__in=merged_xform.xforms.filter(
                    deleted_at__isnull=True,
                    project__organization__is_active=True,
                ),
                deleted_at__isnull=True,
            )
            .only("id", "json", "geom", "xform_id")
            .order_by("pk")
        )

        if export_type == "geojson":
            page = self.paginate_queryset(queryset)
            geojson_content_type = "application/geo+json"
            serializer = self.get_serializer(page, many=True)
            return Response(
                serializer.data, headers={"Content-Type": geojson_content_type}
            )

        return Response(queryset.values_list("json", flat=True))

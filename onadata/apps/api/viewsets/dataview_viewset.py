# -*- coding: utf-8 -*-
"""The /dataview API endpoint implementation."""

import json

from django.db import transaction
from django.db.models.signals import post_delete, post_save
from django.http import Http404, HttpResponseBadRequest
from django.utils.translation import gettext as _

from celery.result import AsyncResult
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import ParseError, ValidationError
from rest_framework.response import Response
from rest_framework.reverse import reverse
from rest_framework.settings import api_settings
from rest_framework.viewsets import ModelViewSet

from onadata.apps.api.permissions import DataViewViewsetPermissions
from onadata.apps.api.tools import get_baseviewset_class
from onadata.apps.logger.models import XForm
from onadata.apps.logger.models.data_view import DEFAULT_COLUMNS, DataView
from onadata.apps.viewer.models.export import Export
from onadata.libs.mixins.authenticate_header_mixin import AuthenticateHeaderMixin
from onadata.libs.mixins.cache_control_mixin import CacheControlMixin
from onadata.libs.mixins.etags_mixin import ETagsMixin
from onadata.libs.models.sorting import sort_from_mongo_sort_str
from onadata.libs.pagination import StandardPageNumberPagination
from onadata.libs.permissions import CAN_VIEW_XFORM, CAN_VIEW_XFORM_DATA
from onadata.libs.renderers import renderers
from onadata.libs.serializers.data_serializer import JsonDataSerializer
from onadata.libs.serializers.dataview_serializer import DataViewSerializer
from onadata.libs.serializers.geojson_serializer import GeoJsonSerializer
from onadata.libs.serializers.xform_serializer import XFormSerializer
from onadata.libs.stepup import RequiresStepUp
from onadata.libs.stepup.drf import (
    MovedConcurrently,
    lock_projects,
    lock_rows,
    locked_for_gates,
)
from onadata.libs.stepup.owners import form_owners, project_owners
from onadata.libs.stepup.policy import GATE_PUBLISH_DATA, gated_actions
from onadata.libs.utils import common_tags
from onadata.libs.utils.api_export_tools import (
    custom_response_handler,
    export_async_export_response,
    process_async_export,
    response_for_format,
)
from onadata.libs.utils.bbox_tools import compute_instance_bbox
from onadata.libs.utils.cache_tools import (
    DATAVIEW_BBOX_CACHE,
    PROJECT_LINKED_DATAVIEWS,
    clear_project_owner_cache,
    get_bbox_cache_ttl,
    safe_cache_delete,
    safe_cache_get,
    safe_cache_set,
)
from onadata.libs.utils.chart_tools import (
    get_chart_data_for_field,
    get_field_from_field_name,
)
from onadata.libs.utils.common_tools import get_abbreviated_xpath
from onadata.libs.utils.dataview_filters import apply_filters
from onadata.libs.utils.export_tools import parse_request_export_options, str_to_bool

# pylint: disable=invalid-name
BaseViewset = get_baseviewset_class()


def get_form_field_chart_url(url, field):
    """
    Returns a chart's ``url`` with the field_name ``field`` parameter appended to it.
    """
    return f"{url}?field_name={field}"


def get_dataview_instances(dataview):
    """
    Get all instances that belong to ths dataview
    """
    return apply_filters(
        dataview.xform.instances.filter(deleted_at__isnull=True), dataview.query
    ).order_by("pk")


def _dataview_owners(dataview, validated_data):
    """The owners of the project the dataview is in and of the form it
    reads, once the write is applied."""
    yield from project_owners(
        validated_data.get("project", getattr(dataview, "project", None))
    )
    yield from form_owners(
        validated_data.get("xform", getattr(dataview, "xform", None))
    )


def _with_locked_project(dataview, validated_data):
    """``validated_data`` with the project that the dataview is in once the
    write is applied, read again from its locked row where the deployment
    gates any action. Call it in a transaction.

    A concurrent project update can make that project public. The lock makes
    the two writes run one at a time, so the gate sees the current value."""
    project = validated_data.get("project", getattr(dataview, "project", None))
    if project is None:
        return validated_data
    return {**validated_data, "project": locked_for_gates(project)}


def _publishes_data(dataview, validated_data):
    """Whether the write publishes rows of a form whose data is not public.

    Anyone can read a dataview in a public project, so creating, moving or
    changing one there publishes its rows."""
    project = validated_data.get("project", getattr(dataview, "project", None))
    xform = validated_data.get("xform", getattr(dataview, "xform", None))
    if project is None or xform is None or not project.shared or xform.shared_data:
        return False
    return dataview is None or any(
        field in validated_data and validated_data[field] != getattr(dataview, field)
        for field in ("project", "columns", "query")
    )


def _lock_projects_and_forms(project_pks, xforms):
    """Lock the projects ``project_pks`` and those of ``xforms``, then the
    forms, as ``lock_projects`` explains. None is skipped."""
    xforms = [xform for xform in xforms if xform is not None]
    lock_projects(*project_pks, *(xform.project_id for xform in xforms))
    lock_rows(XForm, pk__in={xform.pk for xform in xforms})


def _runtime_query_columns(query):
    """Return field names referenced by a JSON runtime query."""
    if not query:
        return set()

    try:
        parsed = query if isinstance(query, (dict, list)) else json.loads(query)
    except (TypeError, ValueError) as error:
        raise ParseError(
            _("Text search is not available through a filtered dataset.")
        ) from error

    if isinstance(parsed, list):
        parsed = parsed[0] if parsed else None
    if not isinstance(parsed, dict):
        raise ParseError(_("Text search is not available through a filtered dataset."))

    columns = set()

    def collect(value):
        if isinstance(value, dict):
            for key, child in value.items():
                if key.startswith("$"):
                    collect(child)
                else:
                    columns.add(key)
        elif isinstance(value, list):
            for child in value:
                collect(child)

    collect(parsed)
    return columns


# pylint: disable=too-many-ancestors
class DataViewViewSet(
    AuthenticateHeaderMixin,
    CacheControlMixin,
    ETagsMixin,
    RequiresStepUp,
    BaseViewset,
    ModelViewSet,
):
    """
    A simple ViewSet for viewing and editing DataViews.
    """

    queryset = (
        DataView.objects.filter(
            deleted_at__isnull=True,
            xform__deleted_at__isnull=True,
            xform__project__organization__is_active=True,
            project__deleted_at__isnull=True,
            project__organization__is_active=True,
        )
        .select_related()
        .order_by("pk")
    )
    serializer_class = DataViewSerializer
    permission_classes = [DataViewViewsetPermissions]
    lookup_field = "pk"
    pagination_class = StandardPageNumberPagination
    renderer_classes = api_settings.DEFAULT_RENDERER_CLASSES + [
        renderers.XLSRenderer,
        renderers.XLSXRenderer,
        renderers.CSVRenderer,
        renderers.CSVZIPRenderer,
        renderers.SAVZIPRenderer,
        renderers.ZipRenderer,
        renderers.GeoJsonRenderer,
    ]

    def get_serializer_context(self):
        context = super().get_serializer_context()
        dataview = getattr(self, "object", None)
        if isinstance(dataview, DataView):
            context["dataview"] = dataview
        return context

    def _publish_refusal(self, request, dataview, validated_data):
        validated_data = _with_locked_project(dataview, validated_data)
        if _publishes_data(dataview, validated_data):
            return self.check_step_up(
                request,
                GATE_PUBLISH_DATA,
                owners=_dataview_owners(dataview, validated_data),
            )
        return None

    def create(self, request, *args, **kwargs):
        """The gate reads the visibility of the project and the form under
        locks that the save holds too, so an unpublish cannot come between."""

        def refusal_for(data):
            project, xform = data.get("project"), data.get("xform")
            if gated_actions():
                _lock_projects_and_forms([getattr(project, "pk", None)], [xform])
                if project is not None:
                    project.refresh_from_db(fields=["shared"])
                if xform is not None:
                    xform.refresh_from_db(fields=["shared_data"])
            return self._publish_refusal(request, None, data)

        with transaction.atomic():
            return self.gated_create(request, refusal_for)

    def _named_in(self, request, field_name):
        """The object that ``request`` names in ``field_name``, or None when
        it names none or an invalid one, which validation refuses."""
        data = request.data if isinstance(request.data, dict) else {}
        if field_name not in data:
            return None
        field = self.get_serializer().fields[field_name]
        try:
            return field.to_internal_value(data[field_name])
        except ValidationError:
            return None

    def _locked_for_update(self, request, instance):
        """The data view, locked after the projects and forms whose visibility
        the gate reads: those it has and those the request names. Validation
        and the gate then read them on the locked rows."""
        if not gated_actions():
            return locked_for_gates(instance)
        project = self._named_in(request, "project")
        project_pks = {instance.project_id, getattr(project, "pk", None)}
        _lock_projects_and_forms(
            project_pks, [instance.xform, self._named_in(request, "xform")]
        )
        instance = locked_for_gates(instance)
        # A move that committed before the lock left it in a project this
        # request did not lock. Locking that one now could deadlock.
        if instance.project_id not in project_pks:
            raise MovedConcurrently()
        return instance

    def update(self, request, *args, **kwargs):
        return self.gated_update(
            request,
            lambda dataview, data: self._publish_refusal(request, dataview, data),
            partial=kwargs.pop("partial", False),
        )

    @staticmethod
    def _has_source_data_access(request, dataview):
        return dataview.xform.shared_data or (
            request.user.is_authenticated
            and request.user.has_perm(CAN_VIEW_XFORM_DATA, dataview.xform)
        )

    @staticmethod
    def _allowed_data_columns(dataview):
        allowed = set(dataview.columns or []) | set(DEFAULT_COLUMNS)
        if dataview.instances_with_geopoints:
            allowed.add(common_tags.GEOLOCATION)
        return allowed

    def _validate_runtime_projection(self, request, dataview):
        """Prevent destination-only readers from probing excluded fields."""
        if self._has_source_data_access(request, dataview):
            return

        allowed = self._allowed_data_columns(dataview)
        query_columns = _runtime_query_columns(request.query_params.get("query"))
        hidden_query_columns = query_columns - allowed
        if hidden_query_columns:
            raise ParseError(
                _(
                    "Query references field(s) outside the filtered dataset: "
                    "%(fields)s"
                )
                % {"fields": ", ".join(sorted(hidden_query_columns))}
            )

        sort = request.query_params.get("sort")
        try:
            sort_columns = {
                column.lstrip("-") for column in sort_from_mongo_sort_str(sort)
            }
        except (TypeError, ValueError, json.JSONDecodeError) as error:
            raise ParseError(_("Invalid sort expression.")) from error
        hidden_sort_columns = sort_columns - allowed
        if hidden_sort_columns:
            raise ParseError(
                _(
                    "Sort references field(s) outside the filtered dataset: "
                    "%(fields)s"
                )
                % {"fields": ", ".join(sorted(hidden_sort_columns))}
            )

    def _validate_geojson_projection(self, request, dataview):
        allowed = self._allowed_data_columns(dataview)
        requested = set()
        fields = request.query_params.get("fields")
        if fields:
            requested.update(field for field in fields.split(",") if field)
        for parameter in ("geo_field", "geofield", "title"):
            field = request.query_params.get(parameter)
            if field:
                requested.add(field)

        hidden = requested - allowed
        if hidden:
            raise ParseError(
                _(
                    "GeoJSON references field(s) outside the filtered dataset: "
                    "%(fields)s"
                )
                % {"fields": ", ".join(sorted(hidden))}
            )

    @staticmethod
    def _require_source_form_access(request, dataview):
        xform = dataview.xform
        if xform.shared or (
            request.user.is_authenticated
            and request.user.has_perm(CAN_VIEW_XFORM, xform)
        ):
            return
        raise Http404

    def get_serializer_class(self):
        """
        Get a serializer class based on request format
        """
        export_type = self.kwargs.get("format", self.request.GET.get("format"))
        if self.action == "data" and export_type == "geojson":
            serializer_class = GeoJsonSerializer
        elif self.action == "data":
            serializer_class = JsonDataSerializer
        else:
            serializer_class = self.serializer_class

        return serializer_class

    def list(self, request, *args, **kwargs):
        """
        List endpoint for Filtered datasets
        """
        queryset = self.filter_queryset(self.get_queryset())
        page = self.paginate_queryset(queryset)
        if page:
            serializer = self.get_serializer(page, many=True)
        else:
            serializer = self.get_serializer(queryset, many=True)
        return Response(serializer.data)

    # pylint: disable=redefined-builtin,unused-argument
    @action(methods=["GET"], detail=True)
    def data(self, request, format="json", **kwargs):
        """Retrieve the data from the xform using this dataview"""
        start = request.GET.get("start")
        limit = request.GET.get("limit")
        count = request.GET.get("count")
        sort = request.GET.get("sort")
        query = request.GET.get("query")
        export_type = self.kwargs.get("format", request.GET.get("format"))
        # pylint: disable=attribute-defined-outside-init
        self.object = self.get_object()
        self._validate_runtime_projection(request, self.object)
        if export_type is None or export_type in ["json", "debug"]:
            data = DataView.query_data(
                self.object,
                start,
                limit,
                str_to_bool(count),
                sort=sort,
                filter_query=query,
            )
            if "error" in data:
                raise ParseError(data.get("error"))

            serializer = self.get_serializer(data, many=True)

            return Response(serializer.data)

        if export_type == "geojson":
            self._validate_geojson_projection(request, self.object)
            page = self.paginate_queryset(get_dataview_instances(self.object))

            serializer = self.get_serializer(page, many=True)
            geojson_content_type = "application/geo+json"
            return Response(
                serializer.data, headers={"Content-Type": geojson_content_type}
            )

        return custom_response_handler(
            request, self.object.xform, query, export_type, dataview=self.object
        )

    # pylint: disable=unused-argument
    @action(methods=["GET"], detail=True)
    def bbox(self, request, *args, **kwargs):
        """Return the bounding box of the dataview's geolocated submissions.

        Applies the dataview's query filter to match the rows `form_tiles()`
        would serve. Shape: ``{"bbox": [min_lng, min_lat, max_lng, max_lat] |
        null}``. ``null`` when the filtered set has no geolocated rows. Cached
        and busted on submission create/edit/delete for the underlying xform.
        """
        # pylint: disable=attribute-defined-outside-init
        self.object = self.get_object()
        cache_key = f"{DATAVIEW_BBOX_CACHE}{self.object.pk}"
        cached = safe_cache_get(cache_key)
        if cached is not None:
            return Response(cached)

        bbox = None
        if self.object.instances_with_geopoints:
            bbox = compute_instance_bbox([self.object.xform_id], dataview=self.object)
        data = {"bbox": bbox}
        safe_cache_set(cache_key, data, get_bbox_cache_ttl())
        return Response(data)

    # pylint: disable=too-many-locals
    @action(methods=["GET"], detail=True)
    def export_async(self, request, *args, **kwargs):
        """Initiate's exports asynchronously."""
        params = request.query_params
        job_uuid = params.get("job_uuid")
        export_type = params.get("format")
        query = params.get("query")
        dataview = self.get_object()
        self._validate_runtime_projection(request, dataview)
        xform = dataview.xform
        options = parse_request_export_options(params)
        options["host"] = request.get_host()

        options.update(
            {
                "dataview_pk": dataview.pk,
            }
        )
        if query:
            options.update({"query": query})

        if job_uuid:
            job = AsyncResult(job_uuid)
            if job.state == "SUCCESS":
                export_id = job.result
                export = Export.objects.get(id=export_id)

                resp = export_async_export_response(request, export)
            else:
                resp = {"job_status": job.state}

        else:
            resp = process_async_export(request, xform, export_type, options=options)

        return Response(
            data=resp, status=status.HTTP_202_ACCEPTED, content_type="application/json"
        )

    # pylint: disable=redefined-builtin,unused-argument
    @action(methods=["GET"], detail=True)
    def form(self, request, format="json", **kwargs):
        """Returns the form as either json, xml or XLS linked the dataview."""
        dataview = self.get_object()
        self._require_source_form_access(request, dataview)
        xform = dataview.xform
        if format not in ["json", "xml", "xls"]:
            return HttpResponseBadRequest(
                "400 BAD REQUEST", content_type="application/json", status=400
            )
        filename = xform.id_string + "." + format
        response = response_for_format(xform, format=format)
        response["Content-Disposition"] = "attachment; filename=" + filename

        return response

    @action(methods=["GET"], detail=True)
    def form_details(self, request, *args, **kwargs):
        """Returns the dataview's form API data."""
        dataview = self.get_object()
        self._require_source_form_access(request, dataview)
        xform = dataview.xform
        serializer = XFormSerializer(xform, context={"request": request})

        return Response(data=serializer.data, content_type="application/json")

    @action(methods=["GET"], detail=True)
    def charts(self, request, *args, **kwargs):
        """Returns the charts data for the given dataview."""
        dataview = self.get_object()
        xform = dataview.xform
        serializer = self.get_serializer(dataview)

        field_name = request.query_params.get("field_name")
        field_xpath = request.query_params.get("field_xpath")
        fmt = kwargs.get("format", request.accepted_renderer.format)
        group_by = request.query_params.get("group_by")

        if group_by:
            hidden_group_fields = set(group_by.split(",")) - set(dataview.columns)
            if hidden_group_fields:
                raise Http404(
                    _("Group field(s) do not exist on the DataView: %(fields)s")
                    % {"fields": ", ".join(sorted(hidden_group_fields))}
                )

        if field_name:
            field = get_field_from_field_name(field_name, xform)
            field_xpath = (
                field_name
                if isinstance(field, str)
                else get_abbreviated_xpath(field.get_xpath())
            )

        if (
            field_xpath
            and field_xpath not in dataview.columns
            and field_xpath
            not in [
                common_tags.SUBMISSION_TIME,
                common_tags.SUBMITTED_BY,
                common_tags.DURATION,
            ]
        ):
            raise Http404(_(f"Field {field_name} does not not exist on the dataview"))

        if field_name or field_xpath:
            data = get_chart_data_for_field(
                field_name, xform, fmt, group_by, field_xpath, data_view=dataview
            )

            return Response(data, template_name="chart_detail.html")

        if fmt != "json" and field_name is None:
            raise ParseError("Not supported")

        data = serializer.data
        data["fields"] = {}
        for field in xform.survey_elements:
            field_xpath = get_abbreviated_xpath(field.get_xpath())
            if field_xpath in dataview.columns:
                url = reverse(
                    "dataviews-charts",
                    kwargs={"pk": dataview.pk},
                    request=request,
                    format=fmt,
                )
                field_url = get_form_field_chart_url(url, field.name)
                data["fields"][field.name] = field_url

        return Response(data)

    @action(methods=["GET"], detail=True)
    def xlsx_export(self, request, *args, **kwargs):
        """Returns the data views XLS export files."""
        dataview = self.get_object()
        self._validate_runtime_projection(request, dataview)
        xform = dataview.xform

        token = None
        export_type = "xlsx"
        query = request.query_params.get("query", {})
        meta = request.GET.get("meta")

        return custom_response_handler(
            request, xform, query, export_type, token, meta, dataview
        )

    def destroy(self, request, *args, **kwargs):
        """Soft deletes the the dataview."""
        dataview = self.get_object()
        user = request.user
        dataview.soft_delete(user)
        clear_project_owner_cache(dataview.project.pk)

        return Response(status=status.HTTP_204_NO_CONTENT)


# pylint: disable=unused-argument
def dataview_post_save_callback(sender, instance=None, created=False, **kwargs):
    """Clear project cache post dataview save."""
    safe_cache_delete(f"{PROJECT_LINKED_DATAVIEWS}{instance.project.pk}")
    safe_cache_delete(f"{DATAVIEW_BBOX_CACHE}{instance.pk}")


def dataview_post_delete_callback(sender, instance, **kwargs):
    """Clear project cache post dataview delete."""
    if instance.project:
        safe_cache_delete(f"{PROJECT_LINKED_DATAVIEWS}{instance.project.pk}")


post_save.connect(
    dataview_post_save_callback,
    sender=DataView,
    dispatch_uid="dataview_post_save_callback",
)

post_delete.connect(
    dataview_post_delete_callback,
    sender=DataView,
    dispatch_uid="dataview_post_delete_callback",
)

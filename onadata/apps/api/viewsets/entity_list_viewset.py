"""
ViewSet for EntityList actions
"""

import os
import uuid

from django.core.files.storage import default_storage
from django.db.models import Q
from django.shortcuts import get_object_or_404
from django.utils.translation import gettext as _

from celery.result import AsyncResult
from celery.states import FAILURE, PENDING, RETRY, STARTED, SUCCESS
from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import NotFound, ParseError
from rest_framework.mixins import (
    CreateModelMixin,
    DestroyModelMixin,
    ListModelMixin,
    RetrieveModelMixin,
)
from rest_framework.response import Response
from rest_framework.settings import api_settings
from rest_framework.viewsets import GenericViewSet

from onadata.apps.api.permissions import EntityListPermissions
from onadata.apps.api.tools import get_baseviewset_class
from onadata.apps.logger.models import Entity, EntityList
from onadata.apps.logger.tasks import import_entities_from_csv_async
from onadata.apps.messaging.constants import ENTITY_LIST, ENTITY_LIST_DELETED
from onadata.apps.messaging.serializers import send_message
from onadata.libs.exceptions import CSVImportError, EntityVersionConflictError
from onadata.libs.filters import AnonUserEntityListFilter, EntityListProjectFilter
from onadata.libs.mixins.cache_control_mixin import CacheControlMixin
from onadata.libs.mixins.etags_mixin import ETagsMixin
from onadata.libs.pagination import StandardPageNumberPagination
from onadata.libs.permissions import CAN_ADD_PROJECT_ENTITYLIST
from onadata.libs.renderers import renderers
from onadata.libs.serializers.entity_serializer import (
    EntityArraySerializer,
    EntityDeleteSerializer,
    EntityListArraySerializer,
    EntityListDetailSerializer,
    EntityListSerializer,
    EntitySerializer,
    ImportEntitiesSerializer,
    PropertySerializer,
)
from onadata.libs.utils.api_export_tools import get_entity_list_export_response

BaseViewset = get_baseviewset_class()

# pylint: disable=too-many-ancestors


class EntityListViewSet(
    CacheControlMixin,
    ETagsMixin,
    BaseViewset,
    GenericViewSet,
    ListModelMixin,
    CreateModelMixin,
    RetrieveModelMixin,
    DestroyModelMixin,
):
    queryset = (
        EntityList.objects.filter(
            deleted_at__isnull=True,
            project__deleted_at__isnull=True,
            project__organization__is_active=True,
        )
        .order_by("pk")
        .prefetch_related(
            "registration_forms",
            "follow_up_forms",
        )
    )
    serializer_class = EntityListSerializer
    permission_classes = (EntityListPermissions,)
    pagination_class = StandardPageNumberPagination
    filter_backends = (AnonUserEntityListFilter, EntityListProjectFilter)
    entities_search_fields = ["uuid", "json"]

    # pylint: disable=too-many-return-statements
    def get_serializer_class(self):
        """Override `get_serializer_class` method"""
        if self.action == "list":
            return EntityListArraySerializer

        if self.action == "retrieve":
            return EntityListDetailSerializer

        if self.action == "entities":
            if self.request.method == "DELETE":
                return EntityDeleteSerializer

            if self.request.method == "GET" and self.kwargs.get("entity_pk") is None:
                return EntityArraySerializer

            return EntitySerializer

        if self.action == "import_entities":
            return ImportEntitiesSerializer

        if self.action == "properties":
            return PropertySerializer

        return super().get_serializer_class()

    def get_serializer_context(self):
        """Override `get_serializer_context` method"""
        context = super().get_serializer_context()

        if self.action == "entities":
            context.update({"entity_list": self.get_object()})

        return context

    @action(
        methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        detail=True,
        url_path="entities(?:/(?P<entity_pk>[^/.]+))?",
    )
    def entities(self, request, *args, **kwargs):
        """`list`, `create`, `retrieve`, `update`, `destroy` actions for Entities"""
        entity_list = self.get_object()
        entity_pk = kwargs.get("entity_pk")
        method = request.method.upper()

        if entity_pk is not None:
            return self._handle_entity_detail(entity_list, entity_pk, method, request)

        return self._handle_entity_list(method, entity_list, request)

    def _handle_entity_detail(self, entity_list, entity_pk, method, request):
        """Handles detail actions (retrieve, update, delete) for a single entity."""
        entity = get_object_or_404(
            Entity, pk=entity_pk, deleted_at__isnull=True, entity_list=entity_list
        )

        if method == "DELETE":
            return Response(status=status.HTTP_405_METHOD_NOT_ALLOWED)

        if method in ["PUT", "PATCH"]:
            return self._update_entity(entity, request)

        return self._retrieve_entity(entity)

    def _handle_entity_list(self, method, entity_list, request):
        """Handles list actions (list, create, bulk delete) for entities."""
        if method == "DELETE":
            return self._bulk_delete_entities(request)

        if method == "POST":
            return self._create_entity(entity_list, request)

        return self._list_entities(entity_list, request)

    def _retrieve_entity(self, entity):
        """Retrieves a single entity."""
        serializer = self.get_serializer(entity)
        return Response(serializer.data)

    def _update_entity(self, entity, request):
        """Updates a single entity."""
        serializer = self.get_serializer(entity, data=request.data)
        serializer.is_valid(raise_exception=True)

        try:
            serializer.save()
        except EntityVersionConflictError as exc:
            return Response(
                {"error": str(exc), "entity": self.get_serializer(exc.entity).data},
                status=status.HTTP_409_CONFLICT,
            )

        return Response(serializer.data)

    def _create_entity(self, entity_list, request):
        """Creates a new entity."""
        if not entity_list.properties:
            return Response(
                {"error": _("EntityList has no properties defined")},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(serializer.data, status=status.HTTP_201_CREATED)

    def _bulk_delete_entities(self, request):
        """Handles bulk deletion of entities."""
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        serializer.save()
        return Response(status=status.HTTP_204_NO_CONTENT)

    def _list_entities(self, entity_list, request):
        """Lists entities with pagination."""
        entity_qs = self._get_queryset_entities(request, entity_list)
        page = self.paginate_queryset(entity_qs)

        if page is not None:
            serializer = self.get_serializer(page, many=True)
            return self.get_paginated_response(serializer.data)

        serializer = self.get_serializer(entity_qs, many=True)
        return Response(serializer.data)

    def _get_queryset_entities(self, request, entity_list):
        """Returns queryset for Entities."""
        search_param = api_settings.SEARCH_PARAM
        search = request.query_params.get(search_param, "")
        queryset = Entity.objects.filter(
            entity_list_id=entity_list.pk, deleted_at__isnull=True
        )

        def is_valid_uuid(uuid_string):
            """Check if the provided string is a valid UUID."""
            try:
                uuid.UUID(uuid_string)
                return True
            except ValueError:
                return False

        if search:
            if is_valid_uuid(search):
                queryset = queryset.filter(Q(json__iregex=search) | Q(uuid=search))
            else:
                # Only apply regex filter if search is not a valid UUID
                queryset = queryset.filter(Q(json__iregex=search))

        queryset = queryset.order_by("id")

        return queryset

    def perform_destroy(self, instance):
        """Override `perform_detroy` method"""
        instance.soft_delete(self.request.user)
        send_message(
            instance_id=instance.pk,
            target_id=instance.pk,
            target_type=ENTITY_LIST,
            user=self.request.user,
            message_verb=ENTITY_LIST_DELETED,
        )

    def create(self, request, *args, **kwargs):
        """Override `create` method"""
        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        project = serializer.validated_data["project"]

        if not self.request.user.has_perm(CAN_ADD_PROJECT_ENTITYLIST, project):
            return Response(status=status.HTTP_403_FORBIDDEN)

        self.perform_create(serializer)
        headers = self.get_success_headers(serializer.data)
        return Response(
            serializer.data, status=status.HTTP_201_CREATED, headers=headers
        )

    @action(
        methods=["GET"],
        detail=True,
        renderer_classes=[renderers.CSVRenderer],
    )
    def download(self, request, *args, **kwargs):
        """Provides `download` action for dataset"""
        accept_header = request.headers.get("Accept", "")

        if (
            kwargs.get("format") is not None or accept_header
        ) and not request.accepted_renderer.format == "csv":
            raise NotFound(code=status.HTTP_404_NOT_FOUND)

        entity_list = self.get_object()

        return get_entity_list_export_response(request, entity_list, entity_list.name)

    def retrieve(self, request, *args, **kwargs):
        """Override `retrieve` method"""
        instance = self.get_object()

        if kwargs.get("format") == "csv" or request.accepted_renderer.format == "csv":
            return get_entity_list_export_response(request, instance, instance.name)

        return super().retrieve(request, format, *args, **kwargs)

    # pylint: disable=too-many-locals
    @action(methods=["POST", "GET"], detail=True, url_path="import-entities")
    def import_entities(self, request, *args, **kwargs):
        """Imports entities from a CSV file"""
        entity_list = self.get_object()

        if request.method == "GET":
            task_id = request.query_params.get("task_id")

            if task_id is None:
                raise ParseError("task_id is required")

            result = AsyncResult(task_id)
            payload = {
                "task_id": task_id,
                "state": result.state,
                "result": result.info or {},
            }
            in_progress = (
                result.state in (PENDING, STARTED, RETRY)
                or str(result.state).upper() == "PROGRESS"
            )

            if in_progress:
                return Response(payload, status=status.HTTP_202_ACCEPTED)

            if result.state == SUCCESS:
                payload["result"] = result.result
                return Response(payload, status=status.HTTP_200_OK)

            if result.state == FAILURE:
                exc = result.result
                status_code = status.HTTP_500_INTERNAL_SERVER_ERROR
                error = {"error": _("The job failed. Please try again.")}

                if isinstance(exc, CSVImportError):
                    status_code = status.HTTP_400_BAD_REQUEST
                    error["error"] = str(exc)

                payload["result"] = error
                return Response(payload, status=status_code)

            # Unknown/custom state → treat as in-progress
            return Response(payload, status=status.HTTP_202_ACCEPTED)

        if not entity_list.properties:
            return Response(
                {"error": _("EntityList has no properties defined")},
                status=status.HTTP_400_BAD_REQUEST,
            )

        serializer = self.get_serializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        csv_file = serializer.validated_data["csv_file"]
        csv_file.seek(0)
        upload_to = os.path.join(request.user.username, "csv_imports", csv_file.name)
        file_name = default_storage.save(upload_to, csv_file)
        task = import_entities_from_csv_async.delay(
            file_name,
            entity_list.pk,
            user_id=request.user.pk,
            label_column=serializer.validated_data.get("label_column", "label"),
            uuid_column=serializer.validated_data.get("uuid_column", "uuid"),
        )
        return Response(data={"task_id": task.task_id}, status=status.HTTP_202_ACCEPTED)

    @action(methods=["POST"], detail=True)
    def properties(self, request, *args, **kwargs):
        """Provides `properties` action for dataset."""
        entity_list = self.get_object()
        data = request.data.copy()
        data["entity_list"] = entity_list.pk
        serializer = self.get_serializer(data=data)
        serializer.is_valid(raise_exception=True)
        self.perform_create(serializer)
        headers = self.get_success_headers(serializer.data)

        return Response(
            serializer.data, status=status.HTTP_201_CREATED, headers=headers
        )

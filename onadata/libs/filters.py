# -*- coding: utf-8 -*-
# pylint: disable=too-many-lines
"""
Django rest_framework ViewSet filters.
"""

from uuid import UUID

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ObjectDoesNotExist
from django.db.models import Max, Q
from django.http import Http404
from django.shortcuts import get_object_or_404
from django.utils.translation import gettext as _

import six
from django_filters import rest_framework as django_filter_filters
from guardian.shortcuts import get_objects_for_user
from rest_framework import filters
from rest_framework.exceptions import ParseError
from rest_framework_guardian.filters import ObjectPermissionsFilter

from onadata.apps.api.models import OrganizationProfile, Team
from onadata.apps.logger.models import (
    Attachment,
    DataView,
    Instance,
    MergedXForm,
    Project,
    XForm,
)
from onadata.apps.logger.models.data_view import filter_dataview_attachments
from onadata.apps.viewer.models import Export
from onadata.libs.permissions import (
    CAN_VIEW_PROJECT,
    ROLES,
    MemberRole,
    exclude_items_from_queryset_using_xform_meta_perms,
)
from onadata.libs.utils.common_tags import MEDIA_FILE_TYPES
from onadata.libs.utils.dataview_filters import get_filter_kwargs
from onadata.libs.utils.numeric import int_or_parse_error
from onadata.libs.utils.string import str2bool

# pylint: disable=invalid-name
User = get_user_model()


def _can_view_dataview_project(request, dataview):
    """Return whether a request may access a DataView destination project."""
    return dataview.project.shared or (
        request.user.is_authenticated
        and request.user.has_perm(CAN_VIEW_PROJECT, dataview.project)
    )


def _public_xform_id_or_none(export_id: str | None):
    if export_id is None:
        return None

    export = (
        Export.objects.select_related("xform__project__organization")
        .filter(pk=export_id)
        .first()
    )

    if (
        export
        and export.xform.deleted_at is None
        and export.xform.project.organization.is_active
        and export.xform.shared_data
    ):
        return export.xform_id

    return None


# pylint: disable=too-few-public-methods
class AnonDjangoObjectPermissionFilter(ObjectPermissionsFilter):
    """Anonymous user permission filter class."""

    def is_public(self, form):
        """Returns whether logged-in users with no role on ``form`` may read it."""
        return form.shared

    def filter_queryset(self, request, queryset, view):
        """
        Anonymous user has no object permissions, return queryset as it is.
        """
        form_id = view.kwargs.get(view.lookup_field, view.kwargs.get("xform_pk"))
        lookup_field = view.lookup_field

        queryset = queryset.filter(
            deleted_at=None, project__organization__is_active=True
        )
        if request.user.is_anonymous:
            return queryset

        if form_id:
            if lookup_field == "pk":
                int_or_parse_error(
                    form_id, "Invalid form ID. It must be a positive integer"
                )

            try:
                if lookup_field == "uuid":
                    form_id = UUID(form_id)
                    form = queryset.get(Q(uuid=form_id.hex) | Q(uuid=str(form_id)))
                else:
                    xform_kwargs = {lookup_field: form_id}
                    form = queryset.get(**xform_kwargs)
            except ObjectDoesNotExist as non_existent_object:
                raise Http404 from non_existent_object

            # Check if form is public and return it
            if self.is_public(form):
                if lookup_field == "uuid":
                    return queryset.filter(Q(uuid=form_id.hex) | Q(uuid=str(form_id)))
                return queryset.filter(Q(**xform_kwargs))

        return super().filter_queryset(request, queryset, view)


# pylint: disable=too-few-public-methods
class EnketoAnonDjangoObjectPermissionFilter(AnonDjangoObjectPermissionFilter):
    """EnketoAnonDjangoObjectPermissionFilter

    Same as   AnonDjangoObjectPermissionFilter but checks 'report_xform'
    permission when the view 'enketo' is accessed.
    """

    def filter_queryset(self, request, queryset, view):
        """Check report_xform permission when requesting for Enketo URL."""
        if view.action == "enketo":
            # noqa pylint: disable=attribute-defined-outside-init
            self.perm_format = "%(app_label)s.report_%(model_name)s"

        return super().filter_queryset(request, queryset, view)


# pylint: disable=too-few-public-methods
class XFormListObjectPermissionFilter(AnonDjangoObjectPermissionFilter):
    """XFormList permission filter with using [app].report_[model] form."""

    perm_format = "%(app_label)s.report_%(model_name)s"


class ActiveXFormOrganizationFilter(filters.BaseFilterBackend):
    """Limit form querysets to active project organizations."""

    # pylint: disable=unused-argument
    def filter_queryset(self, request, queryset, view):
        return queryset.filter(
            deleted_at__isnull=True, project__organization__is_active=True
        )


class ActiveProjectOrganizationFilter(filters.BaseFilterBackend):
    """Limit project querysets to active organizations."""

    # pylint: disable=unused-argument
    def filter_queryset(self, request, queryset, view):
        return queryset.filter(deleted_at__isnull=True, organization__is_active=True)


class XFormListXFormPKFilter:
    """Filter forms via 'xform_pk' param."""

    def filter_queryset(self, request, queryset, view):
        """Returns an XForm queryset filtered by the 1xform_pk' param."""
        xform_pk = view.kwargs.get("xform_pk")
        if xform_pk:
            try:
                xform_pk = int(xform_pk)
            except ValueError:
                pass
            else:
                queryset = queryset.filter(pk=xform_pk)
                if queryset.count() == 0:
                    raise Http404

        return queryset


class FormIDFilter(django_filter_filters.FilterSet):
    """formID filter using the XForm.id_string."""

    # pylint: disable=invalid-name
    formID = django_filter_filters.CharFilter(field_name="id_string")  # noqa

    # pylint: disable=missing-class-docstring
    class Meta:
        model = XForm
        fields = ["formID"]


class ProjectFilterSet(django_filter_filters.FilterSet):
    """Project FilterSet; rejects unrecognized ``shared`` values with a 400."""

    shared = django_filter_filters.TypedChoiceFilter(
        choices=[
            (choice, choice) for choice in ("true", "false", "True", "False", "1", "0")
        ],
        coerce=str2bool,
        error_messages={"invalid_choice": _("Select either true or false.")},
    )

    # pylint: disable=missing-class-docstring
    class Meta:
        model = Project
        fields = ["shared"]


# pylint: disable=too-few-public-methods
class ProjectStarredFilter(filters.BaseFilterBackend):
    """Project `starred` filter using the `starred` query parameter."""

    # pylint: disable=unused-argument
    def filter_queryset(self, request, queryset, view):
        """Filter by the requesting user's starred (favorited) projects."""
        starred = request.query_params.get("starred")

        if starred is None:
            return queryset

        if starred.lower() not in ("true", "false"):
            raise ParseError(_("Invalid starred value. Use true or false."))

        if not request.user.is_authenticated:
            # An anonymous user has no stars.
            return queryset.none() if str2bool(starred) else queryset

        if str2bool(starred):
            return queryset.filter(user_stars=request.user)

        return queryset.exclude(user_stars=request.user)


class ProjectOrderingFilter(filters.OrderingFilter):
    """Project `ordering` filter that can sort by last submission date."""

    def filter_queryset(self, request, queryset, view):
        """Annotate `last_submission_date` only when it is requested for ordering.

        Guardian embeds the queryset it filters as a subquery, so an annotation
        added before the permission filters would group every project there.
        The serializer still computes last_submission_date itself.
        """
        ordering = self.get_ordering(request, queryset, view) or []
        if "last_submission_date" in {field.removeprefix("-") for field in ordering}:
            queryset = queryset.annotate(
                last_submission_date=Max(
                    "xform__last_submission_time",
                    filter=Q(xform__deleted_at__isnull=True),
                )
            )
        return super().filter_queryset(request, queryset, view)


# pylint: disable=too-few-public-methods
class ProjectRoleFilter(filters.BaseFilterBackend):
    """Project `role` filter using the `role` query parameter."""

    # pylint: disable=unused-argument
    def filter_queryset(self, request, queryset, view):
        """Filter by the requesting user's role (from object permissions).

        ``?role=editor`` returns projects where the user holds that role
        **or any higher role**. Roles are derived from django-guardian
        object permissions: we require the requested role's full Project
        permission set, and higher roles hold a superset of a lower role's
        permissions, so this yields "that role and above". Unknown role
        names are a 400.
        """
        role = request.query_params.get("role")

        if not role:
            return queryset

        role = role.strip()
        if role not in ROLES:
            raise ParseError(_("Unknown role: %(role)s") % {"role": role})
        perms = [
            f"logger.{codename}"
            for codename in ROLES[role].class_to_permissions.get(Project, [])
        ]
        if not perms:
            # A role that grants no Project permissions matches no project.
            return queryset.none()
        return get_objects_for_user(
            request.user,
            perms,
            klass=queryset,
            any_perm=False,
            accept_global_perms=False,
            with_superuser=False,
        )


# pylint: disable=too-few-public-methods
class OrganizationPermissionFilter(ObjectPermissionsFilter):
    """Organization profiles filter

    Based on the organization the profile is added to.
    """

    def filter_queryset(self, request, queryset, view):
        """Return a filtered queryset or all profiles if a getting a specific
        profile."""
        if view.action == "retrieve" and request.method == "GET":
            return queryset.model.objects.all()

        filtered_queryset = super().filter_queryset(request, queryset, view)
        # The organizations of the teams the user is in, and the organizations
        # the user has permissions on. Fetched as ids so that the number of
        # queries does not grow with the number of organizations.
        org_user_ids = set(
            request.user.groups.filter(team__isnull=False).values_list(
                "team__organization", flat=True
            )
        ) | set(filtered_queryset.values_list("user", flat=True))

        return queryset.filter(user__in=org_user_ids, user__is_active=True)


# pylint: disable=too-few-public-methods
class XFormOwnerFilter(filters.BaseFilterBackend):
    """XForm `owner` filter"""

    owner_prefix = "user"

    # pylint: disable=unused-argument
    def filter_queryset(self, request, queryset, view):
        """Filter by `owner` query parameter."""
        owner = request.query_params.get("owner")

        if owner:
            kwargs = {self.owner_prefix + "__username__iexact": owner}

            return queryset.filter(**kwargs)

        return queryset


# pylint: disable=too-few-public-methods
class DataFilter(ObjectPermissionsFilter):
    """Shared data filter."""

    # pylint: disable=unused-argument
    def filter_queryset(self, request, queryset, view):
        """Filter by ``XForm.shared_data = True`` for anonymous users."""
        if request.user.is_anonymous:
            return queryset.filter(Q(shared_data=True))

        return queryset


class DataAnonDjangoObjectPermissionFilter(AnonDjangoObjectPermissionFilter):
    """Limits forms to those whose submissions the user may read."""

    perm_format = "%(app_label)s.view_%(model_name)s_data"

    def is_public(self, form):
        return form.shared and form.shared_data

    def filter_queryset(self, request, queryset, view):
        queryset = DataFilter().filter_queryset(request, queryset, view)
        return super().filter_queryset(request, queryset, view)


class InstanceFilter(django_filter_filters.FilterSet):
    """
    Instance FilterSet implemented using django-filter
    """

    submitted_by__id = django_filter_filters.ModelChoiceFilter(
        field_name="user",
        queryset=User.objects.all(),
        to_field_name="id",
    )
    submitted_by__username = django_filter_filters.ModelChoiceFilter(
        field_name="user",
        queryset=User.objects.all(),
        to_field_name="username",
    )
    media_all_received = django_filter_filters.BooleanFilter()

    # pylint: disable=missing-class-docstring
    class Meta:
        model = Instance
        date_field_lookups = [
            "exact",
            "gt",
            "lt",
            "gte",
            "lte",
            "year",
            "year__gt",
            "year__lt",
            "year__gte",
            "year__lte",
            "month",
            "month__gt",
            "month__lt",
            "month__gte",
            "month__lte",
            "day",
            "day__gt",
            "day__lt",
            "day__gte",
            "day__lte",
        ]
        generic_field_lookups = ["exact", "gt", "lt", "gte", "lte"]
        fields = {
            "date_created": date_field_lookups,
            "date_modified": date_field_lookups,
            "last_edited": date_field_lookups,
            "media_all_received": ["exact"],
            "status": ["exact"],
            "survey_type__slug": ["exact"],
            "user__id": ["exact"],
            "user__username": ["exact"],
            "uuid": ["exact"],
            "version": generic_field_lookups,
        }


# pylint: disable=too-few-public-methods
class ProjectOwnerFilter(filters.BaseFilterBackend):
    """Project `owner` filter."""

    owner_prefix = "organization"

    # pylint: disable=unused-argument
    def filter_queryset(self, request, queryset, view):
        """Project `owner` filter."""
        owner = request.query_params.get("owner")

        if owner:
            kwargs = {self.owner_prefix + "__username__iexact": owner}

            return queryset.filter(**kwargs) | Project.objects.filter(
                shared=True,
                deleted_at__isnull=True,
                organization__is_active=True,
                **kwargs,
            )

        return queryset


# pylint: disable=too-few-public-methods
class AnonUserProjectFilter(ObjectPermissionsFilter):
    """Anonymous user project filter."""

    owner_prefix = "organization"

    def filter_queryset(self, request, queryset, view):
        """
        Anonymous user has no object permissions, return queryset as it is.
        """
        user = request.user
        project_id = view.kwargs.get(view.lookup_field)

        if user.is_anonymous:
            return queryset.filter(Q(shared=True))

        if project_id:
            int_or_parse_error(
                project_id,
                "Invalid value for project_id. It must be a positive integer.",
            )

            # check if project is public and return it
            try:
                project = queryset.get(id=project_id)
            except ObjectDoesNotExist as non_existent_object:
                raise Http404 from non_existent_object

            if project.shared:
                return queryset.filter(Q(id=project_id))

        return super().filter_queryset(request, queryset, view)


# pylint: disable=too-few-public-methods
class TagFilter(filters.BaseFilterBackend):
    """Tag filter using the `tags` query parameter."""

    # pylint: disable=unused-argument
    def filter_queryset(self, request, queryset, view):
        """Tag filter using the `tags` query parameter."""
        # filter by tags if available.
        tags = request.query_params.get("tags", None)

        if tags and isinstance(tags, six.string_types):
            tags = tags.split(",")
            return queryset.filter(tags__name__in=tags)

        return queryset


# pylint: disable=too-few-public-methods
class XFormPermissionFilterMixin:
    """XForm permission filter."""

    def _add_instance_prefix_to_dataview_filter_kwargs(self, filter_kwargs):
        prefixed_filter_kwargs = {}
        for kwarg in filter_kwargs:
            prefixed_filter_kwargs["instance__" + kwarg] = filter_kwargs[kwarg]

        return prefixed_filter_kwargs

    def _xform_filter(self, request, view, keyword, queryset=None):
        """Use XForm permissions"""
        xform = request.query_params.get("xform")

        if xform is None and request.data is not None and "xform" in request.data:
            xform = request.data.get("xform")

        dataview = request.query_params.get("dataview")
        merged_xform = request.query_params.get("merged_xform")
        filename = request.query_params.get("filename")

        public_forms = XForm.objects.none()
        dataview_kwargs = {}
        if dataview:
            int_or_parse_error(
                dataview,
                "Invalid value for dataview ID. It must be a positive integer.",
            )
            self.dataview = get_object_or_404(
                DataView,
                pk=dataview,
                deleted_at__isnull=True,
                project__deleted_at__isnull=True,
                project__organization__is_active=True,
                xform__deleted_at__isnull=True,
                xform__project__organization__is_active=True,
            )
            view.dataview = self.dataview
            # filter with fitlered dataset query
            dataview_kwargs = self._add_instance_prefix_to_dataview_filter_kwargs(
                get_filter_kwargs(self.dataview.query)
            )
            xform_qs = XForm.objects.filter(pk=self.dataview.xform.pk)
        elif merged_xform:
            int_or_parse_error(
                merged_xform,
                "Invalid value for Merged Dataset ID. It must be a positive integer.",
            )
            self.merged_xform = get_object_or_404(MergedXForm, pk=merged_xform)
            xform_qs = self.merged_xform.xforms.all()
        elif xform:
            int_or_parse_error(
                xform, "Invalid value for formid. It must be a positive integer."
            )
            self.xform = get_object_or_404(
                XForm, pk=xform, project__organization__is_active=True
            )
            xform_qs = XForm.objects.filter(pk=self.xform.pk)
            public_forms = XForm.objects.filter(
                pk=self.xform.pk,
                shared_data=True,
                deleted_at__isnull=True,
                project__organization__is_active=True,
            )
        elif filename:
            attachment = get_object_or_404(Attachment, pk=view.kwargs.get("pk"))
            self.xform = attachment.get_xform()
            xform_qs = XForm.objects.filter(pk=self.xform.pk)
            public_forms = XForm.objects.filter(
                pk=self.xform.pk,
                shared_data=True,
                deleted_at__isnull=True,
                project__organization__is_active=True,
            )
        else:
            if queryset is not None and "pk" in view.kwargs:
                xform_ids = list(
                    set(
                        queryset.filter(pk=view.kwargs.get("pk")).values_list(
                            f"{keyword}", flat=True
                        )
                    )
                )
                xform_qs = XForm.objects.filter(pk__in=xform_ids)
            elif queryset is not None and "formid" in view.kwargs:
                xform_qs = XForm.objects.filter(
                    pk=view.kwargs.get("formid"), deleted_at__isnull=True
                )
            else:
                # No form filter supplied - return empty list.
                xform_qs = XForm.objects.none()
        xform_qs = xform_qs.filter(
            deleted_at=None, project__organization__is_active=True
        )

        if dataview:
            xforms = (
                xform_qs
                if _can_view_dataview_project(request, self.dataview)
                else XForm.objects.none()
            )
        elif request.user.is_anonymous:
            xforms = xform_qs.filter(shared_data=True)
        else:
            xforms = super().filter_queryset(request, xform_qs, view) | public_forms
        return {**{f"{keyword}__in": xforms}, **dataview_kwargs}

    def _xform_filter_queryset(self, request, queryset, view, keyword):
        kwarg = self._xform_filter(request, view, keyword, queryset)
        return queryset.filter(**kwarg)


# pylint: disable=too-few-public-methods
class ProjectPermissionFilterMixin:
    """Project permission filter."""

    def _project_filter(self, request, view, keyword):
        project_id = request.query_params.get("project")

        if project_id:
            int_or_parse_error(
                project_id,
                "Invalid value for projectid. It must be a positive integer.",
            )

            project = get_object_or_404(
                Project,
                pk=project_id,
                deleted_at__isnull=True,
                organization__is_active=True,
            )
            project_qs = Project.objects.filter(pk=project.id)
        else:
            project_qs = Project.objects.filter(
                deleted_at__isnull=True, organization__is_active=True
            )

        projects = super().filter_queryset(request, project_qs, view)

        return {f"{keyword}__in": projects}

    def _project_filter_queryset(self, request, queryset, view, keyword):
        """Use Project Permissions"""
        kwarg = self._project_filter(request, view, keyword)
        return queryset.filter(**kwarg)


# pylint: disable=too-few-public-methods
class InstancePermissionFilterMixin:
    """Instance permission filter."""

    # pylint: disable=too-many-locals
    def _instance_filter(self, request, view, keyword):
        instance_kwarg = {}
        instance_content_type = ContentType.objects.get_for_model(Instance)
        instance_kwarg["content_type"] = instance_content_type

        instance_id = request.query_params.get("instance")
        project_id = request.query_params.get("project")
        xform_id = request.query_params.get("xform")

        if instance_id and project_id and xform_id:
            for object_id in [instance_id, project_id]:
                int_or_parse_error(
                    object_id,
                    "Invalid value for instanceid. It must be a positive integer.",
                )

            instance = get_object_or_404(
                Instance,
                pk=instance_id,
                xform__deleted_at__isnull=True,
                xform__project__organization__is_active=True,
            )
            # test if user has permissions on the project

            if xform_id:
                xform = get_object_or_404(
                    XForm,
                    pk=xform_id,
                    deleted_at__isnull=True,
                    project__organization__is_active=True,
                )
                parent = xform.instances.filter(id=instance.id) and xform

            else:
                return {}

            project = get_object_or_404(
                Project,
                pk=project_id,
                deleted_at__isnull=True,
                organization__is_active=True,
            )
            project_qs = Project.objects.filter(pk=project.id)

            if parent and parent.project == project:
                projects = super().filter_queryset(request, project_qs, view)

                instances = [instance.id] if projects else []

                instance_kwarg[f"{keyword}__in"] = instances

                return instance_kwarg

            return {}

        return instance_kwarg

    def _instance_filter_queryset(self, request, queryset, view, keyword):
        kwarg = self._instance_filter(request, view, keyword)

        return queryset.filter(**kwarg)


# pylint: disable=too-few-public-methods
class RestServiceFilter(XFormPermissionFilterMixin, ObjectPermissionsFilter):
    """Rest service filter."""

    def filter_queryset(self, request, queryset, view):
        return self._xform_filter_queryset(request, queryset, view, "xform_id")


# pylint: disable=too-few-public-methods
class MetaDataFilter(
    ProjectPermissionFilterMixin,
    InstancePermissionFilterMixin,
    XFormPermissionFilterMixin,
    ObjectPermissionsFilter,
):
    """Meta data filter."""

    def filter_queryset(self, request, queryset, view):
        keyword = "object_id"

        xform_id = request.query_params.get("xform")
        project_id = request.query_params.get("project")
        instance_id = request.query_params.get("instance")

        # generate queries
        xform_content_type = ContentType.objects.get_for_model(XForm)
        xform_kwarg = self._xform_filter(request, view, keyword, queryset)
        xform_kwarg["content_type"] = xform_content_type

        project_content_type = ContentType.objects.get_for_model(Project)
        project_kwarg = self._project_filter(request, view, keyword)
        project_kwarg["content_type"] = project_content_type

        instance_kwarg = self._instance_filter(request, view, keyword)

        # return instance specific metadata
        if instance_id:
            return (
                queryset.filter(Q(**instance_kwarg))
                if (xform_id and instance_kwarg)
                else []
            )
        if xform_id:
            # return xform specific metadata
            return queryset.filter(Q(**xform_kwarg))

        # return project specific metadata
        if project_id:
            return queryset.filter(Q(**project_kwarg))

        # return all project,instance and xform metadata information
        return queryset.filter(
            Q(**xform_kwarg) | Q(**project_kwarg) | Q(**instance_kwarg)
        )


# pylint: disable=too-few-public-methods
class AttachmentFilter(XFormPermissionFilterMixin, ObjectPermissionsFilter):
    """Attachment filter."""

    def filter_queryset(self, request, queryset, view):
        queryset = self._xform_filter_queryset(request, queryset, view, "xform")
        dataview = getattr(self, "dataview", None)
        if dataview is not None:
            queryset = filter_dataview_attachments(queryset, dataview)
        xform = getattr(self, "xform", None)
        # Ensure queryset is filtered by XForm meta permissions
        if dataview is None and xform is None:
            xform_ids = [
                xform_id
                for xform_id in set(queryset.values_list("xform", flat=True))
                if xform_id
            ]
            if xform_ids:
                # only the first form xform_ids[0]
                xform = XForm.objects.get(
                    pk=xform_ids[0],
                    deleted_at__isnull=True,
                    project__organization__is_active=True,
                )

        if dataview is None and xform is not None:
            queryset = exclude_items_from_queryset_using_xform_meta_perms(
                xform, request.user, queryset
            )

        instance_id = request.query_params.get("instance")
        if instance_id:
            int_or_parse_error(
                instance_id,
                "Invalid value for instance_id. It must be a positive integer.",
            )
            instance = get_object_or_404(
                Instance,
                pk=instance_id,
                xform__deleted_at__isnull=True,
                xform__project__organization__is_active=True,
            )
            queryset = queryset.filter(instance=instance)

        return queryset


# pylint: disable=too-few-public-methods
class AttachmentTypeFilter(filters.BaseFilterBackend):
    """Attachment type filter using `type` query parameter."""

    def filter_queryset(self, request, queryset, view):
        attachment_type = request.query_params.get("type")

        mime_types = MEDIA_FILE_TYPES.get(attachment_type)

        if mime_types:
            queryset = queryset.filter(mimetype__in=mime_types)

        return queryset


# pylint: disable=too-few-public-methods
class TeamOrgFilter(filters.BaseFilterBackend):
    """Team organization filter using `org` query parameter"""

    def filter_queryset(self, request, queryset, view):
        org = request.data.get("org") or request.query_params.get("org")

        # Get all the teams for the organization
        if org:
            kwargs = {"organization__username__iexact": org}

            return Team.objects.filter(**kwargs)

        return queryset


# pylint: disable=too-few-public-methods
class UserNoOrganizationsFilter(filters.BaseFilterBackend):
    """Filter by ``orgs`` query parameter."""

    def filter_queryset(self, request, queryset, view):
        """Returns all users that are not organizations when `orgs=false`
        query parameter"""
        if str(request.query_params.get("orgs")).lower() == "false":
            organization_user_ids = OrganizationProfile.objects.values_list(
                "user__id", flat=True
            )
            queryset = queryset.exclude(id__in=organization_user_ids)

        return queryset


# pylint: disable=too-few-public-methods
class OrganizationsSharedWithUserFilter(filters.BaseFilterBackend):
    """Filters by ``shared_with`` query parameter."""

    def filter_queryset(self, request, queryset, view):
        """
        This returns a queryset containing only organizations to which
        the passed user belongs.
        """

        username = request.query_params.get("shared_with")

        if username:
            try:
                # The Team model extends the built-in Django Group model
                # Groups a User belongs to are available as a queryset property
                # of a User object, which this code takes advantage of

                organization_user_ids = (
                    User.objects.get(username=username)
                    .groups.all()
                    .values_list("team__organization", flat=True)
                    .distinct()
                )

                filtered_queryset = queryset.filter(user_id__in=organization_user_ids)

                return filtered_queryset

            except ObjectDoesNotExist as non_existent_object:
                raise Http404 from non_existent_object

        return queryset


# `member` is the role of a user who was added to an organization without one,
# so it is not in ROLES.
ORGANIZATION_ROLES = {**ROLES, MemberRole.name: MemberRole}


# pylint: disable=too-few-public-methods
class OrganizationRoleFilter(filters.BaseFilterBackend):
    """Organization `role` filter using the `role` query parameter."""

    def filter_queryset(self, request, queryset, view):
        """Filter by the requesting user's role (from object permissions).

        ``?role=manager`` returns organizations where the user holds that
        role **or any higher role**. We require the requested role's full
        OrganizationProfile permission set, and higher roles hold a superset
        of a lower role's permissions, so this yields "that role and above".

        Only applies when listing: the members endpoint reads ``role`` as the
        role to give a member.
        """
        role = request.query_params.get("role")

        if not role or view.action != "list":
            return queryset

        role = role.strip()

        if role not in ORGANIZATION_ROLES:
            raise ParseError(_("Unknown role: %(role)s") % {"role": role})

        perms = [
            f"api.{codename}"
            for codename in ORGANIZATION_ROLES[role].class_to_permissions.get(
                OrganizationProfile, []
            )
        ]

        if not perms:
            # A role that grants no OrganizationProfile permissions is the
            # lowest there is: a user holding it is reported as a member. So
            # every organization the user can list is "that role and above".
            return queryset

        return get_objects_for_user(
            request.user,
            perms,
            klass=queryset,
            any_perm=False,
            accept_global_perms=False,
            with_superuser=False,
        )


# pylint: disable=too-few-public-methods
class WidgetFilter(XFormPermissionFilterMixin, ObjectPermissionsFilter):
    """Filter to return forms shared with user."""

    def filter_queryset(self, request, queryset, view):
        """Filter to return forms shared with user when ``view.action == "list"``."""

        if view.action == "list":
            dataview_id = request.query_params.get("dataview")
            if dataview_id:
                int_or_parse_error(
                    dataview_id,
                    _(
                        "Invalid value for dataview ID. It must be a positive "
                        "integer."
                    ),
                )
                dataview = get_object_or_404(
                    DataView.objects.select_related(
                        "project__organization", "xform__project__organization"
                    ),
                    pk=dataview_id,
                    deleted_at__isnull=True,
                    project__deleted_at__isnull=True,
                    project__organization__is_active=True,
                    xform__deleted_at__isnull=True,
                    xform__project__deleted_at__isnull=True,
                    xform__project__organization__is_active=True,
                )
                view.dataview = dataview
                if not _can_view_dataview_project(request, dataview):
                    return queryset.none()

                return queryset.filter(
                    content_type=ContentType.objects.get_for_model(DataView),
                    object_id=dataview.pk,
                )

            # Generic foreign keys can share numeric object IDs. Constrain the
            # permission-filtered IDs to the XForm content type as well.
            filter_kwargs = self._xform_filter(request, view, "object_id", queryset)
            xform_ids = filter_kwargs.get("object_id__in")
            if xform_ids is not None:
                filter_kwargs["object_id__in"] = xform_ids.filter(
                    project__deleted_at__isnull=True
                )
            filter_kwargs["content_type"] = ContentType.objects.get_for_model(XForm)
            return queryset.filter(**filter_kwargs)

        return super().filter_queryset(request, queryset, view)


# pylint: disable=too-few-public-methods
class UserProfileFilter(filters.BaseFilterBackend):
    """Filter by the ``users`` query parameter."""

    def filter_queryset(self, request, queryset, view):
        """Filter by the ``users`` query parameter - returns a queryset of only the
        users in the users parameter when `view.action == "list"`"""
        if view.action == "list":
            users = request.GET.get("users")
            if users:
                users = users.split(",")
                return queryset.filter(user__username__in=users)
            if not request.user.is_anonymous:
                return queryset.filter(user__username=request.user.username)

            return queryset.none()

        return queryset


# pylint: disable=too-few-public-methods
class NoteFilter(filters.BaseFilterBackend):
    """Notes filter by the query parameter ``instance``."""

    def filter_queryset(self, request, queryset, view):
        """Notes filter by the query parameter ``instance``."""
        instance_id = request.query_params.get("instance")

        if instance_id:
            int_or_parse_error(
                instance_id,
                "Invalid value for instance_id. It must be a positive integer",
            )

            instance = get_object_or_404(
                Instance,
                pk=instance_id,
                xform__deleted_at__isnull=True,
                xform__project__organization__is_active=True,
            )
            queryset = queryset.filter(instance=instance)

        return queryset


# pylint: disable=too-few-public-methods
class SubmissionReviewFilter(ObjectPermissionsFilter):
    """Scope submission reviews to forms the user is permitted to view."""

    def filter_queryset(self, request, queryset, view):
        """Keep reviews whose form the user holds ``view_xform`` on."""
        if request.user.is_anonymous:
            return queryset.none()

        xforms = super().filter_queryset(
            request,
            XForm.objects.filter(
                deleted_at__isnull=True, project__organization__is_active=True
            ),
            view,
        )

        return queryset.filter(instance__xform__in=xforms)


# pylint: disable=too-few-public-methods
class ExportFilter(XFormPermissionFilterMixin, ObjectPermissionsFilter):
    """
    ExportFilter class uses permissions on the related xform to filter Export
    querysets. Also filters submitted_by a specific user.
    """

    def _xform_filter_queryset(self, request, queryset, view, keyword):
        # Drops the dataview's submission filters, because exports have no submissions.
        xforms = self._xform_filter(request, view, keyword, queryset)[f"{keyword}__in"]
        return queryset.filter(**{f"{keyword}__in": xforms})

    def filter_queryset(self, request, queryset, view):
        """Filter by xform permissions and submitted by user."""
        dataview = request.query_params.get("dataview")
        if dataview:
            int_or_parse_error(
                dataview,
                "Invalid value for dataview ID. It must be a positive integer.",
            )
            queryset = queryset.filter(options__dataview_pk=int(dataview))

        has_submitted_by_key = (
            Q(options__has_key="query") & Q(options__query__has_key="_submitted_by"),
        )

        if request.user.is_anonymous:
            return self._xform_filter_queryset(
                request, queryset, view, "xform_id"
            ).exclude(*has_submitted_by_key)

        public_xform_id = _public_xform_id_or_none(view.kwargs.get("pk"))
        if public_xform_id:
            form_exports = queryset.filter(xform_id=public_xform_id)
            current_user_form_exports = form_exports.filter(
                *has_submitted_by_key
            ).filter(options__query___submitted_by=request.user.username)
            other_form_exports = form_exports.exclude(*has_submitted_by_key)
            return current_user_form_exports | other_form_exports

        old_perm_format = getattr(self, "perm_format")

        # only if request.user has access to all data
        # noqa pylint: disable=attribute-defined-outside-init
        self.perm_format = old_perm_format + "_all"
        all_qs = self._xform_filter_queryset(
            request, queryset, view, "xform_id"
        ).exclude(*has_submitted_by_key)

        # request.user has access to own submitted data
        self.perm_format = old_perm_format + "_data"
        submitter_qs = (
            self._xform_filter_queryset(request, queryset, view, "xform_id")
            .filter(*has_submitted_by_key)
            .filter(options__query___submitted_by=request.user.username)
        )

        return all_qs | submitter_qs


# pylint: disable=too-few-public-methods
class PublicDatasetsFilter:
    """Public data set filter where the share attribute is True"""

    # pylint: disable=unused-argument
    def filter_queryset(self, request, queryset, view):
        """Return a queryset of shared=True data if the user is anonymous."""
        if request and request.user.is_anonymous:
            return queryset.filter(shared=True)

        return queryset


# pylint: disable=too-few-public-methods
class EntityListProjectFilter(filters.BaseFilterBackend):
    """Limits results to EntityLists under `project` query param"""

    # pylint: disable=unused-argument
    def filter_queryset(self, request, queryset, view):
        project_id = request.query_params.get("project")

        if project_id:
            return queryset.filter(
                project__pk=project_id,
                project__deleted_at__isnull=True,
                project__organization__is_active=True,
            )

        return queryset.filter(
            project__deleted_at__isnull=True,
            project__organization__is_active=True,
        )


class AnonUserEntityListFilter(ObjectPermissionsFilter):
    """Limits results to public EntityLists for anonymous users"""

    def filter_queryset(self, request, queryset, view):
        if request.user.is_anonymous:
            return queryset.filter(
                project__shared=True,
                project__deleted_at__isnull=True,
                project__organization__is_active=True,
            )

        return (
            super()
            .filter_queryset(request, queryset, view)
            .filter(
                project__deleted_at__isnull=True,
                project__organization__is_active=True,
            )
        )

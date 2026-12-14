# -*- coding: utf-8 -*-
# pylint: disable=too-many-lines
"""
The /forms API endpoint.
"""

import json
import logging
import os
import random
from datetime import datetime

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import InMemoryUploadedFile
from django.db import IntegrityError
from django.db.models import Prefetch
from django.http import (
    HttpResponseBadRequest,
    HttpResponseForbidden,
    HttpResponseRedirect,
    StreamingHttpResponse,
)
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.utils.http import urlencode
from django.utils.translation import gettext as _

import six
from django_filters.rest_framework import DjangoFilterBackend
from six.moves.urllib.parse import urlparse

try:
    from multidb.pinning import use_master
except ImportError:
    pass

from pyxform.builder import create_survey_element_from_dict
from pyxform.xls2json import parse_file_to_json
from rest_framework import exceptions, status
from rest_framework.decorators import action
from rest_framework.exceptions import ParseError
from rest_framework.response import Response
from rest_framework.settings import api_settings
from rest_framework.viewsets import ModelViewSet

from onadata.apps.api import tasks
from onadata.apps.api import tools as utils
from onadata.apps.api.permissions import XFormPermissions
from onadata.apps.api.tools import get_baseviewset_class
from onadata.apps.logger.models.xform import XForm, XFormUserObjectPermission
from onadata.apps.logger.models.xform_version import XFormVersion
from onadata.apps.logger.xform_instance_parser import XLSFormError
from onadata.apps.main.models.meta_data import MetaData
from onadata.apps.messaging.constants import FORM_UPDATED, XFORM
from onadata.apps.messaging.serializers import send_message
from onadata.apps.viewer.models.export import Export
from onadata.libs import authentication, filters
from onadata.libs.exceptions import EnketoError
from onadata.libs.mixins.anonymous_user_public_forms_mixin import (
    AnonymousUserPublicFormsMixin,
)
from onadata.libs.mixins.authenticate_header_mixin import AuthenticateHeaderMixin
from onadata.libs.mixins.cache_control_mixin import CacheControlMixin
from onadata.libs.mixins.etags_mixin import ETagsMixin
from onadata.libs.mixins.labels_mixin import LabelsMixin
from onadata.libs.pagination import StandardPageNumberPagination
from onadata.libs.permissions import require_xform_data_access
from onadata.libs.renderers import renderers
from onadata.libs.serializers.clone_xform_serializer import CloneXFormSerializer
from onadata.libs.serializers.share_xform_serializer import ShareXFormSerializer
from onadata.libs.serializers.xform_serializer import (
    XFormBaseSerializer,
    XFormCreateSerializer,
    XFormSerializer,
    XFormVersionListSerializer,
)
from onadata.libs.stepup import RequiresStepUp
from onadata.libs.stepup.drf import (
    gated_section,
    lock_project_shares_for_gates,
    lock_projects,
    locked_for_gates,
)
from onadata.libs.stepup.policy import (
    GATE_DISABLE_FORM_ENCRYPTION,
    GATE_FORM_REQUIRE_AUTH,
    GATE_PUBLISH_DATA,
    GATE_SHARE_FORM_ADMIN,
    GATE_TRANSFER_PROJECT,
    gated_actions,
    is_gated,
)
from onadata.libs.stepup.sharing import (
    admin_roles_granted,
    holds_roles,
    move_needs_admin_grant,
    moves_form_to_another_account,
)
from onadata.libs.utils.api_export_tools import (
    _get_export_type,
    custom_response_handler,
    get_async_response,
    get_existing_file_format,
    process_async_export,
    response_for_format,
)
from onadata.libs.utils.bbox_tools import compute_instance_bbox
from onadata.libs.utils.cache_tools import (
    ENKETO_PREVIEW_URL_CACHE,
    ENKETO_SINGLE_SUBMIT_URL_CACHE,
    ENKETO_URL_CACHE,
    ENKETO_URLS_CACHE,
    XFORM_BBOX_CACHE,
    clear_project_owner_cache,
    get_bbox_cache_ttl,
    get_enketo_urls_cache_ttl,
    safe_cache_delete,
    safe_cache_get,
    safe_cache_set,
)
from onadata.libs.utils.common_tools import json_stream
from onadata.libs.utils.csv_import import (
    get_async_csv_submission_status,
    submission_xls_to_csv,
    submit_csv,
    submit_csv_async,
)
from onadata.libs.utils.export_tools import parse_request_export_options
from onadata.libs.utils.logger_tools import publish_form, same_public_key
from onadata.libs.utils.string import str2bool
from onadata.libs.utils.upload_validation import (
    DATA_IMPORT_UPLOAD_CONTEXT,
    XLSFORM_UPLOAD_CONTEXT,
    UploadValidationError,
    generic_upload_validation_error_message,
    validate_uploaded_file,
)
from onadata.libs.utils.viewer_tools import (
    generate_enketo_form_defaults,
    get_enketo_urls,
    get_form_url,
)
from onadata.settings.common import CSV_EXTENSION, XLS_EXTENSIONS

logger = logging.getLogger(__name__)

# pylint: disable=invalid-name
BaseViewset = get_baseviewset_class()
User = get_user_model()


def _validate_api_upload(uploaded_file, allowed_extensions, context):
    """Validate an API upload and apply the generated storage filename."""
    upload = validate_uploaded_file(uploaded_file, allowed_extensions, context)
    uploaded_file.name = upload.storage_basename
    uploaded_file.content_type = upload.content_type
    return upload


def _prepare_import_csv(csv_file, xls_file):
    """Validate an import upload and return the CSV file to submit.

    Returns ``(csv_file, None)`` on success or ``(None, error_message)`` when
    validation fails. An XLS upload is converted to CSV after validation.
    """
    xls_upload = None
    uploaded_file = xls_file or csv_file
    try:
        if xls_file:
            xls_upload = _validate_api_upload(
                xls_file, XLS_EXTENSIONS, DATA_IMPORT_UPLOAD_CONTEXT
            )
        elif csv_file:
            _validate_api_upload(csv_file, (CSV_EXTENSION,), DATA_IMPORT_UPLOAD_CONTEXT)
    except UploadValidationError as error:
        logger.warning("Data import upload validation failed: %s", error)
        return None, generic_upload_validation_error_message(uploaded_file)

    if xls_file:
        csv_file = submission_xls_to_csv(xls_file)
        csv_file.name = f"{os.path.splitext(xls_upload.storage_basename)[0]}.csv"
        csv_file.content_type = "text/csv"

    return csv_file, None


def _publish_xlsform_async(request):
    """Validate and queue an async XLSForm publish; return the API response."""
    try:
        owner = _get_owner(request)
    except ValidationError as error:
        return Response(
            {"message": error.messages[0]}, status=status.HTTP_400_BAD_REQUEST
        )

    xls_file = request.FILES.get("xls_file")
    if xls_file is None:
        return Response(
            {"message": _("xls_file field empty")},
            status=status.HTTP_400_BAD_REQUEST,
        )

    try:
        upload = _validate_api_upload(
            xls_file, ("csv", "xls", "xlsx"), XLSFORM_UPLOAD_CONTEXT
        )
    except UploadValidationError as error:
        logger.warning("XLSForm upload validation failed: %s", error)
        return Response(
            {"message": generic_upload_validation_error_message(xls_file)},
            status=status.HTTP_400_BAD_REQUEST,
        )

    xls_file.seek(0)
    xls_file_path = default_storage.save(
        f"tmp/async-upload-{owner.username}-{upload.storage_basename}",
        (
            ContentFile(xls_file.read())
            if isinstance(xls_file, InMemoryUploadedFile)
            else xls_file
        ),
    )
    job_uuid = tasks.publish_xlsform_async.delay(
        request.user.id,
        request.POST,
        owner.id,
        {
            "name": upload.original_name,
            "path": xls_file_path,
            "content_type": upload.content_type,
        },
    ).task_id
    return Response(data={"job_uuid": job_uuid}, status=status.HTTP_202_ACCEPTED)


def upload_to_survey_draft(filename, username):
    """Return the ``filename`` in the ``username`` survey-drafts directory."""
    return os.path.join(username, "survey-drafts", os.path.split(filename)[1])


def get_survey_dict(csv_name):
    """Returns the a CSV XLSForm file into a python object."""
    survey_file = default_storage.open(csv_name, "rb")

    survey_dict = parse_file_to_json(survey_file.name, default_name="data")

    return survey_dict


def _get_user(username):
    users = User.objects.filter(username__iexact=username)

    return users[0] if users.count() else None


def _get_owner(request):
    owner = request.data.get("owner") or request.user

    if isinstance(owner, six.string_types):
        owner_obj = _get_user(owner)

        if owner_obj is None:
            raise ValidationError(f"User with username {owner} does not exist.")
        owner = owner_obj

    return owner


def value_for_type(form, field, value):
    """Returns a boolean value for the ``field`` of type ``BooleanField`` otherwise
    returns the same ``value`` back."""
    if form._meta.get_field(field).get_internal_type() == "BooleanField":
        return str2bool(value)

    return value


def _try_update_xlsform(request, xform, owner):
    survey = utils.publish_xlsform(request, owner, xform.id_string, xform.project)

    if isinstance(survey, XForm):
        # Publishing changes relations that were prefetched before it ran.
        xform.refresh_from_db()
        serializer = XFormSerializer(xform, context={"request": request})

        # send form update notification
        send_message(
            instance_id=xform.id,
            target_id=xform.id,
            target_type=XFORM,
            user=request.user or owner,
            message_verb=FORM_UPDATED,
        )

        return Response(serializer.data, status=status.HTTP_200_OK)

    return Response(survey, status=status.HTTP_400_BAD_REQUEST)


def result_has_error(result):
    """Returns True if the ``result`` is a dict and has a type."""
    return isinstance(result, dict) and result.get("type")


def get_survey_xml(csv_name):
    """Creates and returns the XForm XML from a CSV XLSform."""
    survey_dict = get_survey_dict(csv_name)
    survey = create_survey_element_from_dict(survey_dict)
    return survey.to_xml()


def parse_webform_return_url(return_url, request):
    """
    Given a webform url and request containing authentication information
    extract authentication data encoded in the url and validate using either
    this data or data in the request. Construct a proper return URL, which has
    stripped the authentication data, to return the user.
    """

    jwt_param = None
    url = urlparse(return_url)
    try:
        # get jwt from url - probably zebra via enketo
        jwt_param = [p for p in url.query.split("&") if p.startswith("jwt")]
        jwt_param = jwt_param and jwt_param[0].split("=")[1]

        if not jwt_param:
            return None
    except IndexError:
        pass

    if "/_/" in return_url:  # offline url
        redirect_url = f"{url.scheme}://{url.netloc}{url.path}#{url.fragment}"
    elif "/::" in return_url:  # non-offline url
        redirect_url = f"{url.scheme}://{url.netloc}{url.path}"
    else:
        # unexpected format
        return None

    response_redirect = HttpResponseRedirect(redirect_url)

    # if the requesting user is not authenticated but the token has been
    # retrieved from the url - probably zebra via enketo express - use the
    # token to create signed cookies which will be used by subsequent
    # enketo calls to authenticate the user
    if jwt_param:
        username = None
        if request.user.is_anonymous:
            api_token = authentication.get_api_token(jwt_param)
            if getattr(api_token, "user"):
                username = api_token.user.username
        else:
            username = request.user.username

        response_redirect = utils.set_enketo_signed_cookies(
            response_redirect, username=username, json_web_token=jwt_param
        )

        return response_redirect
    return None


def _read_enketo_metadata(xform):
    """Read enketo URLs from cache or MetaData, returning a dict or None.

    Checks Redis first.  On cache miss, fetches all three enketo MetaData
    rows in a single DB query and populates the cache for subsequent calls.
    """
    cache_key = f"{ENKETO_URLS_CACHE}{xform.pk}"
    cached = safe_cache_get(cache_key)
    if cached:
        return cached

    rows = MetaData.objects.filter(
        object_id=xform.pk,
        data_type__in=["enketo_url", "enketo_preview_url", "enketo_single_submit_url"],
    ).values_list("data_type", "data_value")

    by_type = dict(rows)
    if "enketo_url" not in by_type:
        return None

    result = {
        "enketo_url": by_type.get("enketo_url", ""),
        "enketo_preview_url": by_type.get("enketo_preview_url", ""),
        "single_submit_url": by_type.get("enketo_single_submit_url", ""),
    }
    safe_cache_set(cache_key, result, get_enketo_urls_cache_ttl())
    return result


def _normalize_enketo_api_keys(enketo_urls):
    """Map Enketo API response keys to canonical keys used in MetaData/cache.

    Enketo API returns ``offline_url``, ``preview_url``, ``single_url``.
    Internally we use ``enketo_url``, ``enketo_preview_url``,
    ``single_submit_url``.  This function normalises at the boundary so
    downstream code only deals with one naming convention.
    """
    return {
        "enketo_url": enketo_urls.get("offline_url", ""),
        "enketo_preview_url": enketo_urls.get("preview_url", ""),
        "single_submit_url": enketo_urls.get("single_url", ""),
    }


def _store_enketo_metadata(xform, enketo_urls):
    """Persist enketo URLs (canonical keys) into MetaData.

    Also populates the composite cache and invalidates the per-field
    serializer caches so they pick up the fresh values.
    """
    enketo_url = enketo_urls.get("enketo_url")
    if enketo_url:
        MetaData.enketo_url(xform, enketo_url)
    preview_url = enketo_urls.get("enketo_preview_url")
    if preview_url:
        MetaData.enketo_preview_url(xform, preview_url)
    single_url = enketo_urls.get("single_submit_url")
    if single_url:
        MetaData.enketo_single_submit_url(xform, single_url)

    # Populate the composite cache used by _read_enketo_metadata only when
    # the primary URL is present — avoids caching partial/empty responses.
    if enketo_url:
        cache_key = f"{ENKETO_URLS_CACHE}{xform.pk}"
        safe_cache_set(cache_key, enketo_urls, get_enketo_urls_cache_ttl())

    # Invalidate the per-field serializer caches so they refresh.
    safe_cache_delete(f"{ENKETO_URL_CACHE}{xform.pk}")
    safe_cache_delete(f"{ENKETO_PREVIEW_URL_CACHE}{xform.pk}")
    safe_cache_delete(f"{ENKETO_SINGLE_SUBMIT_URL_CACHE}{xform.pk}")


def _format_enketo_response(urls, survey_type):
    """Return the appropriate response dict for the given survey_type.

    Expects canonical keys (``enketo_url``, ``enketo_preview_url``,
    ``single_submit_url``) — call ``_normalize_enketo_api_keys`` first
    when working with raw Enketo API responses.
    """
    if survey_type == "preview":
        return {"enketo_preview_url": urls.get("enketo_preview_url", "")}
    if survey_type == "single":
        return {"single_submit_url": urls.get("single_submit_url", "")}
    return {
        "enketo_url": urls.get("enketo_url", ""),
        "enketo_preview_url": urls.get("enketo_preview_url", ""),
        "single_submit_url": urls.get("single_submit_url", ""),
    }


def _publishes_data(xform, validated_data):
    return any(
        validated_data.get(field) and not getattr(xform, field)
        for field in ("shared", "shared_data")
    ) or _moves_into_public_project(xform, validated_data)


def _moves_into_public_project(xform, validated_data):
    """Gated as a move through ``POST /projects/<pk>/forms`` is: the form is
    listed in the public project and takes on its visibility whenever the
    project's permissions are next applied to it."""
    project = validated_data.get("project", xform.project)
    return (
        project != xform.project
        and project.shared
        and not (
            validated_data.get("shared", xform.shared)
            or validated_data.get("shared_data", xform.shared_data)
        )
    )


def _moves_to_another_account(xform, validated_data):
    """Changing a form's owner, or its project to one in another account,
    hands that account the form and its data."""
    owner = validated_data.get("user", xform.user)
    project = validated_data.get("project", xform.project)
    return owner != xform.user or (
        project != xform.project and moves_form_to_another_account(xform, project)
    )


def _drops_require_auth(xform, validated_data):
    return xform.require_auth and not validated_data.get(
        "require_auth", xform.require_auth
    )


def _changes_creator(xform, validated_data):
    """A form's creator becomes an owner of it whenever the project's
    permissions are applied to the form again."""
    return validated_data.get("created_by", xform.created_by) != xform.created_by


def _move_appoints_admins(xform, validated_data):
    """A change of the form's project is a move, gated as
    ``ProjectViewSet.forms`` gates it."""
    project = validated_data.get("project", xform.project)
    return project != xform.project and move_needs_admin_grant(xform, project)


def _disables_encryption(xform, validated_data):
    """Mirrors what ``disable_xform_encryption`` refuses, so a request it
    would reject does not cost a grant. That check runs after the save, so it
    reads the version this request writes."""
    version = validated_data.get("version", xform.version)
    return (
        validated_data.get("enable_kms_encryption") is False
        and xform.encrypted
        and not xform.num_of_submissions
        and xform.kms_keys.filter(version=version).exists()
    )


def _replaces_public_key(xform, validated_data):
    """A new key on an encrypted form encrypts the next submissions for
    whoever holds its private key, which for a stolen session is the same as
    turning encryption off. On a form with submissions, the save writes the
    key to ``public_key`` only, and a later save after they are all deleted
    puts it into the form.

    A form published from a file that holds a key has that key in its form
    JSON only. A request that also turns encryption off is either a disable,
    which ``_disables_encryption`` gates, or a write that is refused."""
    if (
        not xform.encrypted
        or "public_key" not in validated_data
        or validated_data.get("enable_kms_encryption") is False
    ):
        return False
    current_key = xform.public_key or xform.json_dict().get("public_key")
    return not same_public_key(validated_data["public_key"], current_key)


# pylint: disable=too-many-ancestors
class XFormViewSet(
    AnonymousUserPublicFormsMixin,
    CacheControlMixin,
    AuthenticateHeaderMixin,
    ETagsMixin,
    LabelsMixin,
    RequiresStepUp,
    BaseViewset,
    ModelViewSet,
):
    """
    Publish XLSForms, List, Retrieve Published Forms.
    """

    renderer_classes = api_settings.DEFAULT_RENDERER_CLASSES + [
        renderers.XLSRenderer,
        renderers.XLSXRenderer,
        renderers.CSVRenderer,
        renderers.CSVZIPRenderer,
        renderers.SAVZIPRenderer,
        renderers.SurveyRenderer,
        renderers.OSMExportRenderer,
        renderers.ZipRenderer,
        renderers.GoogleSheetsRenderer,
    ]
    queryset = (
        XForm.objects.select_related("user", "created_by", "project")
        .prefetch_related(
            Prefetch(
                "xformuserobjectpermission_set",
                queryset=XFormUserObjectPermission.objects.select_related(
                    "user__profile__organizationprofile", "permission"
                ),
            ),
            Prefetch("metadata_set"),
            Prefetch("tags"),
            Prefetch("dataview_set"),
            Prefetch("registration_forms__entity_list"),
            Prefetch("follow_up_forms__entity_list"),
        )
        .defer("xml", "json")
        .order_by("pk")
    )
    serializer_class = XFormSerializer
    pagination_class = StandardPageNumberPagination
    lookup_field = "pk"
    extra_lookup_fields = None
    permission_classes = [
        XFormPermissions,
    ]
    updatable_fields = set(
        (
            "description",
            "downloadable",
            "require_auth",
            "shared",
            "shared_data",
            "title",
        )
    )
    filter_backends = (
        filters.EnketoAnonDjangoObjectPermissionFilter,
        filters.TagFilter,
        filters.XFormOwnerFilter,
        DjangoFilterBackend,
        filters.ActiveXFormOrganizationFilter,
    )
    filterset_fields = ("instances_with_osm",)

    public_forms_endpoint = "public"

    def get_serializer_class(self):
        if self.action == "list":
            return XFormBaseSerializer

        return super().get_serializer_class()

    # pylint: disable=unused-argument
    def create(self, request, *args, **kwargs):
        """Support XLSForm publishing endpoint `POST /api/v1/forms`."""
        try:
            owner = _get_owner(request)
        except ValidationError as e:
            return Response(
                {"message": e.messages[0]}, status=status.HTTP_400_BAD_REQUEST
            )

        survey = utils.publish_xlsform(request, owner)
        if isinstance(survey, XForm):
            # survey is a DataDictionary we need an XForm to return the correct
            # role for the user after form publishing.
            serializer = XFormCreateSerializer(survey, context={"request": request})
            headers = self.get_success_headers(serializer.data)

            return Response(
                serializer.data, status=status.HTTP_201_CREATED, headers=headers
            )

        return Response(survey, status=status.HTTP_400_BAD_REQUEST)

    # pylint: disable=unused-argument
    @action(methods=["POST", "GET"], detail=False)
    def create_async(self, request, *args, **kwargs):
        """Temporary Endpoint for Async form creation"""
        if request.method != "GET":
            return _publish_xlsform_async(request)

        # pylint: disable=attribute-defined-outside-init
        self.etag_data = f"{timezone.now()}"
        survey = tasks.get_async_status(request.query_params.get("job_uuid"))

        if "pk" not in survey:
            return Response(data=survey, status=status.HTTP_202_ACCEPTED)

        serializer = XFormSerializer(
            XForm.objects.get(pk=survey.get("pk")), context={"request": request}
        )
        return Response(
            data=serializer.data,
            status=status.HTTP_201_CREATED,
            headers=self.get_success_headers(serializer.data),
        )

    @action(methods=["GET", "HEAD"], detail=True)
    def form(self, request, **kwargs):
        """Returns the XLSForm in any of JSON, XML, XLS(X), CSV formats."""
        form = self.get_object()
        form_format = kwargs.get("format", "json")
        if form_format not in ["json", "xml", "xls", "xlsx", "csv"]:
            return HttpResponseBadRequest(
                "400 BAD REQUEST", content_type="application/json", status=400
            )
        # pylint: disable=attribute-defined-outside-init
        self.etag_data = f"{form.date_modified}"
        response = response_for_format(form, format=form_format)

        # add backward compatibility for existing .xls forms
        form_format = get_existing_file_format(form.xls, form_format)
        filename = form.id_string + "." + form_format
        response["Content-Disposition"] = "attachment; filename=" + filename
        response["X-Content-Type-Options"] = "nosniff"

        return response

    # pylint: disable=unused-argument
    @action(methods=["GET"], detail=False)
    def login(self, request, **kwargs):
        """Authenticate and redirect to URL in `return` query parameter."""
        return_url = request.query_params.get("return")

        if return_url:
            redirect = parse_webform_return_url(return_url, request)

            if redirect:
                return redirect

            # get value of login URL based on host
            host = request.get_host()
            enketo_client_login_url_setting = settings.ENKETO_CLIENT_LOGIN_URL or {}
            enketo_client_login_url = (
                host in enketo_client_login_url_setting
                and enketo_client_login_url_setting[host]
            ) or (
                "*" in enketo_client_login_url_setting
                and enketo_client_login_url_setting["*"]
            )
            login_vars = {
                "login_url": enketo_client_login_url,
                "return_url": urlencode({"return_url": return_url}),
            }
            client_login = "{login_url}?{return_url}".format(**login_vars)

            return HttpResponseRedirect(client_login)

        return HttpResponseForbidden("Authentication failure, cannot redirect")

    # pylint: disable=unused-argument
    @action(methods=["GET"], detail=True)
    def enketo(self, request, **kwargs):
        """Expose enketo urls.

        URLs are persisted in the MetaData table.  On the first request
        the Enketo API is called and the result is stored; subsequent
        requests are served directly from the database.  When form-default
        query params are present the Enketo API is always called (each
        combination produces unique URLs that are not persisted).

        Query params:
            survey_type   – ``"single"`` for single-submit URL only,
                            ``"preview"`` for preview URL only,
                            omit for all URLs.
            show_preview  – ``"true"`` for preview URL only (legacy;
                            equivalent to ``survey_type=preview``).
            <field>=value – pre-populate form fields (skips persistence).
        """
        survey_type = self.kwargs.get("survey_type") or request.GET.get("survey_type")
        if not survey_type and request.GET.get("show_preview", "").lower() == "true":
            survey_type = "preview"
        # pylint: disable=attribute-defined-outside-init
        self.object = self.get_object()

        # Determine whether form-default query params are present.
        # Filter out known endpoint params so they are not mistaken for
        # form-field defaults (e.g. a form with a field named "survey_type").
        # NOTE: If you add a new query param to the /enketo endpoint,
        # add it here too
        known_params = {"survey_type", "show_preview", "format"}
        form_params = {k: v for k, v in request.GET.items() if k not in known_params}
        defaults = generate_enketo_form_defaults(self.object, **form_params)
        has_defaults = bool(defaults)

        # --- Serve from MetaData when no form defaults --------------------
        if not has_defaults:
            stored = _read_enketo_metadata(self.object)
            if stored:
                return Response(_format_enketo_response(stored, survey_type))

        # --- DB miss or defaults present: call the Enketo API -------------
        form_url = get_form_url(
            request,
            self.object.user.username,
            xform_pk=self.object.pk,
            generate_consistent_urls=True,
        )

        try:
            enketo_urls = get_enketo_urls(form_url, self.object.id_string, **defaults)
        except EnketoError as e:
            logger.error("Enketo API error for form %s: %s", self.object.pk, e)
            return Response(
                {"message": e.message},
                status=status.HTTP_400_BAD_REQUEST,
            )

        if not enketo_urls:
            return Response(
                {"message": _("Enketo error: Enketo not properly configured.")},
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Normalise API keys to canonical names used in MetaData/cache.
        enketo_urls = _normalize_enketo_api_keys(enketo_urls)

        # Persist the result when no form defaults were used.
        if not has_defaults:
            _store_enketo_metadata(self.object, enketo_urls)

        return Response(_format_enketo_response(enketo_urls, survey_type))

    # pylint: disable=unused-argument
    @action(methods=["POST", "GET"], detail=False)
    def survey_preview(self, request, **kwargs):
        """Handle survey preview XLSForms."""
        username = request.user.username
        if request.method.upper() == "POST":
            if not username:
                raise ParseError("User has to be authenticated")

            csv_data = request.data.get("body")
            if csv_data:
                random_name = "".join(
                    random.sample("abcdefghijklmnopqrstuvwxyz0123456789", 6)
                )
                rand_name = f"survey_draft_{random_name}.csv"
                csv_file = ContentFile(csv_data)
                csv_name = default_storage.save(
                    upload_to_survey_draft(rand_name, username), csv_file
                )

                result = publish_form(lambda: get_survey_xml(csv_name))

                if result_has_error(result):
                    raise ParseError(result.get("text"))

                return Response(
                    {"unique_string": rand_name, "username": username}, status=200
                )
            raise ParseError("Missing body")

        filename = request.query_params.get("filename")
        username = request.query_params.get("username")

        if not username:
            raise ParseError("Username not provided")
        if not filename:
            raise ParseError("Filename MUST be provided")

        csv_name = upload_to_survey_draft(filename, username)
        result = publish_form(lambda: get_survey_xml(csv_name))
        if result_has_error(result):
            raise ParseError(result.get("text"))

        # pylint: disable=attribute-defined-outside-init
        self.etag_data = result

        return Response(result, status=200)

    def retrieve(self, request, *args, **kwargs):
        """Returns a forms properties."""
        lookup_field = self.lookup_field
        lookup = self.kwargs.get(lookup_field)

        if lookup == self.public_forms_endpoint:
            # pylint: disable=attribute-defined-outside-init
            self.object_list = self._get_public_forms_queryset()

            page = self.paginate_queryset(self.object_list)
            if page is not None:
                serializer = self.get_serializer(page, many=True)
            else:
                serializer = self.get_serializer(self.object_list, many=True)

            return Response(serializer.data)

        xform = self.get_object()
        export_type = kwargs.get("format") or request.query_params.get("format")
        query = request.query_params.get("query")
        token = request.GET.get("token")
        meta = request.GET.get("meta")

        if export_type is None or export_type in ["json", "debug"]:
            # perform default viewset retrieve, no data export
            return super().retrieve(request, *args, **kwargs)

        require_xform_data_access(request.user, xform)

        return custom_response_handler(
            request,
            xform,
            query,
            export_type,
            token,
            meta,
        )

    def _share_admin_refusal(self, request, shares):
        """Refuse appointing a form owner or manager without a grant.

        The role may be named outright or reached through the form's meta
        permissions. A target who already holds the role needs no grant."""
        if not is_gated(GATE_SHARE_FORM_ADMIN):
            return None
        for share in shares:
            granted = admin_roles_granted([self.object], share["role"])
            if not granted:
                continue
            target = User.objects.get(username=share["username"])
            if not holds_roles(target, granted):
                return self.check_step_up(request, GATE_SHARE_FORM_ADMIN)
        return None

    @action(methods=["POST"], detail=True)
    def share(self, request, *args, **kwargs):
        """Perform form sharing."""
        # pylint: disable=attribute-defined-outside-init
        self.object = self.get_object()

        usernames_str = request.data.get("usernames", request.data.get("username"))

        if not usernames_str:
            return Response(status=status.HTTP_400_BAD_REQUEST)

        role = request.data.get("role")  # the serializer validates the role
        xform_id = self.object.pk
        data_list = [
            {"xform": xform_id, "username": username, "role": role}
            for username in usernames_str.split(",")
        ]

        serializer = ShareXFormSerializer(data=data_list, many=True)

        if serializer.is_valid():
            with gated_section():
                lock_project_shares_for_gates(self.object.project_id)
                refusal = self._share_admin_refusal(request, serializer.validated_data)
                if refusal is not None:
                    return refusal
                serializer.save()
        else:
            return Response(data=serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(methods=["POST"], detail=True)
    def clone(self, request, *args, **kwargs):
        """Clone/duplicate an existing form."""
        # pylint: disable=attribute-defined-outside-init
        self.object = self.get_object()
        data = {"xform": self.object.pk, "username": request.data.get("username")}
        project = request.data.get("project_id")
        if project:
            data["project"] = project
        serializer = CloneXFormSerializer(data=data)
        if serializer.is_valid():
            clone_to_user = User.objects.get(username=data["username"])
            if not request.user.has_perm("can_add_xform", clone_to_user.profile):
                user = request.user.username
                account = data["username"]
                raise exceptions.PermissionDenied(
                    detail=_(
                        f"User {user} has no permission to add "
                        f"xforms to account {account}"
                    )
                )
            try:
                xform = serializer.save()
            except IntegrityError as e:
                raise ParseError(
                    "A clone with the same id_string has already been created"
                ) from e
            serializer = XFormSerializer(
                xform.cloned_form, context={"request": request}
            )

            return Response(data=serializer.data, status=status.HTTP_201_CREATED)

        return Response(data=serializer.errors, status=status.HTTP_400_BAD_REQUEST)

    @action(methods=["POST", "GET"], detail=True, url_name="import", url_path="import")
    def data_import(self, request, *args, **kwargs):
        """Endpoint for CSV and XLS data imports
        Calls :py:func:`onadata.libs.utils.csv_import.submit_csv` for POST
        requests passing the `request.FILES.get('csv_file')` upload
        for import and
        :py:func:onadata.libs.utils.csv_import.get_async_csv_submission_status
        for GET requests passing `job_uuid` query param for job progress
        polling and
        :py:func:`onadata.libs.utils.csv_import.submission_xls_to_csv`
        for POST request passing the `request.FILES.get('xls_file')` upload for
        import if xls_file is provided instead of csv_file
        """
        # pylint: disable=attribute-defined-outside-init
        self.object = self.get_object()
        resp = {}
        if request.method == "GET":
            try:
                resp.update(
                    get_async_csv_submission_status(
                        request.query_params.get("job_uuid")
                    )
                )
                self.last_modified_date = timezone.now()
            except ValueError as e:
                raise ParseError(
                    (
                        "The instance of the result is not a "
                        "basestring; the job_uuid variable might "
                        "be incorrect"
                    )
                ) from e
        else:
            csv_file = request.FILES.get("csv_file", None)
            xls_file = request.FILES.get("xls_file", None)

            if csv_file is None and xls_file is None:
                resp.update({"error": _("csv_file and xls_file field empty")})

            else:
                csv_file, error = _prepare_import_csv(csv_file, xls_file)
                if error is not None:
                    return Response(
                        data={"error": error}, status=status.HTTP_400_BAD_REQUEST
                    )

                overwrite = request.query_params.get("overwrite")
                overwrite = (
                    overwrite.lower() == "true"
                    if isinstance(overwrite, str)
                    else overwrite
                )
                size_threshold = settings.CSV_FILESIZE_IMPORT_ASYNC_THRESHOLD
                try:
                    csv_size = csv_file.size
                except AttributeError:
                    csv_size = csv_file.__sizeof__()
                if csv_size < size_threshold:
                    resp.update(
                        submit_csv(
                            request.user.username, self.object, csv_file, overwrite
                        )
                    )
                else:
                    csv_file.seek(0)
                    file_name = getattr(csv_file, "name", xls_file and xls_file.name)
                    upload_to = os.path.join(
                        request.user.username, "csv_imports", file_name
                    )
                    file_name = default_storage.save(upload_to, csv_file)
                    task = submit_csv_async.delay(
                        request.user.username, self.object.pk, file_name, overwrite
                    )
                    if task is None:
                        raise ParseError("Task not found")
                    resp.update({"task_id": task.task_id})

        return Response(
            data=resp,
            status=(
                status.HTTP_200_OK
                if resp.get("error") is None
                else status.HTTP_400_BAD_REQUEST
            ),
        )

    @action(methods=["POST", "GET"], detail=True)
    def csv_import(self, request, *args, **kwargs):
        """Endpoint for CSV data imports
        Calls :py:func:`onadata.libs.utils.csv_import.submit_csv` for POST
        requests passing the `request.FILES.get('csv_file')` upload
        for import and
        :py:func:onadata.libs.utils.csv_import.get_async_csv_submission_status
        for GET requests passing `job_uuid` query param for job progress
        polling
        """
        # pylint: disable=attribute-defined-outside-init
        self.object = self.get_object()
        resp = {}
        if request.method == "GET":
            try:
                resp.update(
                    get_async_csv_submission_status(
                        request.query_params.get("job_uuid")
                    )
                )
                # pylint: disable=attribute-defined-outside-init
                self.last_modified_date = timezone.now()
            except ValueError as e:
                raise ParseError(
                    (
                        "The instance of the result is not a "
                        "basestring; the job_uuid variable might "
                        "be incorrect"
                    )
                ) from e
        else:
            csv_file = request.FILES.get("csv_file", None)
            if csv_file is None:
                resp.update({"error": _("csv_file field empty")})
            else:
                try:
                    _validate_api_upload(
                        csv_file, (CSV_EXTENSION,), DATA_IMPORT_UPLOAD_CONTEXT
                    )
                except UploadValidationError as error:
                    logger.warning("CSV import upload validation failed: %s", error)
                    return Response(
                        data={
                            "error": generic_upload_validation_error_message(csv_file)
                        },
                        status=status.HTTP_400_BAD_REQUEST,
                    )

                overwrite = request.query_params.get("overwrite")
                overwrite = (
                    overwrite.lower() == "true"
                    if isinstance(overwrite, str)
                    else overwrite
                )
                size_threshold = settings.CSV_FILESIZE_IMPORT_ASYNC_THRESHOLD
                if csv_file.size < size_threshold:
                    resp.update(
                        submit_csv(
                            request.user.username, self.object, csv_file, overwrite
                        )
                    )
                else:
                    csv_file.seek(0)
                    upload_to = os.path.join(
                        request.user.username, "csv_imports", csv_file.name
                    )
                    file_name = default_storage.save(upload_to, csv_file)
                    task = submit_csv_async.delay(
                        request.user.username, self.object.pk, file_name, overwrite
                    )
                    if task is None:
                        raise ParseError("Task not found")
                    resp.update({"task_id": task.task_id})

        return Response(
            data=resp,
            status=(
                status.HTTP_200_OK
                if resp.get("error") is None
                else status.HTTP_400_BAD_REQUEST
            ),
        )

    def _update_refusal(self, request, xform, validated_data):
        """Refuse whichever gated change saving ``validated_data`` would make,
        or None. Restoring a protection is never gated."""
        return self.gated_change_refusal(
            request,
            (
                (
                    GATE_TRANSFER_PROJECT,
                    lambda: _moves_to_another_account(xform, validated_data),
                ),
                (GATE_PUBLISH_DATA, lambda: _publishes_data(xform, validated_data)),
                (
                    GATE_FORM_REQUIRE_AUTH,
                    lambda: _drops_require_auth(xform, validated_data),
                ),
                (
                    GATE_DISABLE_FORM_ENCRYPTION,
                    lambda: _disables_encryption(xform, validated_data)
                    or _replaces_public_key(xform, validated_data),
                ),
                (
                    GATE_SHARE_FORM_ADMIN,
                    lambda: _changes_creator(xform, validated_data)
                    or _move_appoints_admins(xform, validated_data),
                ),
            ),
        )

    def _project_named_in(self, request):
        """The pk of the project that ``request`` moves the form to, or None
        when it names none or an invalid one, which validation refuses."""
        data = request.data if isinstance(request.data, dict) else {}
        if "project" not in data:
            return None
        field = self.get_serializer().fields["project"]
        try:
            return field.to_internal_value(data["project"]).pk
        except exceptions.ValidationError:
            return None

    def _locked_for_update(self, request, instance):
        """The form, locked after its project and the project it moves to."""
        if gated_actions():
            lock_projects(instance.project_id, self._project_named_in(request))
        return locked_for_gates(instance)

    def update(self, request, *args, **kwargs):
        """Update a form's properties, the target of PUT and PATCH alike."""
        return self.gated_update(
            request,
            lambda xform, data: self._update_refusal(request, xform, data),
            partial=kwargs.pop("partial", False),
        )

    def partial_update(self, request, *args, **kwargs):
        """Partial update of a form's properties."""
        # pylint: disable=attribute-defined-outside-init
        self.object = self.get_object()
        owner = self.object.user

        # updating the file
        if request.FILES or set(["xls_url", "dropbox_xls_url", "text_xls_form"]) & set(
            request.data
        ):
            if self.object.encrypted and not self.object.is_managed:
                return Response(
                    {"message": _("This form is encrypted and cannot be replaced.")},
                    status=status.HTTP_400_BAD_REQUEST,
                )

            return _try_update_xlsform(request, self.object, owner)

        try:
            return super().partial_update(request, *args, **kwargs)
        except XLSFormError as e:
            raise ParseError(str(e)) from e

    @action(methods=["DELETE", "GET"], detail=True)
    def delete_async(self, request, *args, **kwargs):
        """Delete asynchronous endpoint `/api/v1/forms/{pk}/delete_async`."""
        resp = {}
        resp_code = status.HTTP_400_BAD_REQUEST
        if request.method == "DELETE":
            xform = self.get_object()
            resp = {
                "job_uuid": tasks.delete_xform_async.delay(
                    xform.pk, request.user.id
                ).task_id,
                "time_async_triggered": datetime.now(),
            }

            # clear project from cache
            clear_project_owner_cache(xform.project.pk)
            resp_code = status.HTTP_202_ACCEPTED

        if request.method == "GET":
            job_uuid = request.query_params.get("job_uuid")
            resp = tasks.get_async_status(job_uuid)
            resp_code = status.HTTP_202_ACCEPTED
            # pylint: disable=attribute-defined-outside-init
            self.etag_data = f"{timezone.now()}"

        return Response(data=resp, status=resp_code)

    def destroy(self, request, *args, **kwargs):
        """Soft deletes a form - `DELETE /api/v1/forms/{pk}`"""
        xform = self.get_object()
        user = request.user
        xform.soft_delete(user=user)

        return Response(status=status.HTTP_204_NO_CONTENT)

    @action(methods=["GET"], detail=True)
    def versions(self, request, *args, **kwargs):
        """Returns all form versions."""
        xform = self.get_object()
        version_id = kwargs.get("version_id")
        requested_format = kwargs.get("format") or "json"

        if version_id:
            version = get_object_or_404(XFormVersion, version=version_id, xform=xform)
            return response_for_format(version, format=requested_format)

        queryset = XFormVersion.objects.filter(xform=xform)
        serializer = XFormVersionListSerializer(
            queryset, many=True, context={"request": request}
        )

        return Response(data=serializer.data, status=status.HTTP_200_OK)

    # pylint: disable=unused-argument
    @action(methods=["GET"], detail=True)
    def bbox(self, request, *args, **kwargs):
        """Return the bounding box of all geolocated submissions.

        Shape: ``{"bbox": [min_lng, min_lat, max_lng, max_lat] | null}``.
        ``null`` when the form has no geolocated submissions. Used by the
        frontend tile map to fit the viewport on load without fetching the
        full submission set. Cached and busted on submission create/edit/delete.
        """
        xform = self.get_object()
        require_xform_data_access(request.user, xform)

        cache_key = f"{XFORM_BBOX_CACHE}{xform.pk}"
        cached = safe_cache_get(cache_key)
        if cached is not None:
            return Response(cached)

        data = {"bbox": compute_instance_bbox([xform.pk])}
        safe_cache_set(cache_key, data, get_bbox_cache_ttl())
        return Response(data)

    @action(methods=["GET"], detail=True)
    def export_async(self, request, *args, **kwargs):
        """Returns the status of an async export."""
        xform = self.get_object()
        require_xform_data_access(request.user, xform)

        export_type = request.query_params.get("format")

        if export_type:
            try:
                _get_export_type(export_type)

            except exceptions.ParseError:
                payload = {"details": _("Export format not supported")}
                return Response(
                    data=payload,
                    status=status.HTTP_403_FORBIDDEN,
                    content_type="application/json",
                )

        job_uuid = request.query_params.get("job_uuid")

        if export_type in ["csvzip", "savzip"]:
            # Overide renderer and mediatype because all response are
            # suppose to be in json
            # TODO: Avoid overiding the format query param for export type
            #  DRF uses format to select the renderer
            self.request.accepted_renderer = renderers.JSONRenderer()
            self.request.accepted_mediatype = "application/json"

        if job_uuid:
            try:
                resp = get_async_response(job_uuid, request, xform)
            except Export.DoesNotExist:
                # if this does not exist retry it against the primary
                try:
                    with use_master:
                        resp = get_async_response(job_uuid, request, xform)
                except NameError:
                    resp = get_async_response(job_uuid, request, xform)
        else:
            query = request.query_params.get("query")
            token = request.query_params.get("token")
            meta = request.query_params.get("meta")
            data_id = request.query_params.get("data_id")
            options = parse_request_export_options(request.query_params)
            options["host"] = request.get_host()
            options.update(
                {
                    "meta": meta,
                    "token": token,
                    "data_id": data_id,
                }
            )

            if query:
                options.update({"query": query})

            resp = process_async_export(request, xform, export_type, options)

            if isinstance(resp, HttpResponseRedirect):
                payload = {"details": _("Google authorization needed"), "url": resp.url}
                return Response(
                    data=payload,
                    status=status.HTTP_403_FORBIDDEN,
                    content_type="application/json",
                )

        # pylint: disable=attribute-defined-outside-init
        self.etag_data = f"{timezone.now()}"

        return Response(
            data=resp,
            status=status.HTTP_202_ACCEPTED,
            content_type="application/json",
        )

    def _get_streaming_response(self):
        """
        Get a StreamingHttpResponse response object
        """
        # use queryset_iterator.  Will need to change this to the Django
        # native .iterator() method when we upgrade to django version 2
        # because in Django 2 .iterator() has support for chunk size
        queryset = self.object_list.instance

        def get_json_string(item):
            return json.dumps(
                XFormBaseSerializer(
                    instance=item, context={"request": self.request}
                ).data
            )

        # pylint: disable=http-response-with-content-type-json
        response = StreamingHttpResponse(
            json_stream(queryset, get_json_string), content_type="application/json"
        )

        # calculate etag value and add it to response headers
        if hasattr(self, "etag_data"):
            self.set_etag_header(None, self.etag_data)

        self.set_cache_control(response)

        # set headers on streaming response
        for k, v in self.headers.items():
            response[k] = v

        return response

    def list(self, request, *args, **kwargs):
        """List forms API endpoint `GET /api/v1/forms`."""
        stream_data = getattr(settings, "STREAM_DATA", False)
        # pylint: disable=attribute-defined-outside-init
        try:
            self.object_list = self.filter_queryset(self.get_queryset())
            last_modified = self.object_list.values_list(
                "date_modified", flat=True
            ).order_by("-date_modified")
            page = self.paginate_queryset(self.object_list)
            if last_modified:
                self.etag_data = last_modified[0].isoformat()
            if page:
                self.object_list = self.get_serializer(page, many=True)
            else:
                self.object_list = self.get_serializer(self.object_list, many=True)
            if stream_data:
                resp = self._get_streaming_response()
            else:
                serializer = self.object_list
                resp = Response(serializer.data, status=status.HTTP_200_OK)
        except XLSFormError as e:
            resp = HttpResponseBadRequest(e)

        return resp

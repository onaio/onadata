# -*- coding: utf-8 -*-
# pylint: disable=too-many-lines
"""
Main views.
"""

import json
import os
from datetime import datetime
from http import HTTPStatus

from django import forms
from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.contrib.contenttypes.models import ContentType
from django.core.cache import cache
from django.core.exceptions import ValidationError
from django.core.files.storage import default_storage, storages
from django.db import IntegrityError, connections, transaction
from django.http import (
    Http404,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseForbidden,
    HttpResponseNotFound,
    HttpResponseRedirect,
    JsonResponse,
)
from django.shortcuts import get_object_or_404, render
from django.template import loader
from django.urls import reverse
from django.utils.html import conditional_escape
from django.utils.http import content_disposition_header
from django.utils.translation import gettext as _
from django.views import static
from django.views.decorators.http import require_GET, require_http_methods, require_POST

from bson import json_util
from bson.objectid import ObjectId
from guardian.shortcuts import assign_perm, remove_perm
from oauth2_provider.forms import AllowForm
from oauth2_provider.views.application import (
    ApplicationRegistration,
    ApplicationUpdate,
)
from oauth2_provider.views.base import AuthorizationView, TokenView
from oauth2_provider.views.device import DeviceConfirmForm, DeviceConfirmView
from rest_framework.authtoken.models import Token
from rest_framework.exceptions import AuthenticationFailed

import onadata
from onadata.apps.logger.models import Attachment, Instance, Project, XForm
from onadata.apps.logger.models.xform import get_forms_shared_with_user
from onadata.apps.logger.views import enter_data
from onadata.apps.logger.xform_instance_parser import XLSFormError
from onadata.apps.main.forms import (
    ActivateSMSSupportForm,
    DataLicenseForm,
    ExternalExportForm,
    FormLicenseForm,
    MapboxLayerForm,
    MediaForm,
    PermissionForm,
    QuickConverter,
    QuickConverterFile,
    QuickConverterURL,
    SourceForm,
    SupportDocForm,
    UserProfileForm,
)
from onadata.apps.main.models import AuditLog, MetaData, UserProfile
from onadata.apps.sms_support.autodoc import get_autodoc_for
from onadata.apps.sms_support.providers import providers_doc
from onadata.apps.sms_support.tools import check_form_sms_compatibility, is_sms_related
from onadata.apps.viewer.models.data_dictionary import DataDictionary, upload_to
from onadata.apps.viewer.models.export import Export
from onadata.apps.viewer.models.parsed_instance import (
    DATETIME_FORMAT,
    ParsedInstance,
    _get_sort_fields,
    query_count,
    query_data,
    query_fields_data,
)
from onadata.apps.viewer.views import attachment_url
from onadata.libs.authentication import (
    add_login_attempt,
    assert_not_locked_out,
    authenticate_media_request,
    get_client_ip,
    get_lockout_username,
    media_auth_challenge,
)
from onadata.libs.exceptions import EnketoError
from onadata.libs.permissions import CAN_VIEW_PROJECT
from onadata.libs.stepup.drf import locked_for_gates, locked_form_for_gates
from onadata.libs.stepup.gate import refusal_reason
from onadata.libs.stepup.owners import primary_form_owners
from onadata.libs.stepup.pages import (
    gated_profile_values,
    refuse_gated_changes,
    refuse_page_action,
)
from onadata.libs.stepup.policy import GATE_AUTHORIZE_OAUTH_APP, GATE_PUBLISH_DATA
from onadata.libs.utils.decorators import is_owner
from onadata.libs.utils.export_tools import upload_template_for_external_export
from onadata.libs.utils.log import Actions, audit_log
from onadata.libs.utils.logger_tools import (
    publish_form,
    response_with_mimetype_and_name,
)
from onadata.libs.utils.qrcode import generate_qrcode
from onadata.libs.utils.upload_validation import sanitized_original_filename
from onadata.libs.utils.user_auth import (
    add_cors_headers,
    check_and_set_user,
    check_and_set_user_and_form,
    get_user_default_project,
    get_xform_and_perms,
    get_xform_users_with_perms,
    has_attachment_permission,
    has_permission,
    helper_auth_helper,
    set_profile_data,
)
from onadata.libs.utils.viewer_tools import get_enketo_urls, get_form

# pylint: disable=invalid-name
User = get_user_model()


def home(request):
    """Default landing view."""
    if request.user.username:
        return HttpResponseRedirect(
            reverse(profile, kwargs={"username": request.user.username})
        )

    return render(request, "home.html")


@login_required
def login_redirect(request):
    """Redirects a user to their profile page on successful login."""
    return HttpResponseRedirect(
        reverse(profile, kwargs={"username": request.user.username})
    )


# pylint: disable=unused-argument
@require_POST
@login_required
def clone_xlsform(request, username):
    """
    Copy a public/Shared form to a users list of forms.
    Eliminates the need to download Excel File and upload again.
    """
    to_username = request.user.username
    message = {"type": None, "text": "...."}
    message_list = []

    def set_form():
        """Publishes the XLSForm creating a DataDictionary object."""
        form_owner = request.POST.get("username")
        id_string = request.POST.get("id_string")
        xform = XForm.objects.get(
            user__username__iexact=form_owner,
            id_string__iexact=id_string,
            deleted_at__isnull=True,
        )
        if id_string and id_string[0].isdigit():
            id_string = "_" + id_string
        path = xform.xls.name
        if default_storage.exists(path):
            project = get_user_default_project(request.user)
            xls_file = upload_to(
                None, f"{id_string}{XForm.CLONED_SUFFIX}.xlsx", to_username
            )
            xls_data = default_storage.open(path)
            xls_file = default_storage.save(xls_file, xls_data)
            survey = DataDictionary.objects.create(
                user=request.user, xls=xls_file, project=project
            ).survey
            # log to cloner's account
            audit = {}
            audit_log(
                Actions.FORM_CLONED,
                request.user,
                request.user,
                _("Cloned form '%(id_string)s'.") % {"id_string": survey.id_string},
                audit,
                request,
            )
            clone_form_url = reverse(
                show,
                kwargs={
                    "username": to_username,
                    "id_string": xform.id_string + XForm.CLONED_SUFFIX,
                },
            )
            profile_url = reverse(profile, kwargs={"username": to_username})
            profile_url_link = f'<a href="{profile_url}">profile</a>.'
            form_url_link = f'<a href="{clone_form_url}">{survey.id_string}</a> '
            return {
                "type": "alert-success",
                "text": _(
                    f"Successfully cloned to {form_url_link} into your "
                    f"{profile_url_link}"
                ),
            }
        return {}

    form_result = publish_form(set_form)
    if form_result["type"] == "alert-success":
        # comment the following condition (and else)
        # when we want to enable sms check for all.
        # until then, it checks if form barely related to sms
        if is_sms_related(form_result.get("form_o")):
            form_result_sms = check_form_sms_compatibility(form_result)
            message_list = [form_result, form_result_sms]
        else:
            message = form_result
    else:
        message = form_result

    context = {"message": message, "message_list": message_list}

    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        res = (
            loader.render_to_string("message.html", context=context, request=request)
            .replace("'", r"\'")
            .replace("\n", "")
        )

        return HttpResponse(f"$('#mfeedback').html('{res}').show();")

    return HttpResponse(message["text"])


# pylint: disable=too-many-locals
def profile(request, username):
    """Show user profiles page view."""
    content_user = get_object_or_404(User, username__iexact=username)
    form = QuickConverter()
    data = {"form": form}

    # xlsform submission...
    if request.method == "POST" and request.user.is_authenticated:

        def set_form():
            """Publishes the XLSForm."""
            form = QuickConverter(request.POST, request.FILES)
            survey = form.publish(request.user).survey
            audit = {}
            audit_log(
                Actions.FORM_PUBLISHED,
                request.user,
                content_user,
                _("Published form '%(id_string)s'.") % {"id_string": survey.id_string},
                audit,
                request,
            )
            enketo_webform_url = reverse(
                enter_data, kwargs={"username": username, "id_string": survey.id_string}
            )
            return {
                "type": "alert-success",
                "preview_url": reverse(
                    enketo_preview,
                    kwargs={"username": username, "id_string": survey.id_string},
                ),
                "text": _(
                    f"Successfully published {survey.id_string}."
                    f' <a href="{enketo_webform_url}">Enter Web Form</a>'
                    ' or <a href="#preview-modal" data-toggle="modal">'
                    "Preview Web Form</a>"
                ),
                "form_o": survey,
            }

        form_result = publish_form(set_form)
        if form_result["type"] == "alert-success":
            # comment the following condition (and else)
            # when we want to enable sms check for all.
            # until then, it checks if form barely related to sms
            if is_sms_related(form_result.get("form_o")):
                form_result_sms = check_form_sms_compatibility(form_result)
                data["message_list"] = [form_result, form_result_sms]
            else:
                data["message"] = form_result
        else:
            data["message"] = form_result

    # profile view...
    # for the same user -> dashboard
    if content_user == request.user:
        show_dashboard = True
        all_forms = content_user.xforms.filter(deleted_at__isnull=True).count()
        form = QuickConverterFile()
        form_url = QuickConverterURL()

        request_url = request.build_absolute_uri(f"/{request.user.username}")
        url = request_url.replace("http://", "https://")
        xforms = (
            XForm.objects.filter(user=content_user, deleted_at__isnull=True)
            .select_related("user")
            .only(
                "id",
                "id_string",
                "downloadable",
                "shared",
                "shared_data",
                "user__username",
                "num_of_submissions",
                "title",
                "last_submission_time",
                "instances_with_geopoints",
                "encrypted",
                "date_created",
            )
        )
        user_xforms = xforms
        # forms shared with user
        forms_shared_with = get_forms_shared_with_user(content_user).only(
            "id",
            "id_string",
            "downloadable",
            "shared",
            "shared_data",
            "user__username",
            "num_of_submissions",
            "title",
            "last_submission_time",
            "instances_with_geopoints",
            "encrypted",
            "date_created",
        )
        xforms_list = [
            {
                "id": "published",
                "xforms": user_xforms,
                "title": _("Published Forms"),
                "small": _("Export, map, and view submissions."),
            },
            {
                "id": "shared",
                "xforms": forms_shared_with,
                "title": _("Shared Forms"),
                "small": _("List of forms shared with you."),
            },
        ]
        data.update(
            {
                "all_forms": all_forms,
                "show_dashboard": show_dashboard,
                "form": form,
                "form_url": form_url,
                "url": url,
                "user_xforms": user_xforms,
                "xforms_list": xforms_list,
                "forms_shared_with": forms_shared_with,
            }
        )
    # for any other user -> profile
    set_profile_data(data, content_user)

    try:
        resp = render(request, "profile.html", data)
    except XLSFormError as e:
        resp = HttpResponseBadRequest(str(e))

    return resp


def members_list(request):
    """Show members list page view."""
    if not request.user.is_staff and not request.user.is_superuser:
        return HttpResponseForbidden(_("Forbidden."))
    users = User.objects.all()
    template = "people.html"

    return render(request, template, {"template": template, "users": users})


@login_required
def profile_settings(request, username):
    """User profile settings page view."""
    if request.user.username != username:
        return HttpResponseNotFound("Page not found")
    content_user = check_and_set_user(request, username)
    if isinstance(content_user, str):
        return HttpResponseRedirect(content_user)

    user_profile, _created = UserProfile.objects.get_or_create(user=content_user)
    if request.method == "POST":
        return _post_profile_settings(request, content_user, user_profile)
    form = UserProfileForm(instance=user_profile, initial={"email": content_user.email})
    return render(
        request, "settings.html", {"content_user": content_user, "form": form}
    )


@transaction.atomic
def _post_profile_settings(request, content_user, user_profile):
    """Save the settings form, unless it changes a gated value without a
    grant.

    The gate compares against the profile and user rows as they are once
    locked, and the locks hold through both saves. A concurrent change cannot
    come between them and be overwritten."""
    user_profile = locked_for_gates(user_profile)
    user_profile.user = locked_for_gates(user_profile.user)
    # Taken before validation, which writes the posted values onto
    # user_profile.
    gated_before = gated_profile_values(
        user_profile.require_auth, user_profile.user.email, user_profile.metadata
    )
    form = UserProfileForm(request.POST, instance=user_profile)
    if not form.is_valid():
        return render(
            request, "settings.html", {"content_user": content_user, "form": form}
        )
    refusal = refuse_gated_changes(
        request,
        gated_before,
        gated_profile_values(
            form.cleaned_data["require_auth"],
            form.cleaned_data["email"],
            form.cleaned_data["metadata"],
        ),
    )
    if refusal is not None:
        return refusal
    form.instance.user.email = form.cleaned_data["email"]
    form.instance.user.save()
    form.save()
    # todo: add string rep. of settings to see what changed
    audit_log(
        Actions.PROFILE_SETTINGS_UPDATED,
        request.user,
        content_user,
        _("Profile settings updated."),
        {},
        request,
    )
    return HttpResponseRedirect(
        reverse(public_profile, kwargs={"username": request.user.username})
    )


@require_GET
def public_profile(request, username):
    """Show user's public profile page view."""
    content_user = check_and_set_user(request, username)
    if isinstance(content_user, str):
        return HttpResponseRedirect(content_user)

    data = {}
    set_profile_data(data, content_user)
    data["is_owner"] = request.user == content_user
    audit = {}
    audit_log(
        Actions.PUBLIC_PROFILE_ACCESSED,
        request.user,
        content_user,
        _("Public profile accessed."),
        audit,
        request,
    )

    return render(request, "profile.html", data)


@login_required
def dashboard(request):
    """Show the dashboard page view."""
    content_user = request.user
    data = {
        "form": QuickConverter(),
        "content_user": content_user,
        "url": request.build_absolute_uri(f"/{request.user.username}"),
    }
    set_profile_data(data, content_user)

    return render(request, "dashboard.html", data)


def redirect_to_public_link(request, uuid):
    """Redirects to the public link of the form."""
    xform = get_object_or_404(XForm, uuid=uuid, deleted_at__isnull=True)
    request.session["public_link"] = (
        xform.uuid if MetaData.public_link(xform) else False
    )

    return HttpResponseRedirect(
        reverse(
            show, kwargs={"username": xform.user.username, "id_string": xform.id_string}
        )
    )


def set_xform_owner_data(data, xform, request, username, id_string):
    """Set xform owner page view."""
    data["sms_support_form"] = ActivateSMSSupportForm(
        initial={
            "enable_sms_support": xform.allows_sms,
            "sms_id_string": xform.sms_id_string,
        }
    )
    if not xform.allows_sms:
        data["sms_compatible"] = check_form_sms_compatibility(
            None, json_survey=xform.json_dict()
        )
    else:
        url_root = request.build_absolute_uri("/")[:-1]
        data["sms_providers_doc"] = providers_doc(
            url_root=url_root, username=username, id_string=id_string
        )
        data["url_root"] = url_root

    data["form_license_form"] = FormLicenseForm(initial={"value": data["form_license"]})
    data["data_license_form"] = DataLicenseForm(initial={"value": data["data_license"]})
    data["doc_form"] = SupportDocForm()
    data["source_form"] = SourceForm()
    data["media_form"] = MediaForm()
    data["mapbox_layer_form"] = MapboxLayerForm()
    data["external_export_form"] = ExternalExportForm()
    users_with_perms = []

    for perm in get_xform_users_with_perms(xform).items():
        has_perm = []
        if "change_xform" in perm[1]:
            has_perm.append(_("Can Edit"))
        if "view_xform" in perm[1]:
            has_perm.append(_("Can View"))
        if "report_xform" in perm[1]:
            has_perm.append(_("Can submit to"))
        users_with_perms.append((perm[0], " | ".join(has_perm)))
    data["users_with_perms"] = users_with_perms
    data["permission_form"] = PermissionForm(username)


@require_GET
def show(request, username=None, id_string=None, uuid=None):
    """Show form page view."""
    if uuid:
        return redirect_to_public_link(request, uuid)

    xform, is_xform_owner, can_edit, can_view = get_xform_and_perms(
        username, id_string, request
    )
    # no access
    if not (xform.shared or can_view or request.session.get("public_link")):
        return HttpResponseRedirect(reverse(home))

    data = {}
    data["cloned"] = (
        len(
            XForm.objects.filter(
                user__username__iexact=request.user.username,
                id_string__iexact=id_string + XForm.CLONED_SUFFIX,
                deleted_at__isnull=True,
            )
        )
        > 0
    )
    try:
        data["public_link"] = MetaData.public_link(xform)
        data["is_owner"] = is_xform_owner
        data["can_edit"] = can_edit
        data["can_view"] = can_view or request.session.get("public_link")
        data["xform"] = xform
        data["content_user"] = xform.user
        data["base_url"] = f"https://{request.get_host()}"
        data["source"] = MetaData.source(xform)
        data["form_license"] = MetaData.form_license(xform)
        data["data_license"] = MetaData.data_license(xform)
        data["supporting_docs"] = MetaData.supporting_docs(xform)
        data["media_upload"] = MetaData.media_upload(xform)
        data["mapbox_layer"] = MetaData.mapbox_layer_upload(xform)
        data["external_export"] = MetaData.external_export(xform)
    except XLSFormError as e:
        return HttpResponseBadRequest(str(e))

    if is_xform_owner:
        set_xform_owner_data(data, xform, request, username, id_string)

    if xform.allows_sms:
        data["sms_support_doc"] = get_autodoc_for(xform)

    return render(request, "show.html", data)


@login_required
@require_GET
def api_token(request, username=None):
    """Show user's API Token page view."""
    if request.user.username == username:
        user = get_object_or_404(User, username=username)
        data = {}
        data["token_key"], _created = Token.objects.get_or_create(user=user)

        return render(request, "api_token.html", data)

    return HttpResponseForbidden(_("Permission denied."))


# pylint: disable=too-many-locals,too-many-branches
@require_http_methods(["GET", "OPTIONS"])
def api(request, username=None, id_string=None):  # noqa C901
    """
    Returns all results as JSON.  If a parameter string is passed,
    it takes the 'query' parameter, converts this string to a dictionary, an
    that is then used as a MongoDB query string.

    NOTE: only a specific set of operators are allow, currently $or and $and.
    Please send a request if you'd like another operator to be enabled.

    NOTE: Your query must be valid JSON, double check it here,
    http://json.parser.online.fr/

    E.g. api?query='{"last_name": "Smith"}'
    """
    if request.method == "OPTIONS":
        response = HttpResponse()
        add_cors_headers(response)

        return response

    helper_auth_helper(request)
    helper_auth_helper(request)
    xform, _owner = check_and_set_user_and_form(username, id_string, request)

    if not xform:
        return HttpResponseForbidden(_("Not shared."))

    query = request.GET.get("query")

    try:
        args = {
            "xform": xform,
            "query": query,
            "fields": request.GET.get("fields"),
            "sort": request.GET.get("sort"),
        }

        if "page" in request.GET:
            page = int(request.GET.get("page"))
            page_size = request.GET.get("page_size", request.GET.get("limit"))

            if page_size:
                page_size = int(page_size)
            else:
                page_size = 100

            start_index = (page - 1) * page_size
            args["start_index"] = start_index
            args["limit"] = page_size

        if "start" in request.GET:
            args["start_index"] = int(request.GET.get("start"))

        if "limit" in request.GET:
            args["limit"] = int(request.GET.get("limit"))

        if "count" in request.GET and int(request.GET.get("count")) > 0:
            count = query_count(xform, query)
            cursor = [{"count": count}]

        else:
            has_json_fields = False

            if args.get("sort"):
                sort_fields = _get_sort_fields(args.get("sort"))
                # pylint: disable=protected-access
                has_json_fields = ParsedInstance._has_json_fields(sort_fields)

            should_query_json_fields = bool(args.get("fields")) or has_json_fields

            if should_query_json_fields:
                cursor = list(query_fields_data(**args))

            else:
                args.pop("fields")
                # pylint: disable=unexpected-keyword-arg
                cursor = list(query_data(**args))

    except (ValueError, TypeError) as e:
        return HttpResponseBadRequest(conditional_escape(str(e)))

    if "callback" in request.GET and request.GET.get("callback") != "":
        callback = request.GET.get("callback")
        response_text = json_util.dumps(cursor)
        response_text = f"{callback}({response_text})"
        response = HttpResponse(response_text)
    else:
        response = JsonResponse(cursor, safe=False)

    add_cors_headers(response)

    return response


@require_GET
def public_api(request, username, id_string):
    """
    Returns public information about the form as JSON
    """
    xform = get_form(
        {"user__username__iexact": username, "id_string__iexact": id_string}
    )

    datetime_format = "%Y-%m-%d %H:%M:%S"
    exports = {
        "username": xform.user.username,
        "id_string": xform.id_string,
        "bamboo_dataset": xform.bamboo_dataset,
        "shared": xform.shared,
        "shared_data": xform.shared_data,
        "downloadable": xform.downloadable,
        "title": xform.title,
        "date_created": xform.date_created.strftime(datetime_format),
        "date_modified": xform.date_modified.strftime(datetime_format),
        "uuid": xform.uuid,
    }

    return JsonResponse(exports)


_PUBLIC_FLAGS = {"data": "shared_data", "form": "shared"}

#: The column each ``toggle_shared`` value of the edit page flips.
_TOGGLED_FIELDS = {**_PUBLIC_FLAGS, "active": "downloadable"}


def _refuse_making_public(request, xform):
    """``None``, or a 403 for sharing a form or its data without a grant.
    Unsharing is never gated."""
    flag = _PUBLIC_FLAGS.get(request.POST["toggle_shared"])
    if flag is None or getattr(xform, flag):
        return None
    return refuse_page_action(
        request, GATE_PUBLISH_DATA, owners=primary_form_owners(xform)
    )


@transaction.atomic
def _toggle_visibility(request, xform, owner, id_string):
    """Toggle the flag that ``toggle_shared`` names and save it, or return a
    403 for sharing without a grant.

    The row is locked and read again before the check, and the lock holds
    through the write."""
    locked_form_for_gates(xform)
    refusal = _refuse_making_public(request, xform)
    if refusal is not None:
        return refusal
    if request.POST["toggle_shared"] == "data":
        audit = {"xform": xform.id_string}
        old_shared = _("shared") if xform.shared_data else _("not shared")
        new_shared = _("shared") if not xform.shared_data else _("not shared")
        audit_log(
            Actions.FORM_UPDATED,
            request.user,
            owner,
            _(
                f"Data sharing updated for '{id_string}' from "
                f"'{old_shared}' to '{new_shared}'."
            ),
            audit,
            request,
        )
        xform.shared_data = not xform.shared_data
    elif request.POST["toggle_shared"] == "form":
        audit = {"xform": xform.id_string}
        old_shared = _("shared") if xform.shared else _("not shared")
        new_shared = _("shared") if not xform.shared else _("not shared")
        audit_log(
            Actions.FORM_UPDATED,
            request.user,
            owner,
            _(
                f"Form sharing for '{xform.id_string}' updated "
                f"from '{old_shared}' to '{new_shared}'."
            ),
            audit,
            request,
        )
        xform.shared = not xform.shared
    elif request.POST["toggle_shared"] == "active":
        audit = {"xform": xform.id_string}
        old_shared = _("shared") if xform.downloadable else _("not shared")
        new_shared = _("shared") if not xform.downloadable else _("not shared")
        audit_log(
            Actions.FORM_UPDATED,
            request.user,
            owner,
            _(
                f"Active status for '{xform.id_string}' updated from "
                f"'{old_shared}' to '{new_shared}'."
            ),
            audit,
            request,
        )
        xform.downloadable = not xform.downloadable
    toggled = _TOGGLED_FIELDS.get(request.POST["toggle_shared"])
    if toggled is not None:
        xform.update(update_fields=[toggled, "date_modified"])
    return None


# pylint: disable=too-many-locals,too-many-branches,too-many-statements
@login_required
def edit(request, username, id_string):  # noqa C901
    """Edit form page view."""
    xform = XForm.objects.get(
        user__username__iexact=username,
        id_string__iexact=id_string,
        deleted_at__isnull=True,
    )
    owner = xform.user

    if username == request.user.username or request.user.has_perm(
        "logger.change_xform", xform
    ):
        # Only the columns an edit changes are saved. A full save would write
        # back a visibility, require_auth or encryption that another request
        # changed after this one read the form.
        changed = ["date_modified"]
        if request.POST.get("description") or request.POST.get("description") == "":
            audit = {"xform": xform.id_string}
            old_description = xform.description
            new_description = request.POST["description"]
            audit_log(
                Actions.FORM_UPDATED,
                request.user,
                owner,
                _(
                    f"Description for '{id_string}' updated from "
                    f"'{old_description}' to '{new_description}'."
                ),
                audit,
                request,
            )
            xform.description = request.POST["description"]
            changed.append("description")
        elif request.POST.get("title"):
            audit = {"xform": xform.id_string}
            old_title = (xform.title,)
            new_title = (request.POST.get("title"),)
            audit_log(
                Actions.FORM_UPDATED,
                request.user,
                owner,
                _(
                    f"Title for '{id_string}' updated from "
                    f"'{old_title}' to '{new_title}'."
                )
                % {
                    "id_string": xform.id_string,
                },
                audit,
                request,
            )
            xform.title = request.POST["title"]
            changed.append("title")
        elif request.POST.get("toggle_shared"):
            refusal = _toggle_visibility(request, xform, owner, id_string)
            if refusal is not None:
                return refusal
        elif request.POST.get("form-license"):
            audit = {"xform": xform.id_string}
            form_license = request.POST["form-license"]
            audit_log(
                Actions.FORM_UPDATED,
                request.user,
                owner,
                _(
                    f"Form License for '{xform.id_string}' updated to "
                    f"'{form_license}'."
                ),
                audit,
                request,
            )
            MetaData.form_license(xform, request.POST["form-license"])
        elif request.POST.get("data-license"):
            audit = {"xform": xform.id_string}
            data_license = request.POST["data-license"]
            audit_log(
                Actions.FORM_UPDATED,
                request.user,
                owner,
                _(
                    f"Data license for '{xform.id_string}' updated to "
                    f"'{data_license}'."
                ),
                audit,
                request,
            )
            MetaData.data_license(xform, request.POST["data-license"])
        elif request.POST.get("source") or request.FILES.get("source"):
            audit = {"xform": xform.id_string}
            source = request.POST.get("source")
            audit_log(
                Actions.FORM_UPDATED,
                request.user,
                owner,
                _("Source for '%(id_string)s' updated to '%(source)s'.")
                % {"id_string": xform.id_string, "source": source},
                audit,
                request,
            )
            MetaData.source(
                xform, request.POST.get("source"), request.FILES.get("source")
            )
        elif request.POST.get("enable_sms_support_trigger") is not None:
            sms_support_form = ActivateSMSSupportForm(request.POST)
            if sms_support_form.is_valid():
                audit = {"xform": xform.id_string}
                enabled = sms_support_form.cleaned_data.get("enable_sms_support")
                if enabled:
                    audit_action = Actions.SMS_SUPPORT_ACTIVATED
                    audit_message = _("SMS Support Activated on")
                else:
                    audit_action = Actions.SMS_SUPPORT_DEACTIVATED
                    audit_message = _("SMS Support Deactivated on")
                audit_log(
                    audit_action,
                    request.user,
                    owner,
                    audit_message,
                    audit,
                    request,
                )
                # stored previous states to be able to rollback form status
                # in case we can't save.
                previous_allow_sms = xform.allows_sms
                pid = xform.sms_id_string
                xform.allows_sms = enabled
                xform.sms_id_string = sms_support_form.cleaned_data.get("sms_id_string")
                compat = check_form_sms_compatibility(None, xform.json_dict())
                if compat["type"] == "alert-error":
                    xform.allows_sms = False
                    xform.sms_id_string = pid
                try:
                    xform.save(update_fields=["allows_sms", "sms_id_string"])
                except IntegrityError:
                    # unfortunately, there's no feedback mechanism here
                    xform.allows_sms = previous_allow_sms
                    xform.sms_id_string = pid

        elif request.POST.get("media_url"):
            uri = request.POST.get("media_url")
            MetaData.media_add_uri(xform, uri)
        elif request.FILES.get("media"):
            audit = {"xform": xform.id_string}
            audit_log(
                Actions.FORM_UPDATED,
                request.user,
                owner,
                _("Media added to '%(id_string)s'.") % {"id_string": xform.id_string},
                audit,
                request,
            )
            for media_file in request.FILES.getlist("media"):
                try:
                    MetaData.media_upload(xform, media_file)
                except ValidationError as error:
                    return HttpResponseBadRequest("; ".join(error.messages))
        elif request.POST.get("map_name"):
            mapbox_layer = MapboxLayerForm(request.POST)
            if mapbox_layer.is_valid():
                audit = {"xform": xform.id_string}
                audit_log(
                    Actions.FORM_UPDATED,
                    request.user,
                    owner,
                    _("Map layer added to '%(id_string)s'.")
                    % {"id_string": xform.id_string},
                    audit,
                    request,
                )
                MetaData.mapbox_layer_upload(xform, mapbox_layer.cleaned_data)
        elif request.FILES.get("doc"):
            audit = {"xform": xform.id_string}
            audit_log(
                Actions.FORM_UPDATED,
                request.user,
                owner,
                _("Supporting document added to '%(id_string)s'.")
                % {"id_string": xform.id_string},
                audit,
                request,
            )
            try:
                MetaData.supporting_docs(xform, request.FILES.get("doc"))
            except ValidationError as error:
                return HttpResponseBadRequest("; ".join(error.messages))
        elif request.POST.get("template_token") and request.POST.get("template_token"):
            template_name = request.POST.get("template_name")
            template_token = request.POST.get("template_token")
            audit = {"xform": xform.id_string}
            audit_log(
                Actions.FORM_UPDATED,
                request.user,
                owner,
                _("External export added to '%(id_string)s'.")
                % {"id_string": xform.id_string},
                audit,
                request,
            )
            merged = template_name + "|" + template_token
            MetaData.external_export(xform, merged)
        elif request.POST.get("external_url") and request.FILES.get("xls_template"):
            template_upload_name = request.POST.get("template_upload_name")
            external_url = request.POST.get("external_url")
            xls_template = request.FILES.get("xls_template")

            result = upload_template_for_external_export(external_url, xls_template)
            status_code = result.split("|")[0]
            token = result.split("|")[1]
            if status_code == "201":
                data_value = template_upload_name + "|" + external_url + "/xls/" + token
                MetaData.external_export(xform, data_value=data_value)

        xform.update(update_fields=changed)

        if request.headers.get("x-requested-with") == "XMLHttpRequest":
            return HttpResponse(_("Updated succeeded."))
        return HttpResponseRedirect(
            reverse(show, kwargs={"username": username, "id_string": id_string})
        )

    return HttpResponseForbidden(_("Update failed."))


def getting_started(request):
    """The getting started page view."""
    template = "getting_started.html"

    return render(request, "base.html", {"template": template})


def support(request):
    """The support page view."""
    template = "support.html"

    return render(request, "base.html", {"template": template})


def faq(request):
    """The frequently asked questions page view."""
    template = "faq.html"

    return render(request, "base.html", {"template": template})


def xls2xform(request):
    """The XLSForm to XForm page view."""
    template = "xls2xform.html"

    return render(request, "base.html", {"template": template})


def tutorial(request):
    """The tutorial page view."""
    template = "tutorial.html"
    username = request.user.username if request.user.username else "your-user-name"
    url = request.build_absolute_uri(f"/{username}")

    return render(request, "base.html", {"template": template, "url": url})


def resources(request):
    """The resources page view."""
    deck_id = "1a33a070416b01307b8022000a1de118"
    if "fr" in request.LANGUAGE_CODE.lower():
        deck_id = "a351f6b0a3730130c98b12e3c5740641"

    return render(request, "resources.html", {"deck_id": deck_id})


def about_us(request):
    """The about us page view"""
    a_flatpage = "/about-us/"
    username = request.user.username if request.user.username else "your-user-name"
    url = request.build_absolute_uri(f"/{username}")

    return render(request, "base.html", {"a_flatpage": a_flatpage, "url": url})


def privacy(request):
    """The privacy page view."""
    template = "privacy.html"

    return render(request, "base.html", {"template": template})


def tos(request):
    """The terms of service page view."""
    template = "tos.html"

    return render(request, "base.html", {"template": template})


def syntax(request):
    """The XLSForm Syntax page view."""
    template = "syntax.html"

    return render(request, "base.html", {"template": template})


def form_gallery(request):
    """
    Return a list of urls for all the shared xls files. This could be
    made a lot prettier.
    """
    data = {}
    if request.user.is_authenticated:
        data["loggedin_user"] = request.user
    data["shared_forms"] = XForm.objects.filter(
        shared=True, deleted_at__isnull=True, user__is_active=True
    )
    # build list of shared forms with cloned suffix
    id_strings_with_cloned_suffix = [
        x.id_string + XForm.CLONED_SUFFIX for x in data["shared_forms"]
    ]
    # build list of id_strings for forms this user has cloned
    data["cloned"] = [
        x.id_string.split(XForm.CLONED_SUFFIX)[0]
        for x in XForm.objects.filter(
            user__username__iexact=request.user.username,
            id_string__in=id_strings_with_cloned_suffix,
            deleted_at__isnull=True,
        )
    ]

    return render(request, "form_gallery.html", data)


def download_metadata(request, username, id_string, data_id):
    """Downloads metadata file contents."""
    xform = get_form(
        {"user__username__iexact": username, "id_string__iexact": id_string}
    )

    owner = xform.user
    if username == request.user.username or xform.shared:
        data = get_object_or_404(
            MetaData,
            pk=data_id,
            object_id=xform.id,
            content_type=ContentType.objects.get_for_model(xform),
        )
        file_path = data.data_file.name
        original_filename = sanitized_original_filename(data.data_value)
        filename, extension = os.path.splitext(original_filename)
        extension = extension.strip(".")
        dfs = storages["default"]
        if dfs.exists(file_path):
            audit = {"xform": xform.id_string}
            filename_w_extension = f"{filename}.{extension}"
            audit_log(
                Actions.FORM_UPDATED,
                request.user,
                owner,
                _(
                    f"Document '{filename_w_extension}' for "
                    f"'{xform.id_string}' downloaded."
                ),
                audit,
                request,
            )
            response = response_with_mimetype_and_name(
                data.data_file_type,
                filename,
                extension=extension,
                show_date=False,
                file_path=file_path,
            )
            return response
        return HttpResponseNotFound()

    return HttpResponseForbidden(_("Permission denied."))


#: The metadata type that each remove link of the form page deletes. A link
#: must not delete a row of another type, such as a public link or TextIt row,
#: because the API gates those deletes.
REMOVE_LINK_TYPES = {
    "del": "supporting_doc",
    "map_name_del": "mapbox_layer",
    "external_del": "external_export",
}


def _removes(request, param, data):
    """Whether ``request`` asks the ``param`` link to delete ``data``, and
    ``data`` is of the type that link deletes."""
    return bool(request.GET.get(param, False)) and (
        data.data_type == REMOVE_LINK_TYPES[param]
    )


@login_required()
def delete_metadata(request, username, id_string, data_id):
    """Deletes a metadata record."""
    xform = get_form(
        {"user__username__iexact": username, "id_string__iexact": id_string}
    )

    owner = xform.user
    data = get_object_or_404(
        MetaData,
        pk=data_id,
        object_id=xform.id,
        content_type=ContentType.objects.get_for_model(xform),
    )
    dfs = storages["default"]
    req_username = request.user.username
    if _removes(request, "del", data) and username == req_username:
        dfs.delete(data.data_file.name)
        data.delete()
        audit = {"xform": xform.id_string}
        filename = (os.path.basename(data.data_file.name),)
        audit_log(
            Actions.FORM_UPDATED,
            request.user,
            owner,
            _("Document '%(filename)s' deleted from '%(id_string)s'.")
            % {"filename": filename, "id_string": xform.id_string},
            audit,
            request,
        )
        return HttpResponseRedirect(
            reverse(show, kwargs={"username": username, "id_string": id_string})
        )
    if (
        _removes(request, "map_name_del", data)
        or _removes(request, "external_del", data)
    ) and username == req_username:
        data.delete()
        audit = {"xform": xform.id_string}
        audit_log(
            Actions.FORM_UPDATED,
            request.user,
            owner,
            _("Map layer deleted from '%(id_string)s'.")
            % {"id_string": xform.id_string},
            audit,
            request,
        )
        return HttpResponseRedirect(
            reverse(show, kwargs={"username": username, "id_string": id_string})
        )

    return HttpResponseForbidden(_("Permission denied."))


def download_media_data(request, username, id_string, data_id):
    """Redirects to a form metadata record for download."""
    xform = get_object_or_404(
        XForm,
        user__username__iexact=username,
        deleted_at__isnull=True,
        id_string__iexact=id_string,
    )
    owner = xform.user
    data = get_object_or_404(
        MetaData,
        id=data_id,
        object_id=xform.id,
        content_type=ContentType.objects.get_for_model(xform),
    )
    dfs = storages["default"]
    if request.GET.get("del", False):
        if username == request.user.username and data.data_type == "media":
            # ensure filename is not an empty string
            if data.data_file.name != "":
                dfs.delete(data.data_file.name)

            data.delete()
            audit = {"xform": xform.id_string}
            audit_log(
                Actions.FORM_UPDATED,
                request.user,
                owner,
                _(
                    f"Media download '{os.path.basename(data.data_file.name)}'"
                    f" deleted from '{xform.id_string}'."
                ),
                audit,
                request,
            )
            return HttpResponseRedirect(
                reverse(show, kwargs={"username": username, "id_string": id_string})
            )
    else:
        if has_permission(xform, owner, request, xform.shared):
            if data.data_file.name == "" and data.data_value is not None:
                return HttpResponseRedirect(data.data_value)

            file_path = data.data_file.name
            original_filename = sanitized_original_filename(data.data_value)
            filename, extension = os.path.splitext(original_filename)
            extension = extension.strip(".")
            if dfs.exists(file_path):
                audit = {"xform": xform.id_string}
                audit_log(
                    Actions.FORM_UPDATED,
                    request.user,
                    owner,
                    _(
                        f"Media '{os.path.basename(file_path)}' "
                        f"downloaded from '{xform.id_string}'."
                    ),
                    audit,
                    request,
                )
                response = response_with_mimetype_and_name(
                    data.data_file_type,
                    filename,
                    extension=extension,
                    show_date=False,
                    file_path=file_path,
                )
                return response
            return HttpResponseNotFound()

    return HttpResponseForbidden(_("Permission denied."))


def _resolve_media_attachment(path):
    """Returns the live attachment a media path belongs to, if any.

    Image thumbnails sit next to the original file with a size suffix before
    the extension, so a thumbnail path resolves to its parent attachment.
    """
    candidates = [path]
    stem, extension = os.path.splitext(path)
    for thumbnail in settings.THUMB_CONF.values():
        suffix = thumbnail["suffix"]
        if stem.endswith(suffix):
            candidates.append(stem[: -len(suffix)] + extension)

    live_attachments = Attachment.objects.filter(
        deleted_at__isnull=True,
        instance__deleted_at__isnull=True,
        instance__xform__deleted_at__isnull=True,
    )
    for candidate in candidates:
        attachment = live_attachments.filter(media_file=candidate).first()
        if attachment is not None:
            return attachment

    return None


def _metadata_media_authorized(metadata, request):
    """Checks if ``request.user`` may download ``metadata``'s file.

    The linked object decides: form and submission media follow the form's
    permissions, project media follow the project's. Returns None when the
    linked object is gone so the caller treats the path as not found.
    """
    linked = metadata.content_object
    if linked is None or getattr(linked, "deleted_at", None) is not None:
        return None

    if isinstance(linked, Instance):
        # Submission documents follow the form's data permissions — a
        # publicly listed form (``shared``) does not expose them.
        if linked.xform.deleted_at is not None:
            return None
        return has_permission(linked.xform, linked.xform.user, request)
    if isinstance(linked, XForm):
        return has_permission(linked, linked.user, request, linked.shared)
    if isinstance(linked, Project):
        return linked.shared or request.user.has_perm(CAN_VIEW_PROJECT, linked)

    return None


def _export_media_authorized(export, request):
    """Checks if ``request.user`` may download ``export``'s file.

    Mirrors what ``ExportFilter`` enforces on the DRF routes: an export
    scoped to a submitter with ``_submitted_by`` is only served to that
    submitter, and a whole-form export needs access to all of the form's
    data — not just the form — so meta-permission-restricted collaborators
    are excluded. Public-data forms stay reachable like they are on the API.
    """
    xform = export.xform
    user = request.user
    query = (export.options or {}).get("query") or {}
    scoped_to = query.get("_submitted_by") if isinstance(query, dict) else None

    if scoped_to is not None:
        return (
            user.is_authenticated
            and user.username == scoped_to
            and user.has_perm("logger.view_xform_data", xform)
        )

    if user.is_authenticated and user.has_perm("logger.view_xform_all", xform):
        return True

    return xform.shared_data or (
        hasattr(request, "session") and request.session.get("public_link") == xform.uuid
    )


def _media_path_authorized(request, path):
    """Maps a MEDIA_ROOT path to its owner object and checks permissions.

    Returns True/False once a live owner object claims the path, or None when
    no object does — unclaimed files are never served.
    """
    attachment = _resolve_media_attachment(path)
    if attachment is not None:
        return has_attachment_permission(attachment, request)

    metadata = MetaData.objects.filter(data_file=path, deleted_at__isnull=True).first()
    if metadata is not None:
        return _metadata_media_authorized(metadata, request)

    xform = XForm.objects.filter(xls=path, deleted_at__isnull=True).first()
    if xform is not None:
        return has_permission(xform, xform.user, request, xform.shared)

    filedir, filename = os.path.split(path)
    export = Export.objects.filter(
        filedir=filedir, filename=filename, xform__deleted_at__isnull=True
    ).first()
    if export is not None:
        return _export_media_authorized(export, request)

    return None


@require_http_methods(["GET", "HEAD"])
def serve_media(request, path):
    """Serves a MEDIA_ROOT file only after object-level permission checks.

    Every file under MEDIA_ROOT belongs to a known owner object — a
    submission attachment (or one of its thumbnails), an uploaded XLSForm, a
    form/project media document or an export — and a request must pass that
    object's permission checks before the file is served.
    """
    helper_auth_helper(request)
    challenge = authenticate_media_request(request)
    if challenge is not None:
        return challenge

    authorized = _media_path_authorized(request, path)

    if authorized is None:
        return HttpResponseNotFound(_("Media file not found."))

    if not authorized:
        if not request.user.is_authenticated:
            return media_auth_challenge()
        return HttpResponseForbidden(_("Not shared."))

    response = static.serve(request, path, document_root=settings.MEDIA_ROOT)
    metadata = MetaData.objects.filter(data_file=path, deleted_at__isnull=True).first()

    if metadata is not None:
        filename = sanitized_original_filename(metadata.data_value)
        content_disposition = content_disposition_header(
            as_attachment=False, filename=filename
        )
        if content_disposition:
            response["Content-Disposition"] = content_disposition

    return response


def form_photos(request, username, id_string):
    """View form image attachments."""
    xform, owner = check_and_set_user_and_form(username, id_string, request)

    if not xform:
        return HttpResponseForbidden(_("Not shared."))

    data = {}
    data["form_view"] = True
    data["content_user"] = owner
    data["xform"] = xform
    image_urls = []

    for instance in xform.instances.filter(deleted_at__isnull=True):
        for attachment in instance.attachments.all():
            # skip if not image e.g video or file
            if not attachment.mimetype.startswith("image"):
                continue

            data = {}

            for i in ["small", "medium", "large", "original"]:
                url = reverse(attachment_url, kwargs={"size": i})
                url = f"{url}?media_file={attachment.media_file.name}"
                data[i] = url

            image_urls.append(data)

    image_urls = json.dumps(image_urls)

    data["images"] = image_urls
    data["profile"], _created = UserProfile.objects.get_or_create(user=owner)

    return render(request, "form_photos.html", data)


# pylint: disable=too-many-branches
@require_POST
def set_perm(request, username, id_string):  # noqa C901
    """Assign form permissions to a user."""
    xform = get_form(
        {"user__username__iexact": username, "id_string__iexact": id_string}
    )

    owner = xform.user
    if request.user != owner and not request.user.has_perm("logger.add_xform", xform):
        return HttpResponseForbidden(_("Permission denied."))

    try:
        perm_type = request.POST["perm_type"]
        for_user = request.POST["for_user"]
    except KeyError:
        return HttpResponseBadRequest()

    if perm_type in ["edit", "view", "report", "remove"]:
        targets = User.objects.all()
        if perm_type != "remove":
            # A role given to this user is given to everyone signed out.
            targets = targets.exclude(
                username__iexact=settings.ANONYMOUS_DEFAULT_USERNAME
            )
        try:
            user = targets.get(username=for_user)
        except User.DoesNotExist:
            messages.add_message(
                request,
                messages.INFO,
                _("Wrong username <b>%(for_user)s</b>.") % {"for_user": for_user},
                extra_tags="alert-error",
            )
        else:
            if perm_type == "edit" and not user.has_perm("change_xform", xform):
                audit = {"xform": xform.id_string}
                audit_log(
                    Actions.FORM_PERMISSIONS_UPDATED,
                    request.user,
                    owner,
                    _(
                        f"Edit permissions on '{xform.id_string}' assigned to "
                        f"'{for_user}'."
                    ),
                    audit,
                    request,
                )
                assign_perm("change_xform", user, xform)
            elif perm_type == "view" and not user.has_perm("view_xform", xform):
                audit = {"xform": xform.id_string}
                audit_log(
                    Actions.FORM_PERMISSIONS_UPDATED,
                    request.user,
                    owner,
                    _(
                        f"View permissions on '{xform.id_string}' "
                        f"assigned to '{for_user}'."
                    )
                    % {"id_string": xform.id_string, "for_user": for_user},
                    audit,
                    request,
                )
                assign_perm("view_xform", user, xform)
            elif perm_type == "report" and not user.has_perm("report_xform", xform):
                audit = {"xform": xform.id_string}
                audit_log(
                    Actions.FORM_PERMISSIONS_UPDATED,
                    request.user,
                    owner,
                    _(
                        f"Report permissions on '{xform.id_string}' "
                        f"assigned to '{for_user}'."
                    ),
                    audit,
                    request,
                )
                assign_perm("report_xform", user, xform)
            elif perm_type == "remove":
                audit = {"xform": xform.id_string}
                audit_log(
                    Actions.FORM_PERMISSIONS_UPDATED,
                    request.user,
                    owner,
                    _(
                        f"All permissions on '{xform.id_string}' "
                        f"removed from '{for_user}'."
                    ),
                    audit,
                    request,
                )
                remove_perm("change_xform", user, xform)
                remove_perm("view_xform", user, xform)
                remove_perm("report_xform", user, xform)
    elif perm_type == "link":
        current = MetaData.public_link(xform)
        if not current and for_user in ("all", "toggle"):
            refusal = refuse_page_action(
                request, GATE_PUBLISH_DATA, owners=primary_form_owners(xform)
            )
            if refusal is not None:
                return refusal
        if for_user == "all":
            # An on link is left alone. Writing it again could undo a
            # concurrent disable without the grant.
            if not current:
                MetaData.public_link(xform, True)
        elif for_user == "none":
            MetaData.public_link(xform, False)
        elif for_user == "toggle":
            MetaData.public_link(xform, not current)
        audit = {"xform": xform.id_string}
        action = "removed"
        if for_user == "all" or (for_user == "toggle" and not current):
            action = "created"
        audit_log(
            Actions.FORM_PERMISSIONS_UPDATED,
            request.user,
            owner,
            _("Public link on '%(id_string)s' %(action)s.")
            % {"id_string": xform.id_string, "action": action},
            audit,
            request,
        )

    if request.headers.get("x-requested-with") == "XMLHttpRequest":
        return JsonResponse({"status": "success"})

    return HttpResponseRedirect(
        reverse(show, kwargs={"username": username, "id_string": id_string})
    )


@require_POST
@login_required
def delete_data(request, username=None, id_string=None):
    """Delete submission record."""
    xform, owner = check_and_set_user_and_form(username, id_string, request)
    response_text = ""
    if not xform:
        return HttpResponseForbidden(_("Not shared."))

    if request.user != xform.user and not request.user.has_perm(
        "logger.delete_submission", xform
    ):
        return HttpResponseForbidden(_("Permission denied."))

    data_id = request.POST.get("id")
    if not data_id:
        return HttpResponseBadRequest(_("id must be specified"))

    instance = get_object_or_404(Instance, pk=data_id, xform=xform)
    Instance.set_deleted_at(instance.id, user=request.user)
    audit = {"xform": xform.id_string}
    audit_log(
        Actions.SUBMISSION_DELETED,
        request.user,
        owner,
        _("Deleted submission with id '%(data_id)s' on '%(id_string)s'.")
        % {"data_id": data_id, "id_string": xform.id_string},
        audit,
        request,
    )
    response_data = {"success": f"Deleted data {data_id}"}
    if "callback" in request.GET and request.GET.get("callback") != "":
        response_text = json.dumps(response_data)
        callback = request.GET.get("callback")
        response_text = f"{callback}({response_text})"
        return HttpResponse(response_text)

    return JsonResponse(response_data)


@require_POST
@is_owner
def update_xform(request, username, id_string):
    """Update a form page view."""
    xform_kwargs = {"id_string__iexact": id_string, "user__username__iexact": username}

    xform = get_form(xform_kwargs)
    owner = xform.user
    show_url = reverse(show, kwargs={"username": username, "id_string": id_string})

    # Forms encrypted with a custom key lose the key when the XLSForm is
    # re-read, since the key is not part of the XLSForm
    if xform.encrypted and not xform.is_managed:
        messages.add_message(
            request,
            messages.INFO,
            _("This form is encrypted and cannot be replaced."),
            extra_tags="alert-error",
        )

        return HttpResponseRedirect(show_url)

    def set_form():
        """Publishes the XLSForm"""
        form = QuickConverter(request.POST, request.FILES)
        survey = form.publish(request.user, id_string).survey
        enketo_webform_url = reverse(
            enter_data, kwargs={"username": username, "id_string": survey.id_string}
        )
        audit = {"xform": xform.id_string}
        audit_log(
            Actions.FORM_XLS_UPDATED,
            request.user,
            owner,
            _("XLS for '%(id_string)s' updated.") % {"id_string": xform.id_string},
            audit,
            request,
        )
        return {
            "type": "alert-success",
            "text": _(
                f"Successfully published {survey.id_string}."
                f' <a href="{enketo_webform_url}">Enter Web Form</a>'
                ' or <a href="#preview-modal" data-toggle="modal">'
                "Preview Web Form</a>"
            ),
        }

    message = publish_form(set_form)
    messages.add_message(
        request, messages.INFO, message["text"], extra_tags=message["type"]
    )

    return HttpResponseRedirect(show_url)


@is_owner
def activity(request, username):
    """The activity/audit view for the given ``username``."""
    owner = get_object_or_404(User, username=username)

    return render(request, "activity.html", {"user": owner})


def activity_fields(request):
    """Returns Activity/Audit fields in JSON format."""
    fields = [
        {
            "id": "created_on",
            "label": _("Performed On"),
            "type": "datetime",
            "searchable": False,
        },
        {
            "id": "action",
            "label": _("Action"),
            "type": "string",
            "searchable": True,
            "options": sorted([Actions[e] for e in Actions.enums]),
        },
        {"id": "user", "label": "Performed By", "type": "string", "searchable": True},
        {"id": "msg", "label": "Description", "type": "string", "searchable": True},
    ]

    return JsonResponse(fields, safe=False)


@is_owner
def activity_api(request, username):
    """Returns Audit activity data in JSON format"""

    def stringify_unknowns(obj):
        """Stringify some objects - for use with json.dumps."""
        if isinstance(obj, ObjectId):
            return str(obj)
        if isinstance(obj, datetime):
            return obj.strftime(DATETIME_FORMAT)
        return None

    try:
        fields = request.GET.get("fields")
        query = request.GET.get("query")
        sort = request.GET.get("sort")
        query_args = {
            "username": username,
            "query": json.loads(query) if query else {},
            "fields": json.loads(fields) if fields else [],
            "sort": json.loads(sort) if sort else [],
        }
        if "start" in request.GET:
            query_args["start"] = int(request.GET.get("start"))
        if "limit" in request.GET:
            query_args["limit"] = int(request.GET.get("limit"))
        cursor = AuditLog.query_data(**query_args)
    except ValueError as e:
        return HttpResponseBadRequest(str(e))

    records = list(record for record in cursor)
    if "callback" in request.GET and request.GET.get("callback") != "":
        callback = request.GET.get("callback")
        response_text = json.dumps(records, default=stringify_unknowns)
        response_text = f"{callback}({response_text})"
        return HttpResponse(response_text)

    return JsonResponse(
        records, json_dumps_params={"default": stringify_unknowns}, safe=False
    )


def qrcode(request, username, id_string):
    """Returns the Enketo URL in QR code image format."""
    xform_kwargs = {"id_string__iexact": id_string, "user__username__iexact": username}

    xform = get_form(xform_kwargs)
    try:
        formhub_url = f"http://{request.META['HTTP_HOST']}/"
    except KeyError:
        formhub_url = "http://formhub.org/"
    formhub_url = formhub_url + username + f"/{xform.pk}"

    if settings.TESTING_MODE:
        formhub_url = f"https://{settings.TEST_HTTP_HOST}/{settings.TEST_USERNAME}"

    results = _("Unexpected Error occured: No QRCODE generated")
    status = HTTPStatus.OK
    try:
        enketo_urls = get_enketo_urls(formhub_url, id_string)
    except EnketoError as e:
        error_msg = _("Error Generating QRCODE: %(error)s") % {"error": e}
        results = f"""<div class="alert alert-error">{error_msg}</div>"""
        status = HTTPStatus.BAD_REQUEST
    else:
        if enketo_urls:
            url = enketo_urls.get("url")
            image = generate_qrcode(url)
            results = f"""<img class="qrcode" src="{image}" alt="{url}" />
                    </br><a href="{url}" target="_blank">{url}</a>"""

        else:
            status = HTTPStatus.BAD_REQUEST

    return HttpResponse(results, content_type="text/html", status=status)


def enketo_preview(request, username, id_string):
    """Redirects a user to the Enketo preview URL for the given form ``id_string``."""
    xform = get_form(
        {"user__username__iexact": username, "id_string__iexact": id_string}
    )

    owner = xform.user
    if not has_permission(xform, owner, request, xform.shared):
        return HttpResponseForbidden(_("Not shared."))

    try:
        enketo_urls = get_enketo_urls(xform.url, xform.id_string)

        enketo_preview_url = enketo_urls.get("preview_url")
    except (AttributeError, EnketoError) as e:
        return HttpResponse(e)

    return HttpResponseRedirect(enketo_preview_url)


def service_health(request):
    """
    This endpoint checks whether the various services(Database, Cache, e.t.c )
    of the application are running as expected. Returns a 200 Status code if
    all is well and a 500 if a service is down
    """
    service_degraded = False
    service_statuses = {}

    # Check if Database connections are present & data is retrievable
    for database in getattr(settings, "DATABASES").keys():
        # pylint: disable=broad-except
        try:
            with connections[database].cursor() as cursor:
                fetch_first_xform_sql = (
                    getattr(settings, "CHECK_DB_SQL_STATEMENT", None)
                    or "SELECT id FROM logger_xform limit 1;"
                )
                cursor.execute(fetch_first_xform_sql)
                cursor.fetchall()
        except Exception as e:
            service_statuses[f"{database}-Database"] = f"Degraded state; {e}"
            service_degraded = True
        else:
            service_statuses[f"{database}-Database"] = "OK"

    # Check if cache is accessible
    # pylint: disable=broad-except
    try:
        cache.set("ping", "pong")
        cache.delete("ping")
    except Exception as e:
        service_statuses["Cache-Service"] = f"Degraded state; {e}"
    else:
        service_statuses["Cache-Service"] = "OK"

    if onadata.__version__:
        service_statuses["onadata-version"] = onadata.__version__
    else:
        service_statuses["onadata-version"] = "Unable to find onadata version"

    return JsonResponse(
        service_statuses,
        status=HTTPStatus.INTERNAL_SERVER_ERROR if service_degraded else HTTPStatus.OK,
    )


@require_GET
@login_required
def username_list(request):
    """Show's the list of usernames."""
    data = []
    query = request.GET.get("query", None)
    if query:
        users = User.objects.values("username").filter(
            username__startswith=query, is_active=True, pk__gte=0
        )
        data = [user["username"] for user in users]

    return JsonResponse(data, safe=False)


def _with_grant_field(form_class):
    """``form_class`` with a hidden ``grant`` field, so a re-rendered page
    keeps the grant that was posted with it."""

    class StepUpForm(form_class):  # pylint: disable=too-few-public-methods
        grant = forms.CharField(required=False, label="", widget=forms.HiddenInput())

    return StepUpForm


class _AutoApprovalNeedsStepUp(Exception):
    """The toolkit tried to approve on GET for a request the gate refuses."""


# pylint: disable=too-few-public-methods
class OnaAuthorizationView(AuthorizationView):
    """
    Overrides the AuthorizationView provided by oauth2_provider
    and adds the user to the context
    """

    form_class = _with_grant_field(AllowForm)

    def get_context_data(self, **kwargs):
        """Adds `user` and `request_path` to context and returns the context."""
        context = super().get_context_data(**kwargs)
        context["user"] = self.request.user
        context["request_path"] = self.request.get_full_path()
        return context

    def get(self, request, *args, **kwargs):
        """Show the consent form where the toolkit would approve on GET or
        HEAD without a grant, through ``skip_authorization`` or
        ``approval_prompt=auto``."""
        try:
            return super().get(request, *args, **kwargs)
        except _AutoApprovalNeedsStepUp:
            return self.render_to_response(self.get_context_data(**self.oauth2_data))

    def form_valid(self, form):
        if form.cleaned_data.get("allow"):
            refusal = refuse_page_action(self.request, GATE_AUTHORIZE_OAUTH_APP)
            if refusal is not None:
                return refusal
        return super().form_valid(form)

    def create_authorization_response(self, request, scopes, credentials, allow):
        if (
            allow
            and request.method in ("GET", "HEAD")
            and refusal_reason(request, GATE_AUTHORIZE_OAUTH_APP) is not None
        ):
            raise _AutoApprovalNeedsStepUp
        return super().create_authorization_response(
            request, scopes, credentials, allow
        )


class StepUpApplicationRegistration(ApplicationRegistration):
    """Registers an OAuth application only with a grant, since its redirect
    URIs decide who receives the codes it is issued."""

    def get_form_class(self):
        return _with_grant_field(super().get_form_class())

    def form_valid(self, form):
        refusal = refuse_page_action(self.request, GATE_AUTHORIZE_OAUTH_APP)
        if refusal is not None:
            return refusal
        return super().form_valid(form)


#: The application fields an update may change without a grant. Every other
#: field decides who receives its codes or tokens, or how it proves itself.
_UNGATED_APPLICATION_FIELDS = frozenset({"name", "grant"})

#: The application fields that hold a list separated by whitespace. A browser
#: posts the line breaks of a text area as CRLF and a stored list can have
#: surrounding spaces, so these compare by their items.
_APPLICATION_LIST_FIELDS = frozenset(
    {"redirect_uris", "post_logout_redirect_uris", "allowed_origins"}
)


def _application_field_changed(form, field):
    """Whether ``field`` holds a value other than the stored one.

    Not ``form.changed_data``: for a field with a callable default, such as
    ``client_secret``, that reads the old value from the POST.
    """
    stored = form.initial.get(field)
    posted = form.cleaned_data.get(field)
    if field in _APPLICATION_LIST_FIELDS:
        return (stored or "").split() != (posted or "").split()
    return stored != posted


class StepUpApplicationUpdate(ApplicationUpdate):
    """Changes an OAuth application only with a grant, unless the change is
    to its name alone.

    The application row is locked before the form is bound, and the lock
    holds through the comparison and the save. A concurrent change cannot be
    written back by an edit that echoes the values it read."""

    def get_form_class(self):
        return _with_grant_field(super().get_form_class())

    def get_object(self, queryset=None):
        application = super().get_object(queryset)
        if self.request.method == "POST":
            return locked_for_gates(application)
        return application

    def post(self, request, *args, **kwargs):
        with transaction.atomic():
            return super().post(request, *args, **kwargs)

    def form_valid(self, form):
        if any(
            _application_field_changed(form, field)
            for field in set(form.fields) - _UNGATED_APPLICATION_FIELDS
        ):
            refusal = refuse_page_action(self.request, GATE_AUTHORIZE_OAUTH_APP)
            if refusal is not None:
                return refusal
        return super().form_valid(form)


class StepUpDeviceConfirm(DeviceConfirmView):
    """Approves a device only with a grant. Approving issues the device an
    access token and a refresh token for the user."""

    form_class = _with_grant_field(DeviceConfirmForm)

    def form_valid(self, form):
        if form.cleaned_data.get("action") == "accept":
            # An accept that cannot succeed answers before the gate and keeps
            # its grant. get_object() is 404 for a missing or used device.
            if self.get_object().is_expired():
                raise Http404
            refusal = refuse_page_action(self.request, GATE_AUTHORIZE_OAUTH_APP)
            if refusal is not None:
                return refusal
        return super().form_valid(form)


class LockoutTokenView(TokenView):
    """OAuth2 token endpoint with failed-login lockout on the password grant.

    The Resource Owner Password Credentials grant accepts a username +
    password and is otherwise brute-forceable with no lockout. The lockout
    reuses the same IP + username machinery as the other password flows
    (digest, basic, the web login form), so attempts accumulate against a
    single counter. Other grants (authorization_code, client_credentials,
    refresh_token, device_code) do not submit a user password and pass
    straight through.
    """

    @staticmethod
    def _password_grant_identity(request):
        """Return the (ip_address, username) for a password-grant request.

        ``username`` is ``None`` for any other grant or when no username is
        supplied, in which case no lockout is tracked.
        """
        if request.POST.get("grant_type") != "password":
            return None, None
        username = request.POST.get("username")
        if not username:
            return None, None
        return get_client_ip(request), get_lockout_username(username)

    @staticmethod
    def _lockout_response(exc):
        detail = exc.detail if isinstance(exc.detail, str) else str(exc.detail)
        return JsonResponse(
            {"error": "locked_out", "error_description": detail},
            status=429,
        )

    def post(self, request, *args, **kwargs):
        ip_address, username = self._password_grant_identity(request)

        if username:
            try:
                assert_not_locked_out(ip_address, username)
            except AuthenticationFailed as exc:
                return self._lockout_response(exc)

        response = super().post(request, *args, **kwargs)

        # add_login_attempt raises AuthenticationFailed on the attempt that
        # trips the lockout, so convert that to the lockout response too.
        if username and response.status_code != 200:
            try:
                add_login_attempt(ip_address, username)
            except AuthenticationFailed as exc:
                return self._lockout_response(exc)

        return response

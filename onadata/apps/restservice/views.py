# -*- coding: utf-8 -*-
"""
restservice views.
"""

from django.contrib.auth.decorators import login_required
from django.db import DEFAULT_DB_ALIAS
from django.db.utils import IntegrityError
from django.http import HttpResponse, JsonResponse
from django.shortcuts import render
from django.template.base import Template
from django.template.context import Context
from django.template.loader import render_to_string
from django.utils.translation import gettext as _

from onadata.apps.logger.models import XForm
from onadata.apps.restservice.forms import RestServiceForm
from onadata.apps.restservice.models import RestService
from onadata.libs.stepup.owners import form_owners
from onadata.libs.stepup.pages import refuse_page_action
from onadata.libs.stepup.policy import GATE_CHANGE_WEBHOOK
from onadata.libs.utils.viewer_tools import get_form


def _primary_form_owners(xform):
    """:func:`form_owners` of ``xform`` as the primary shows it. A move can
    have changed its project just now."""
    yield from form_owners(
        XForm.objects.using(DEFAULT_DB_ALIAS).select_related("project").get(pk=xform.pk)
    )


def _save_service(service):
    """``(status, message, rendered service)`` for saving ``service``."""
    try:
        service.save()
    except IntegrityError:
        return "fail", _("Service already defined."), None
    message = _("Successfully added service %(name)s.") % {"name": service.name}
    rendered = render_to_string(
        "service.html",
        {
            "sv": service,
            "username": service.xform.user.username,
            "id_string": service.xform.id_string,
        },
    )
    return "success", message, rendered


# pylint: disable=too-many-locals
@login_required
def add_service(request, username, id_string):
    """Add a service."""
    data = {}
    form = RestServiceForm()

    xform = get_form(
        {"id_string__iexact": id_string, "user__username__iexact": username}
    )
    if request.method == "POST":
        form = RestServiceForm(request.POST)
        restservice = None
        if form.is_valid():
            service = RestService(
                service_url=form.cleaned_data["service_url"],
                name=form.cleaned_data["service_name"],
                xform=xform,
            )
            # A duplicate cannot be saved, so refuse it before the gate spends
            # the grant.
            if RestService.objects.filter(
                service_url=service.service_url, name=service.name, xform=xform
            ).exists():
                status, message = "fail", _("Service already defined.")
            else:
                refusal = refuse_page_action(
                    request, GATE_CHANGE_WEBHOOK, owners=_primary_form_owners(xform)
                )
                if refusal is not None:
                    return refusal
                status, message, restservice = _save_service(service)
        else:
            status = "fail"
            message = _("Please fill in all required fields")

            if form.errors:
                for field in form:
                    message += Template("{{ field.errors }}").render(
                        Context({"field": field})
                    )
        if request.headers.get("x-requested-with") == "XMLHttpRequest":
            response = {"status": status, "message": message}
            if restservice:
                response["restservice"] = f"{restservice}"

            return JsonResponse(response)

        data["status"] = status
        data["message"] = message

    data["list_services"] = RestService.objects.filter(xform=xform)
    data["form"] = form
    data["username"] = username
    data["id_string"] = id_string

    return render(request, "add-service.html", data)


@login_required
def delete_service(request, username, id_string):
    """Delete a service view."""
    success = "FAILED"
    xform = get_form(
        {"id_string__iexact": id_string, "user__username__iexact": username}
    )
    if request.method == "POST":
        service_id = request.POST.get("service-id")
        if service_id:
            try:
                service = RestService.objects.get(pk=int(service_id), xform=xform)
            except RestService.DoesNotExist:
                pass
            else:
                service.delete()
                success = "OK"

    return HttpResponse(success)

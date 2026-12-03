# -*- coding: utf-8 -*-
"""
Celery api.tasks module.
"""

import logging
import os
import sys
from datetime import timedelta

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.storage import default_storage
from django.core.files.uploadedfile import TemporaryUploadedFile
from django.db import DatabaseError, OperationalError, transaction
from django.utils import timezone
from django.utils.datastructures import MultiValueDict

from celery.result import AsyncResult
from multidb.pinning import use_master

from onadata.apps.api import tools
from onadata.apps.logger.models import Instance, Project, ProjectInvitation, XForm
from onadata.celeryapp import app
from onadata.libs.models.share_project import ShareProject, lock_project_shares
from onadata.libs.stepup.sharing import holds_roles, project_admin_roles_granted
from onadata.libs.utils.cache_tools import (
    XFORM_REGENERATE_INSTANCE_JSON_TASK,
    safe_cache_delete,
)
from onadata.libs.utils.email import ProjectInvitationEmail, send_generic_email
from onadata.libs.utils.logger_tools import delete_xform_submissions
from onadata.libs.utils.model_tools import queryset_iterator

logger = logging.getLogger(__name__)


User = get_user_model()


# pylint: disable=too-few-public-methods
class AutoRetryTask(app.Task):
    """Base task class for retrying exceptions"""

    retry_backoff = 3
    autoretry_for = (DatabaseError, ConnectionError, OperationalError)
    max_retries = 5


def recreate_tmp_file(name, path, mime_type):
    """Creates a TemporaryUploadedFile from a file path with given name"""
    tmp_file = TemporaryUploadedFile(name, mime_type, 0, None)
    # pylint: disable=consider-using-with,unspecified-encoding
    tmp_file.file = open(path)
    tmp_file.size = os.fstat(tmp_file.fileno()).st_size
    return tmp_file


@app.task(bind=True, base=AutoRetryTask)
def publish_xlsform_async(self, user_id, post_data, owner_id, file_data):
    """Publishes an XLSForm"""
    try:
        files = MultiValueDict()
        xls_file = default_storage.open(file_data.get("path"))
        xls_file.name = file_data.get("name")
        xls_file.content_type = file_data.get("content_type")
        files["xls_file"] = xls_file

        owner = User.objects.get(id=owner_id)
        if owner_id == user_id:
            user = owner
        else:
            user = User.objects.get(id=user_id)
        survey = tools.do_publish_xlsform(user, post_data, files, owner)
        default_storage.delete(file_data.get("path"))

        if isinstance(survey, XForm):
            return {"pk": survey.pk}

        return survey
    except Exception as exc:  # pylint: disable=broad-except
        if isinstance(exc, MemoryError):
            if self.request.retries < 3:
                self.retry(exc=exc, countdown=1)
            else:
                error_message = (
                    "Service temporarily unavailable, please try to "
                    "publish the form again"
                )
        else:
            error_message = str(sys.exc_info()[1])

        return {"error": error_message}


@app.task(base=AutoRetryTask)
def delete_xform_async(xform_id, user_id):
    """Soft delete an XForm asynchrounous task"""
    xform = XForm.objects.get(pk=xform_id)
    user = User.objects.get(pk=user_id)
    xform.soft_delete(user)


@app.task(base=AutoRetryTask)
def delete_user_async():
    """Delete inactive user accounts"""
    users = User.objects.filter(
        is_active=False, username__contains="deleted-at", email__contains="deleted-at"
    )
    for user in users:
        user.delete()


def get_async_status(job_uuid):
    """Gets progress status or result"""

    if not job_uuid:
        return {"error": "Empty job uuid"}

    job = AsyncResult(job_uuid)
    result = job.result or job.state
    if isinstance(result, str):
        return {"JOB_STATUS": result}

    return result


@app.task(base=AutoRetryTask)
def send_verification_email(email, message_txt, subject):
    """
    Sends a verification email
    """
    send_generic_email(email, message_txt, subject)


@app.task(base=AutoRetryTask)
def send_account_lockout_email(email, message_txt, subject):
    """Sends account locked email."""
    send_generic_email(email, message_txt, subject)


@app.task(base=AutoRetryTask)
def send_two_factor_changed_email_async(
    email, message_txt, subject, message_html=None
):
    """Sends second-factor change notification email."""
    send_generic_email(email, message_txt, subject, message_html)


@app.task(base=AutoRetryTask)
def send_account_deactivation_email(email, message_txt, subject):
    """Sends inactive-account deactivation warning email."""
    send_generic_email(email, message_txt, subject)


@app.task(base=AutoRetryTask)
def delete_inactive_submissions():
    """
    Task to periodically delete soft deleted submissions from db
    """
    submissions_lifespan = getattr(settings, "INACTIVE_SUBMISSIONS_LIFESPAN", None)
    if submissions_lifespan:
        time_threshold = timezone.now() - timedelta(days=submissions_lifespan)
        # delete instance attachments
        instances = Instance.objects.filter(
            deleted_at__isnull=False, deleted_at__lte=time_threshold
        )
        for instance in queryset_iterator(instances):
            # delete submission
            instance.delete()


# pylint: disable=invalid-name
@app.task(base=AutoRetryTask)
def send_project_invitation_email_async(invitation_id: str, url: str):
    """Sends project invitation email asynchronously"""
    try:
        invitation = ProjectInvitation.objects.get(id=invitation_id)

    except ProjectInvitation.DoesNotExist as err:
        logger.exception(err)

    else:
        email = ProjectInvitationEmail(invitation, url)
        email.send()


@app.task(track_started=True, base=AutoRetryTask)
def regenerate_form_instance_json(xform_id: int):
    """Regenerate a form's instances json

    Json data recreated afresh and any existing json data is overriden
    """
    try:
        xform: XForm = XForm.objects.get(pk=xform_id)
    except XForm.DoesNotExist as err:
        logger.exception(err)

    else:
        if not xform.is_instance_json_regenerated:
            instances = xform.instances.filter(deleted_at__isnull=True)

            for instance in queryset_iterator(instances):
                # We do not want to trigger Model.save or any signal
                # Queryset.update is a workaround to achieve this.
                # Instance.save and the post/pre signals may contain
                # some side-effects which we are not interested in e.g
                # updating date_modified which we do not want
                Instance.objects.filter(pk=instance.pk).update(
                    json=instance.get_full_dict()
                )

            xform.is_instance_json_regenerated = True
            xform.save()
            # Clear cache used to store the task id from the AsyncResult
            cache_key = f"{XFORM_REGENERATE_INSTANCE_JSON_TASK}{xform_id}"
            safe_cache_delete(cache_key)


@app.task(base=AutoRetryTask)
def share_project_async(project_id, username, role, remove=False, repeat_only=False):
    """Share project asynchronously.

    ``repeat_only`` marks a share that the gate let through without a
    step-up grant, because it gave the user no owner or manager role that
    they lacked. The task skips it if it would now give one: a role was
    revoked since, or a form's meta permissions now raise the role."""
    try:
        project = Project.objects.get(pk=project_id)

    except Project.DoesNotExist as err:
        logger.exception(err)

    else:
        if repeat_only:
            _repeat_project_share(project, username, role)
        else:
            share = ShareProject(project, username, role, remove)
            share.save()


# A replica can lag behind a role change that the lock has already ordered
# before this check, so the check reads the primary.
@use_master
@transaction.atomic
def _repeat_project_share(project, username, role):
    lock_project_shares(project.pk)
    user = User.objects.filter(username=username).first()
    if user is None:
        logger.warning(
            "Skipped a repeat share of project %s: the user does not exist.",
            project.pk,
        )
        return
    if not holds_roles(user, project_admin_roles_granted(project, role)):
        logger.warning(
            "Skipped a repeat share of project %s: the %s role would give the "
            "user an owner or manager role that they lack.",
            project.pk,
            role,
        )
        return
    ShareProject(project, username, role).save()


@app.task(base=AutoRetryTask)
def delete_xform_submissions_async(
    xform_id: int,
    deleted_by_id: int,
    instance_ids: list[int] | None = None,
    soft_delete: bool = True,
):
    """Delete xform submissions asynchronously

    :param xform_id: XForm id
    :param deleted_by_id: User id who deleted the instances
    :param instance_ids: List of instance ids to delete, None to delete all
    :param soft_delete: Soft delete instances if True, otherwise hard delete
    """
    try:
        # The recount compares against the loaded form's count, so a stale
        # replica copy can hide a change.
        with use_master:
            xform = XForm.objects.get(pk=xform_id)
            deleted_by = User.objects.get(pk=deleted_by_id)

    except (XForm.DoesNotExist, User.DoesNotExist) as err:
        logger.exception(err)

    else:
        delete_xform_submissions(xform, deleted_by, instance_ids, soft_delete)

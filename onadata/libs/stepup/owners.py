# -*- coding: utf-8 -*-
"""The accounts that own what a gated action touches.

Each helper is a generator, so the related rows it reads are fetched only
when a gate needs the owners.
"""

from django.db import DEFAULT_DB_ALIAS

from onadata.apps.logger.models import (
    DataView,
    Instance,
    MergedXForm,
    Project,
    XForm,
)
from onadata.libs.stepup.sharing import roles_not_held, team_admin_objects


def project_owners(project):
    """The account owning ``project``."""
    yield project.organization_id


def form_owners(xform):
    """The accounts owning ``xform``: its own and its project's.

    A merged dataset serves the submissions of its source forms, and a
    webhook on it is copied to each of them, so the owners of each source
    form, and of its project, count too."""
    yield xform.user_id
    yield xform.project.organization_id
    if xform.is_merged_dataset:
        yield from _merged_source_owners(xform.pk)


def _merged_source_owners(merged_pk):
    """The accounts owning each source form, and its project, of the merged
    dataset ``merged_pk``, deleted ones too. Reads the primary, as
    :func:`private_dataview_owners` does."""
    for user_id, organization_id in (
        MergedXForm.objects.using(DEFAULT_DB_ALIAS)
        .filter(pk=merged_pk)
        .order_by()
        .values_list("xforms__user_id", "xforms__project__organization_id")
        .distinct()
    ):
        yield user_id
        yield organization_id


def form_user_ids(xforms):
    """The accounts owning ``xforms``, a queryset of forms."""
    return xforms.order_by().values_list("user_id", flat=True).distinct()


def linked_dataset_owners(pk, dataview=False):
    """The accounts owning the form, or the data view, with primary key
    ``pk`` whose data a linked-dataset media row serves.

    Reads the primary, as the requirement lookup does."""
    if not str(pk).isdigit():
        return
    if dataview:
        found = (
            DataView.objects.using(DEFAULT_DB_ALIAS)
            .select_related("project", "xform__project")
            .filter(pk=pk)
            .first()
        )
        if found is not None:
            yield found.project.organization_id
            yield from form_owners(found.xform)
        return
    found = (
        XForm.objects.using(DEFAULT_DB_ALIAS)
        .select_related("project")
        .filter(pk=pk)
        .first()
    )
    if found is not None:
        yield from form_owners(found)


def private_dataview_owners(project):
    """The accounts owning each form, and its project, that an active dataview
    in ``project`` reads and whose data is not public.

    Anyone can read a dataview in a public project, so making ``project``
    public publishes the rows of each such form.

    Reads the primary, as the requirement lookup does. A lagging replica can
    miss a dataview that already exists."""
    for user_id, organization_id in (
        DataView.objects.using(DEFAULT_DB_ALIAS)
        .filter(
            project=project,
            deleted_at__isnull=True,
            xform__deleted_at__isnull=True,
            xform__shared_data=False,
        )
        .order_by()
        .values_list("xform__user_id", "xform__project__organization_id")
        .distinct()
    ):
        yield user_id
        yield organization_id


def private_merged_source_owners(project):
    """The accounts owning each active source form, and its project, whose
    data is not public, of a merged dataset in ``project`` that is not public.

    Saving ``project`` public makes each such merged dataset public, and a
    public merged dataset serves the submissions of its source forms. Reads
    the primary, as :func:`private_dataview_owners` does."""
    for user_id, organization_id in (
        MergedXForm.objects.using(DEFAULT_DB_ALIAS)
        .filter(
            project=project,
            deleted_at__isnull=True,
            shared=False,
            xforms__deleted_at__isnull=True,
            xforms__shared_data=False,
        )
        .order_by()
        .values_list("xforms__user_id", "xforms__project__organization_id")
        .distinct()
    ):
        yield user_id
        yield organization_id


def content_owners(content_object):
    """The accounts owning a form, project or submission."""
    if isinstance(content_object, XForm):
        yield from form_owners(content_object)
    elif isinstance(content_object, Project):
        yield from project_owners(content_object)
    elif isinstance(content_object, Instance):
        yield from form_owners(content_object.xform)


def granted_owners(granted):
    """The accounts owning each object in ``granted``, ``(object, role)``
    pairs."""
    for obj, _role in granted:
        yield from content_owners(obj)


def new_role_owners(granted, users):
    """The accounts owning each object in ``granted``, ``(object, role)``
    pairs, that one of ``users`` does not hold the role on yet by a direct
    grant, as :func:`roles_not_held` counts it."""
    yield from granted_owners(roles_not_held(granted, users))


def team_holding_owners(teams):
    """The accounts owning each project and form ``teams`` own or manage.

    Joining or moving a team hands its roles on, so an organisation whose
    project or form a team owns or manages governs that too, whichever
    organisation the team belongs to. A lesser role hands out nothing the
    gated actions protect, so its organisation does not count."""
    projects, xforms = team_admin_objects(teams)
    yield from projects.values_list("organization_id", flat=True).distinct()
    for user_id, organization_id in xforms.values_list(
        "user_id", "project__organization_id"
    ).distinct():
        yield user_id
        yield organization_id


def team_owners(team):
    """The account owning ``team``, and the owners of what it owns or
    manages."""
    yield team.organization_id
    yield from team_holding_owners((team,))

# -*- coding: utf-8 -*-
"""The accounts that own what a gated action touches.

Most helpers are generators, and the others return querysets, so the rows
they read are fetched only when a gate needs the owners.
"""

from django.db import DEFAULT_DB_ALIAS
from django.db.models import Q

from onadata.apps.logger.models import (
    DataView,
    EntityList,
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
        yield from _merged_source_owners((xform.pk,))


def primary_form_owners(xform):
    """:func:`form_owners` of ``xform`` as the primary shows it. A move can
    have changed its project, or a transfer its project's owner, just now."""
    yield from form_owners(
        XForm.objects.using(DEFAULT_DB_ALIAS).select_related("project").get(pk=xform.pk)
    )


def _merged_source_owners(merged_pks, active_only=False):
    """The accounts owning each source form, and its project, of the merged
    datasets with primary keys ``merged_pks``. Deleted sources count too,
    unless ``active_only``. A webhook reaches them, but no submission of
    theirs is served. Reads the primary, as :func:`source_forms` does."""
    active = {"xforms__deleted_at__isnull": True} if active_only else {}
    for user_id, organization_id in (
        MergedXForm.objects.using(DEFAULT_DB_ALIAS)
        .filter(pk__in=merged_pks, **active)
        .order_by()
        .values_list("xforms__user_id", "xforms__project__organization_id")
        .distinct()
    ):
        yield user_id
        yield organization_id


def form_user_ids(xforms):
    """The accounts owning ``xforms``, a queryset of forms."""
    return xforms.order_by().values_list("user_id", flat=True).distinct()


def linked_dataset_owners(tag, pk):
    """The accounts owning the form, data view or entity list with primary
    key ``pk`` whose data a linked-dataset media row serves. ``tag`` is the
    row's link type, as ``linked_dataset_tag`` reads it.

    Reads the primary, as the requirement lookup does."""
    # Parse as the metadata serializer and the media download do.
    try:
        pk = int(pk)
    except (TypeError, ValueError):
        return
    if tag == "entity_list":
        found = (
            EntityList.objects.using(DEFAULT_DB_ALIAS)
            .select_related("project")
            .filter(pk=pk)
            .first()
        )
        if found is not None:
            yield from project_owners(found.project)
        return
    if tag == "dataview":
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


def _form_and_project_owners(xforms):
    """The account owning each of ``xforms``, a queryset of forms, and the
    account owning its project."""
    for user_id, organization_id in (
        xforms.order_by().values_list("user_id", "project__organization_id").distinct()
    ):
        yield user_id
        yield organization_id


def source_forms(project, merged_datasets=True):
    """The active forms that an active dataview in ``project`` reads and, with
    ``merged_datasets``, that an active merged dataset in ``project`` reads.

    Each can be in another project. A dataview over a merged dataset reads the
    active source forms of that dataset.

    Reads the primary, as the requirement lookup does. A lagging replica can
    miss a dataview that already exists."""
    dataview_forms = (
        DataView.objects.using(DEFAULT_DB_ALIAS)
        .filter(project=project, deleted_at__isnull=True)
        .values("xform_id")
    )
    merged = Q(pk__in=dataview_forms)
    if merged_datasets:
        merged |= Q(project=project)
    merged_sources = (
        MergedXForm.objects.using(DEFAULT_DB_ALIAS)
        .filter(merged, deleted_at__isnull=True, xforms__isnull=False)
        .values("xforms")
    )
    return XForm.objects.using(DEFAULT_DB_ALIAS).filter(
        Q(pk__in=dataview_forms) | Q(pk__in=merged_sources),
        deleted_at__isnull=True,
    )


def source_form_owners(project):
    """The accounts owning each form of :func:`source_forms`, and its project.

    A transfer moves the dataviews and merged datasets of ``project``, and they
    keep reading those forms."""
    yield from _form_and_project_owners(source_forms(project))


def private_dataview_owners(project):
    """The accounts owning each form, and its project, that an active dataview
    in ``project`` reads and whose data is not public.

    Anyone can read a dataview in a public project, so making ``project``
    public publishes the rows of each such form."""
    yield from _form_and_project_owners(
        source_forms(project, merged_datasets=False).filter(shared_data=False)
    )


def private_merged_source_owners(project):
    """The accounts owning each active source form, and its project, whose
    data is not public, of a merged dataset in ``project`` that is not public.

    Saving ``project`` public makes each such merged dataset public, and a
    public merged dataset serves the submissions of its source forms. Reads
    the primary, as :func:`source_forms` does."""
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
    grant, as :func:`roles_not_held` counts it. Reads the grants from the
    primary, as the requirement lookup does."""
    yield from granted_owners(roles_not_held(granted, users, using=DEFAULT_DB_ALIAS))


def team_holding_owners(teams):
    """The accounts owning each project and form ``teams`` own or manage, and
    each active source form, and its project, of a merged dataset among those
    forms.

    Joining or moving a team hands its roles on, so an organisation whose
    project or form a team owns or manages governs that too, whichever
    organisation the team belongs to. A lesser role hands out nothing the
    gated actions protect, so its organisation does not count. Reads the
    primary, as the requirement lookup does."""
    projects, xforms = team_admin_objects(teams, using=DEFAULT_DB_ALIAS)
    yield from projects.values_list("organization_id", flat=True).distinct()
    yield from _form_and_project_owners(xforms)
    yield from _merged_source_owners(
        xforms.filter(is_merged_dataset=True).values("pk"), active_only=True
    )


def team_owners(team):
    """The account owning ``team``, and the owners of what it owns or
    manages."""
    yield team.organization_id
    yield from team_holding_owners((team,))

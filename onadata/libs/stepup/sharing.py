# -*- coding: utf-8 -*-
"""Which owner and manager roles a share, a team or organisation join, a
form move or a meta permissions write hands out, and to whom."""

from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import FieldDoesNotExist

from guardian.shortcuts import get_objects_for_group, get_perms, get_user_perms
from guardian.utils import get_group_obj_perms_model, get_user_obj_perms_model

from onadata.apps.logger.models import Project, ProjectInvitation, XForm
from onadata.apps.main.models import MetaData
from onadata.libs.permissions import (
    ROLES,
    ManagerRole,
    OwnerRole,
    get_role,
    get_team_project_default_permissions,
)
from onadata.libs.stepup.policy import (
    ADMIN_ROLE_NAMES,
    GATE_TRANSFER_PROJECT,
    is_gated,
)
from onadata.libs.utils.common_tags import XFORM_META_PERMS
from onadata.libs.utils.project_utils import get_project_users
from onadata.libs.utils.xform_utils import (
    get_xform_users,
    meta_perms_roles,
    role_under_meta_perms,
    roles_under_meta_perms,
)


def _stored_meta_perms(xforms):
    """Each of ``xforms``' stored meta permissions values, keyed by form pk,
    read in one query."""
    stored = {}
    for object_id, value in MetaData.objects.filter(
        content_type=ContentType.objects.get_for_model(XForm),
        object_id__in=[xform.pk for xform in xforms],
        data_type=XFORM_META_PERMS,
    ).values_list("object_id", "data_value"):
        stored.setdefault(object_id, []).append(value)
    return stored


def admin_roles_granted(xforms, role_name, stored=None):
    """``(xform, role)`` for each owner or manager role that sharing ``xforms``
    as ``role_name`` grants.

    A form's meta permissions can turn a lesser role into an admin one, so a
    gate that read only ``role_name`` would let an editor share through.
    ``stored`` is ``_stored_meta_perms`` of ``xforms``, when already read.
    """
    xforms = list(xforms)
    if stored is None:
        stored = _stored_meta_perms(xforms)
    return [
        (xform, ROLES[name])
        for xform in xforms
        for name in sorted(roles_under_meta_perms(stored.get(xform.pk, ()), role_name))
        if name in ADMIN_ROLE_NAMES
    ]


def grants_admin_role(xforms, role_name):
    """Whether sharing ``xforms`` as ``role_name`` grants an owner or manager
    role on any of them."""
    return role_name in ADMIN_ROLE_NAMES or bool(admin_roles_granted(xforms, role_name))


def admin_role(role_name):
    """The owner or manager role named ``role_name``, or None for any other
    role."""
    return ROLES[role_name] if role_name in ADMIN_ROLE_NAMES else None


def project_admin_roles_granted(project, role_name):
    """``(obj, role)`` for each owner or manager role that sharing ``project``
    as ``role_name`` grants on it, its entity lists and its forms."""
    role = admin_role(role_name)
    outright = (
        [(project, role)]
        + [(entity_list, role) for entity_list in project.entity_lists.all()]
        if role
        else []
    )
    return outright + admin_roles_granted(project.xform_set.all(), role_name)


def _direct_perms_on_model(holder, instances) -> dict:
    """The codenames ``holder``, a user or a group, holds by a direct grant on
    each of ``instances``, all of one model, keyed by primary key."""
    if isinstance(holder, Group):
        field, perms_model = "group", get_group_obj_perms_model(instances[0])
    else:
        field, perms_model = "user", get_user_obj_perms_model(instances[0])
    try:
        # pylint: disable=protected-access
        perms_model._meta.get_field("object_pk")
    except FieldDoesNotExist:
        rows = perms_model.objects.filter(
            **{f"{field}_id": holder.pk},
            content_object_id__in=[instance.pk for instance in instances],
        ).values_list("content_object_id", "permission__codename")
        held = {}
        for pk, codename in rows:
            held.setdefault(pk, set()).add(codename)
        return held
    read = get_perms if field == "group" else get_user_perms
    return {instance.pk: set(read(holder, instance)) for instance in instances}


def holds_roles(holder, granted):
    """Whether ``holder``, a user or a group, already holds every
    ``(obj, role)`` in ``granted`` by a direct grant, so a share granting them
    hands out nothing new.

    A share writes direct grants. A user's role that comes only from a team
    does not count, because the direct grant stays after the user leaves the
    team. Reads one query per model in ``granted``."""
    by_model = {}
    for obj, _role in granted:
        by_model.setdefault(type(obj), []).append(obj)
    held = {
        (model, pk): codenames
        for model, instances in by_model.items()
        for pk, codenames in _direct_perms_on_model(holder, instances).items()
    }
    return all(
        role.has_role(held.get((type(obj), obj.pk), ()), obj) for obj, role in granted
    )


def appoints_admins(xform, meta_perms):
    """Whether applying ``meta_perms`` to ``xform`` makes one of its current
    users an owner or manager they are not yet by a direct grant.

    Applying them re-assigns every user of the form whose role is in a slot,
    so writing back an unchanged value still promotes anyone who reached a
    slot's role since the value was last applied. The new role is a direct
    grant, so a role that comes only from a team does not count."""
    promoted = []
    for user, details in get_xform_users(xform).items():
        name = role_under_meta_perms(meta_perms, details["role"])
        if name != details["role"] and name in ADMIN_ROLE_NAMES:
            promoted.append((user, ROLES[name]))
    if not promoted:
        return False
    held = {}
    for user_id, codename in xform.xformuserobjectpermission_set.filter(
        user__in=[user for user, _role in promoted]
    ).values_list("user_id", "permission__codename"):
        held.setdefault(user_id, set()).add(codename)
    return any(
        not role.has_role(held.get(user.pk, ()), xform) for user, role in promoted
    )


def reapplying_appoints_admins(xforms):
    """Whether re-applying the stored meta permissions of any of ``xforms``
    makes one of its users an owner or manager they are not yet."""
    xforms = list(xforms)
    stored = _stored_meta_perms(xforms)
    return any(
        appoints_admins(xform, meta_perms)
        for xform in xforms
        for meta_perms in stored.get(xform.pk, ())
    )


def team_reaches_admin_role(team):
    """Whether joining ``team`` leads to owning or managing a project or form
    that is not deleted.

    The team may hold that role outright, or hold one that a form's meta
    permissions turn into owner or manager. A manager's permissions are a
    subset of an owner's, so matching them finds both."""
    holds_outright = any(
        get_objects_for_group(
            team,
            ManagerRole.class_to_permissions[model],
            klass=model,
            accept_global_perms=False,
        )
        .filter(deleted_at__isnull=True)
        .exists()
        for model in (Project, XForm)
    )
    if holds_outright:
        return True
    xforms = list(
        XForm.objects.filter(
            xformgroupobjectpermission__group=team, deleted_at__isnull=True
        )
        .only("pk")
        .distinct()
    )
    stored = _stored_meta_perms(xforms)
    return any(
        name in ADMIN_ROLE_NAMES
        for xform in xforms
        for name in roles_under_meta_perms(
            stored.get(xform.pk, ()), get_role(get_perms(team, xform), xform)
        )
    )


def move_appoints_admins(xform, project):
    """Whether moving ``xform`` into ``project`` makes someone an owner or
    manager of it who is not one of ``project``.

    The move gives the form the project's roles, then applies the form's meta
    permissions to them. A pending invitation gives its role once accepted,
    so it counts as a user with that role."""
    teams = {
        perm.group
        for perm in project.projectgroupobjectpermission_set.select_related("group")
    }
    invited = project.invitations.filter(
        status=ProjectInvitation.Status.PENDING
    ).values_list("role", flat=True)
    roles = (
        {details["role"] for details in get_project_users(project).values()}
        | {get_role(get_perms(team, project), project) for team in teams}
        | set(invited)
    )
    return any(
        name in ADMIN_ROLE_NAMES
        for role in roles - ADMIN_ROLE_NAMES
        for name in meta_perms_roles(xform, role)
    )


def moves_form_to_another_account(xform, project):
    """Whether moving ``xform`` into ``project`` puts it in an account other
    than its owner or the owner of its current project.

    A form can sit in a project of an account that does not own it. A move
    into a project of its owner then takes the data out of the other account."""
    return {xform.user_id, xform.project.organization_id} != {project.organization_id}


def move_needs_admin_grant(xform, project):
    """Whether moving ``xform`` into ``project`` needs the share-form-admin
    grant: the move appoints admins, and no transfer grant covers them.

    Where transfers are gated, a move into another account asks for the
    transfer grant, and that grant covers the admins the move appoints."""
    if moves_form_to_another_account(xform, project) and is_gated(
        GATE_TRANSFER_PROJECT
    ):
        return False
    return move_appoints_admins(xform, project)


def _role_shared_with_member(members_team, project, user, role_name):
    if role_name == OwnerRole.name:
        return role_name
    if role_name == ManagerRole.name and project.created_by == user:
        return role_name
    return get_team_project_default_permissions(members_team, project)


def member_admin_roles(projects, members_team, user, role_name):
    """``(obj, role)`` for each owner or manager role that adding ``user`` to
    an organisation as ``role_name`` shares with them on ``projects``, the
    organisation's projects.

    Mirrors ``add_user_to_organization``, which also runs for an existing
    member. Each project is shared at the members team's role on it, with its
    forms and entity lists. An owner gets ``role_name`` on every project, and
    a manager gets it on the projects they created."""
    projects = list(projects.prefetch_related("xform_set", "entity_lists"))
    stored = _stored_meta_perms(
        [xform for project in projects for xform in project.xform_set.all()]
    )
    granted = []
    for project in projects:
        shared = _role_shared_with_member(members_team, project, user, role_name)
        role = admin_role(shared)
        if role is not None:
            granted.append((project, role))
            granted.extend(
                (entity_list, role) for entity_list in project.entity_lists.all()
            )
        granted.extend(
            admin_roles_granted(project.xform_set.all(), shared, stored=stored)
        )
    return granted

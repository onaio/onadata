# -*- coding: utf-8 -*-
"""Which owner and manager roles a share, a team or organisation join, a
form move or a meta permissions write hands out, and to whom."""

from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import FieldDoesNotExist
from django.db.models import Count, Q

from guardian.shortcuts import get_perms, get_user_perms
from guardian.utils import get_group_obj_perms_model, get_user_obj_perms_model

from onadata.apps.logger.models import Project, XForm
from onadata.apps.logger.models.project import (
    ProjectGroupObjectPermission,
    ProjectUserObjectPermission,
)
from onadata.apps.logger.models.xform import (
    XFormGroupObjectPermission,
    XFormUserObjectPermission,
)
from onadata.apps.main.models import MetaData
from onadata.libs.permissions import (
    ROLES,
    ManagerRole,
    OwnerRole,
    get_role,
    get_team_project_default_permissions,
)
from onadata.libs.stepup.policy import ADMIN_ROLE_NAMES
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
    return _stored_meta_perms_of([xform.pk for xform in xforms])


def _stored_meta_perms_of(xform_pks, using=None):
    stored = {}
    for object_id, value in (
        MetaData.objects.db_manager(using)
        .filter(
            content_type=ContentType.objects.get_for_model(XForm),
            object_id__in=xform_pks,
            data_type=XFORM_META_PERMS,
        )
        .values_list("object_id", "data_value")
    ):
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


#: The direct user permission model of each model a share grants a role on.
_USER_PERMISSION_MODELS = {
    Project: ProjectUserObjectPermission,
    XForm: XFormUserObjectPermission,
}


def _direct_codenames(users, objects, using=None) -> dict:
    """The codenames each of ``users`` holds on each of ``objects``, Projects
    and XForms, by a direct grant, keyed by ``(user pk, model, object pk)``.
    One query per model, on the database ``using`` names."""
    pks_by_model = {}
    for obj in objects:
        pks_by_model.setdefault(type(obj), set()).add(obj.pk)
    held = {}
    for model, pks in pks_by_model.items():
        for user_pk, object_pk, codename in (
            _USER_PERMISSION_MODELS[model]
            .objects.db_manager(using)
            .filter(user__in=users, content_object_id__in=pks)
            .values_list("user_id", "content_object_id", "permission__codename")
        ):
            held.setdefault((user_pk, model, object_pk), set()).add(codename)
    return held


def roles_not_held(granted, users, using=None) -> list:
    """The ``(obj, role)`` pairs in ``granted`` that one of ``users`` does
    not hold yet by a direct grant, as :func:`holds_roles` counts it.

    Reads the grants on Projects and XForms in one query per model, whatever
    the number of objects and users, on the database ``using`` names."""
    granted, users = list(granted), list(users)
    held = _direct_codenames(
        users,
        [obj for obj, _role in granted if type(obj) in _USER_PERMISSION_MODELS],
        using=using,
    )

    def holds(user, obj, role):
        if type(obj) not in _USER_PERMISSION_MODELS:
            return holds_roles(user, ((obj, role),))
        return role.has_role(held.get((user.pk, type(obj), obj.pk), ()), obj)

    return [
        (obj, role)
        for obj, role in granted
        if not all(holds(user, obj, role) for user in users)
    ]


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


def _team_xform_codenames(team, xforms) -> dict:
    """The codenames ``team`` holds on each of ``xforms``, keyed by form pk,
    read in one query."""
    held = {}
    for xform_pk, codename in XFormGroupObjectPermission.objects.filter(
        group=team, content_object_id__in=[xform.pk for xform in xforms]
    ).values_list("content_object_id", "permission__codename"):
        held.setdefault(xform_pk, set()).add(codename)
    return held


def team_share_admin_forms(
    team, xforms, role_name, grants_new_admin, using=None
) -> list:
    """The forms among ``xforms`` of which sharing their project with ``team``
    as ``role_name`` makes someone an owner or manager.

    That is a form on which the share grants the team an admin role it does
    not hold yet, counted only when ``grants_new_admin``, or a form whose
    stored meta permissions, applied again, promote one of its users. The
    stored meta permissions and the team's grants are read in one query
    each. The meta permissions are read from the database ``using`` names."""
    xforms = list(xforms)
    stored = _stored_meta_perms_of([xform.pk for xform in xforms], using=using)
    granted = set()
    if grants_new_admin:
        held = _team_xform_codenames(team, xforms)
        granted = {
            xform.pk
            for xform, role in admin_roles_granted(xforms, role_name, stored=stored)
            if not role.has_role(held.get(xform.pk, ()), xform)
        }
    return [
        xform
        for xform in xforms
        if xform.pk in granted
        or any(appoints_admins(xform, value) for value in stored.get(xform.pk, ()))
    ]


def _admin_object_pks(permission_model, model, teams):
    """A query of the pks of the ``model`` objects, not deleted, that one of
    ``teams`` owns or manages outright.

    A manager's permissions are a subset of an owner's, so holding every one
    of them finds both."""
    codenames = set(ManagerRole.class_to_permissions[model])
    return (
        permission_model.objects.filter(
            group__in=teams,
            content_object__deleted_at__isnull=True,
            permission__codename__in=codenames,
        )
        .order_by()
        .values("group_id", "content_object_id")
        .annotate(held=Count("permission__codename", distinct=True))
        .filter(held=len(codenames))
        .values_list("content_object_id", flat=True)
    )


def _reaches_admin(codenames, model, stored=()):
    """Whether holding ``codenames`` on a ``model`` object, whose stored meta
    permissions are ``stored``, makes the holder an owner or manager."""
    return any(
        name in ADMIN_ROLE_NAMES
        for name in roles_under_meta_perms(stored, get_role(codenames, model))
    )


def _raised_xform_pks(teams, using=None):
    """The pks of the forms, not deleted, whose meta permissions turn a role
    one of ``teams`` holds into owner or manager. Reads the database
    ``using`` names."""
    with_meta_perms = MetaData.objects.filter(
        content_type=ContentType.objects.get_for_model(XForm),
        data_type=XFORM_META_PERMS,
    ).values("object_id")
    held = {}
    for team_pk, xform_pk, codename in (
        XFormGroupObjectPermission.objects.db_manager(using)
        .filter(
            group__in=teams,
            content_object__deleted_at__isnull=True,
            content_object_id__in=with_meta_perms,
        )
        .values_list("group_id", "content_object_id", "permission__codename")
    ):
        held.setdefault((team_pk, xform_pk), set()).add(codename)
    if not held:
        return set()
    stored = _stored_meta_perms_of({xform_pk for _team, xform_pk in held}, using=using)
    return {
        xform_pk
        for (_team, xform_pk), codenames in held.items()
        if _reaches_admin(codenames, XForm, stored.get(xform_pk, ()))
    }


def team_admin_objects(teams, using=None):
    """Querysets of the projects and the forms, not deleted, that ``teams``
    own or manage, and so that joining one of them makes someone an admin of.
    Each reads the database ``using`` names.

    A team may hold that role outright, or hold one that a form's meta
    permissions turn into owner or manager."""
    teams = list(teams)
    projects = Project.objects.db_manager(using).filter(
        pk__in=_admin_object_pks(ProjectGroupObjectPermission, Project, teams)
    )
    xforms = XForm.objects.db_manager(using).filter(
        Q(pk__in=_admin_object_pks(XFormGroupObjectPermission, XForm, teams))
        | Q(pk__in=_raised_xform_pks(teams, using=using))
    )
    return projects, xforms


def team_reaches_admin_role(team):
    """Whether joining ``team`` leads to owning or managing a project or form
    that is not deleted."""
    teams = (team,)
    return (
        _admin_object_pks(ProjectGroupObjectPermission, Project, teams).exists()
        or _admin_object_pks(XFormGroupObjectPermission, XForm, teams).exists()
        or bool(_raised_xform_pks(teams))
    )


def move_appoints_admins(xform, project):
    """Whether moving ``xform`` into ``project`` makes someone an owner or
    manager of it who is not one of ``project``.

    The move gives the form the project's roles, then applies the form's meta
    permissions to them."""
    teams = {
        perm.group
        for perm in project.projectgroupobjectpermission_set.select_related("group")
    }
    roles = {details["role"] for details in get_project_users(project).values()} | {
        get_role(get_perms(team, project), project) for team in teams
    }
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

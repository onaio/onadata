# -*- coding: utf-8 -*-
"""
Permissions module.
"""

import hashlib
import json
from collections import defaultdict
from contextlib import contextmanager, nullcontext
from typing import Any

from django.apps import apps
from django.contrib.auth.models import Group
from django.contrib.contenttypes.models import ContentType
from django.db import connection, transaction
from django.db.models import Q
from django.db.models.base import ModelBase
from django.http import Http404

import six
from guardian import shortcuts as guardian_shortcuts
from guardian.core import ObjectPermissionChecker
from guardian.shortcuts import assign_perm, get_perms, get_users_with_perms, remove_perm
from multidb.pinning import this_thread_is_pinned, use_master
from rest_framework.exceptions import PermissionDenied

from onadata.apps.logger.models.project import (
    Project,
    ProjectGroupObjectPermission,
    ProjectUserObjectPermission,
)
from onadata.apps.logger.models.xform import (
    XForm,
    XFormGroupObjectPermission,
    XFormUserObjectPermission,
)
from onadata.libs.exceptions import NoRecordsPermission
from onadata.libs.utils.common_tags import OWNER_TEAM_NAME, XFORM_META_PERMS
from onadata.libs.utils.model_tools import queryset_iterator

# Userprofile Permissions
CAN_ADD_USERPROFILE = "add_userprofile"
CAN_CHANGE_USERPROFILE = "change_userprofile"
CAN_DELETE_USERPROFILE = "delete_userprofile"
CAN_ADD_PROJECT_TO_PROFILE = "can_add_project"
CAN_ADD_XFORM_TO_PROFILE = "can_add_xform"
CAN_VIEW_PROFILE = "view_profile"

# Organization Permissions
CAN_VIEW_ORGANIZATION_PROFILE = "view_organizationprofile"
CAN_ADD_ORGANIZATION_PROFILE = "add_organizationprofile"
CAN_ADD_ORGANIZATION_PROJECT = "can_add_project"
CAN_ADD_ORGANIZATION_XFORM = "can_add_xform"
CAN_CHANGE_ORGANIZATION_PROFILE = "change_organizationprofile"
CAN_DELETE_ORGANIZATION_PROFILE = "delete_organizationprofile"
IS_ORGANIZATION_OWNER = "is_org_owner"

# XForm Permissions
CAN_CHANGE_XFORM = "change_xform"
CAN_ADD_XFORM = "add_xform"
CAN_DELETE_XFORM = "delete_xform"
CAN_VIEW_XFORM = "view_xform"
CAN_VIEW_XFORM_DATA = "view_xform_data"
CAN_VIEW_XFORM_ALL = "view_xform_all"
CAN_ADD_SUBMISSIONS = "report_xform"
CAN_DELETE_SUBMISSION = "delete_submission"
CAN_TRANSFER_OWNERSHIP = "transfer_xform"
CAN_MOVE_TO_FOLDER = "move_xform"
CAN_EXPORT_XFORM = "can_export_xform_data"

# MergedXform Permissions
CAN_VIEW_MERGED_XFORM = "view_mergedxform"

# Project Permissions
CAN_ADD_PROJECT = "add_project"
CAN_VIEW_PROJECT = "view_project"
CAN_VIEW_PROJECT_DATA = "view_project_data"
CAN_VIEW_PROJECT_ALL = "view_project_all"
CAN_CHANGE_PROJECT = "change_project"
CAN_TRANSFER_PROJECT_OWNERSHIP = "transfer_project"
CAN_DELETE_PROJECT = "delete_project"
CAN_ADD_PROJECT_XFORM = "add_project_xform"
CAN_ADD_SUBMISSIONS_PROJECT = "report_project_xform"
CAN_EXPORT_PROJECT = "can_export_project_data"
CAN_ADD_PROJECT_ENTITYLIST = "add_project_entitylist"

# Data dictionary permissions
CAN_ADD_DATADICTIONARY = "add_datadictionary"
CAN_CHANGE_DATADICTIONARY = "change_datadictionary"
CAN_DELETE_DATADICTIONARY = "delete_datadictionary"

# Entity permissions
CAN_ADD_ENTITYLIST = "add_entitylist"
CAN_VIEW_ENTITYLIST = "view_entitylist"
CAN_CHANGE_ENTITYLIST = "change_entitylist"
CAN_DELETE_ENTITYLIST = "delete_entitylist"

DataDictionary = apps.get_model("viewer", "DataDictionary")
MergedXForm = apps.get_model("logger", "MergedXForm")
OrganizationProfile = apps.get_model("api", "OrganizationProfile")
UserProfile = apps.get_model("main", "UserProfile")
EntityList = apps.get_model("logger", "EntityList")


def _read_from_primary():
    # Nested use_master blocks overwrite the saved pin state and leave the
    # thread pinned after the outer block exits.
    return nullcontext() if this_thread_is_pinned() else use_master


def _get_direct_perms(user_or_group, obj):
    """Return the permissions given to the user or group itself, not through a group."""
    if isinstance(user_or_group, Group):
        return set(guardian_shortcuts.get_group_perms(user_or_group, obj))
    return set(guardian_shortcuts.get_user_perms(user_or_group, obj))


def _lock_scope(obj):
    """Return the part of the role lock key that the object decides."""
    if isinstance(obj, Project):
        return f"project:{obj.pk}"
    if isinstance(obj, (XForm, EntityList)):
        return f"project:{obj.project_id}"
    if isinstance(obj, UserProfile):
        return f"profile:{obj.pk}"
    content_type = ContentType.objects.get_for_model(obj)
    return f"object:{content_type.pk}:{obj.pk}"


def _role_lock_key(user_or_group, obj):
    kind = "group" if isinstance(user_or_group, Group) else "user"
    name = f"onadata-role:{kind}:{user_or_group.pk}:{_lock_scope(obj)}"
    digest = hashlib.blake2b(name.encode(), digest_size=8).digest()
    return int.from_bytes(digest, "big", signed=True)


@contextmanager
def lock_role_changes(*changes):
    """Lock the roles of users or groups in a project until the transaction
    ends.

    Each change is a (user or group, object) pair. The key is the user or
    group and the object's project. Forms, merged datasets and entity lists
    use the project they have when the call runs. While a form moves to
    another project, a change keyed to the old project and a change keyed to
    the new project do not wait for each other. Profiles and other objects use
    the object itself.

    A role change for the same user or group in the same project waits until
    the transaction that holds the lock ends. A share of a project holds the
    lock until all of its forms are done, so other role changes for that user
    in that project wait for the whole share. Changes in other projects do
    not wait.

    A transaction that changes roles for more than one user or group must
    lock them all in one call, before the first change. This call takes its
    locks in one order, so two transactions that do this do not wait for
    each other's role locks in a cycle.
    """
    with _read_from_primary(), transaction.atomic():
        if connection.vendor == "postgresql":
            keys = sorted({_role_lock_key(*change) for change in changes})
            with connection.cursor() as cursor:
                for key in keys:
                    cursor.execute("SELECT pg_advisory_xact_lock(%s)", [key])
        yield


def _perm_change(user_or_group, obj):
    """Lock the role of one user or group, see lock_role_changes."""
    return lock_role_changes((user_or_group, obj))


class Role:
    """
    Base Role class.
    """

    class_to_permissions = defaultdict(list)
    name = None

    @classmethod
    def _remove_obj_permissions(cls, user, obj):
        with _perm_change(user, obj):
            for perm in get_perms(user, obj):
                remove_perm(perm, user, obj)

    @classmethod
    def remove_obj_permissions(cls, user, obj):
        """
        Remove all permissions the user has on the obj.
        """
        cls._remove_obj_permissions(user, obj)

    @classmethod
    def add(cls, user, obj):
        """
        Set the user's or group's own permissions on obj to this role's.

        Permissions that the role keeps are never removed, so the user does
        not lose access while the role is applied again. Permissions that
        come from a group are left alone. Current permissions are read from
        the primary database, since a replica can lag behind a recent change.
        Changes for the same user or group in the same project run one
        transaction at a time, so each one reads the permissions the last
        one wrote. Guardian reports no permissions for inactive users, so
        their extra permissions are not removed.
        """
        role_perms = set(cls.class_to_permissions.get(obj.__class__, []))
        with _perm_change(user, obj):
            current_perms = _get_direct_perms(user, obj)
            for codename in role_perms - current_perms:
                assign_perm(codename, user, obj)
            for codename in current_perms - role_perms:
                remove_perm(codename, user, obj)

    @classmethod
    def has_role(cls, permissions, obj):
        """Check that permission correspond to this role for this object.

        :param permissions: A list of permissions.
        :param obj: An object or class to get the permissions of.
        """
        klass = obj if isinstance(obj, ModelBase) else type(obj)
        try:
            perms_for_role = set(cls.class_to_permissions[klass])
        except KeyError:
            return False

        return perms_for_role.issubset(set(permissions))

    @classmethod
    def user_has_role(cls, user, obj):
        """Check that a user has this role.

        :param user: A user object.
        :param obj: An object to get the permissions of.
        """
        try:
            return user.has_perms(cls.class_to_permissions[type(obj)], obj)
        except KeyError:
            return False


class ReadOnlyRoleNoDownload(Role):
    """
    Read-only no download Role class.
    """

    name = "readonly-no-download"
    permissions = (
        (CAN_VIEW_ORGANIZATION_PROFILE, OrganizationProfile),
        (CAN_VIEW_XFORM, XForm),
        (CAN_VIEW_PROJECT, Project),
        (CAN_VIEW_XFORM_ALL, XForm),
        (CAN_VIEW_PROJECT_ALL, Project),
        (CAN_VIEW_MERGED_XFORM, MergedXForm),
    )

    class_to_permissions = {
        MergedXForm: [CAN_VIEW_MERGED_XFORM],
        Project: [CAN_VIEW_PROJECT, CAN_VIEW_PROJECT_ALL],
        XForm: [
            CAN_VIEW_XFORM,
            CAN_VIEW_XFORM_ALL,
            CAN_VIEW_XFORM_DATA,
        ],
    }


class ReadOnlyRole(Role):
    """
    Read-only Role class.
    """

    name = "readonly"

    class_to_permissions = {
        MergedXForm: [CAN_VIEW_MERGED_XFORM],
        OrganizationProfile: [CAN_VIEW_ORGANIZATION_PROFILE],
        Project: [CAN_EXPORT_PROJECT, CAN_VIEW_PROJECT, CAN_VIEW_PROJECT_ALL],
        XForm: [
            CAN_EXPORT_XFORM,
            CAN_VIEW_XFORM,
            CAN_VIEW_XFORM_ALL,
            CAN_VIEW_XFORM_DATA,
        ],
    }


class DataEntryOnlyRole(Role):
    """
    Data-Entry only Role class.
    """

    name = "dataentry-only"

    class_to_permissions = {
        MergedXForm: [CAN_VIEW_MERGED_XFORM],
        OrganizationProfile: [CAN_VIEW_ORGANIZATION_PROFILE],
        Project: [
            CAN_ADD_SUBMISSIONS_PROJECT,
            CAN_EXPORT_PROJECT,
            CAN_VIEW_PROJECT,
            CAN_VIEW_PROJECT_ALL,
            CAN_VIEW_PROJECT_DATA,
        ],
        XForm: [
            CAN_VIEW_XFORM,
            CAN_ADD_SUBMISSIONS,
        ],
    }


class DataEntryMinorRole(Role):
    """
    User can submit and  has readonly access to data they submitted.
    """

    name = "dataentry-minor"
    class_to_permissions = {
        MergedXForm: [CAN_VIEW_MERGED_XFORM],
        OrganizationProfile: [CAN_VIEW_ORGANIZATION_PROFILE],
        Project: [
            CAN_ADD_SUBMISSIONS_PROJECT,
            CAN_EXPORT_PROJECT,
            CAN_VIEW_PROJECT,
            CAN_VIEW_PROJECT_DATA,
        ],
        XForm: [
            CAN_ADD_SUBMISSIONS,
            CAN_EXPORT_XFORM,
            CAN_VIEW_XFORM,
            CAN_VIEW_XFORM_DATA,
        ],
    }


class DataEntryRole(Role):
    """
    User can submit data and has readonly permissions to all
    the data including data submitted by others.
    """

    name = "dataentry"
    class_to_permissions = {
        MergedXForm: [CAN_VIEW_MERGED_XFORM],
        OrganizationProfile: [CAN_VIEW_ORGANIZATION_PROFILE],
        Project: [
            CAN_ADD_SUBMISSIONS_PROJECT,
            CAN_EXPORT_PROJECT,
            CAN_VIEW_PROJECT,
            CAN_VIEW_PROJECT_ALL,
            CAN_VIEW_PROJECT_DATA,
        ],
        XForm: [
            CAN_ADD_SUBMISSIONS,
            CAN_EXPORT_XFORM,
            CAN_VIEW_XFORM,
            CAN_VIEW_XFORM_ALL,
            CAN_VIEW_XFORM_DATA,
        ],
    }


class EditorNoDownload(Role):
    """
    User can submit data, read and edit only the data they submitted
    but will not be able to export data.
    """

    name = "editor-no-download"
    class_to_permissions = {
        MergedXForm: [CAN_VIEW_MERGED_XFORM],
        OrganizationProfile: [CAN_VIEW_ORGANIZATION_PROFILE],
        Project: [
            CAN_ADD_SUBMISSIONS_PROJECT,
            CAN_CHANGE_PROJECT,
            CAN_EXPORT_PROJECT,
            CAN_VIEW_PROJECT,
            CAN_VIEW_PROJECT_DATA,
        ],
        XForm: [
            CAN_ADD_SUBMISSIONS,
            CAN_CHANGE_XFORM,
            CAN_DELETE_SUBMISSION,
            CAN_VIEW_XFORM,
            CAN_VIEW_XFORM_DATA,
        ],
    }


class EditorMinorRole(Role):
    """
    User can submit data, read and edit only the data they submitted.
    """

    name = "editor-minor"
    class_to_permissions = {
        MergedXForm: [CAN_VIEW_MERGED_XFORM],
        OrganizationProfile: [CAN_VIEW_ORGANIZATION_PROFILE],
        Project: [
            CAN_ADD_SUBMISSIONS_PROJECT,
            CAN_CHANGE_PROJECT,
            CAN_EXPORT_PROJECT,
            CAN_VIEW_PROJECT,
            CAN_VIEW_PROJECT_DATA,
        ],
        XForm: [
            CAN_ADD_SUBMISSIONS,
            CAN_CHANGE_XFORM,
            CAN_DELETE_SUBMISSION,
            CAN_EXPORT_XFORM,
            CAN_VIEW_XFORM,
            CAN_VIEW_XFORM_DATA,
        ],
    }


class EditorRole(Role):
    """
    User can submit, read and edit any submitted data.
    """

    name = "editor"
    class_to_permissions = {
        MergedXForm: [CAN_VIEW_MERGED_XFORM],
        OrganizationProfile: [CAN_VIEW_ORGANIZATION_PROFILE],
        Project: [
            CAN_ADD_SUBMISSIONS_PROJECT,
            CAN_CHANGE_PROJECT,
            CAN_EXPORT_PROJECT,
            CAN_VIEW_PROJECT,
            CAN_VIEW_PROJECT_ALL,
            CAN_VIEW_PROJECT_DATA,
        ],
        XForm: [
            CAN_ADD_SUBMISSIONS,
            CAN_CHANGE_XFORM,
            CAN_DELETE_SUBMISSION,
            CAN_EXPORT_XFORM,
            CAN_VIEW_XFORM,
            CAN_VIEW_XFORM_ALL,
            CAN_VIEW_XFORM_DATA,
        ],
    }


class ManagerRole(Role):
    """
    User can add,delete,edit forms and data as well as
    control access to data, forms and projects.
    """

    name = "manager"
    class_to_permissions = {
        MergedXForm: [CAN_VIEW_MERGED_XFORM],
        OrganizationProfile: [
            CAN_ADD_ORGANIZATION_PROJECT,
            CAN_ADD_ORGANIZATION_XFORM,
            CAN_VIEW_ORGANIZATION_PROFILE,
        ],
        Project: [
            CAN_ADD_PROJECT,
            CAN_ADD_PROJECT_XFORM,
            CAN_ADD_SUBMISSIONS_PROJECT,
            CAN_CHANGE_PROJECT,
            CAN_EXPORT_PROJECT,
            CAN_VIEW_PROJECT,
            CAN_VIEW_PROJECT_ALL,
            CAN_VIEW_PROJECT_DATA,
            CAN_ADD_PROJECT_ENTITYLIST,
        ],
        UserProfile: [
            CAN_ADD_PROJECT_TO_PROFILE,
            CAN_ADD_XFORM_TO_PROFILE,
            CAN_VIEW_PROFILE,
        ],
        XForm: [
            CAN_ADD_SUBMISSIONS,
            CAN_ADD_XFORM,
            CAN_CHANGE_XFORM,
            CAN_DELETE_SUBMISSION,
            CAN_DELETE_XFORM,
            CAN_EXPORT_XFORM,
            CAN_VIEW_XFORM,
            CAN_VIEW_XFORM_ALL,
            CAN_VIEW_XFORM_DATA,
        ],
        EntityList: [
            CAN_ADD_ENTITYLIST,
            CAN_VIEW_ENTITYLIST,
            CAN_CHANGE_ENTITYLIST,
            CAN_DELETE_ENTITYLIST,
        ],
    }


class MemberRole(Role):
    """
    This is a role for a member of an organization.
    """

    name = "member"


class OwnerRole(Role):
    """
    This is a role for an owner of a dataset, organization, or project.
    """

    name = "owner"
    class_to_permissions = {
        DataDictionary: [
            CAN_ADD_DATADICTIONARY,
            CAN_CHANGE_DATADICTIONARY,
            CAN_DELETE_DATADICTIONARY,
        ],
        MergedXForm: [CAN_VIEW_MERGED_XFORM],
        OrganizationProfile: [
            CAN_ADD_ORGANIZATION_PROJECT,
            CAN_ADD_ORGANIZATION_XFORM,
            CAN_ADD_ORGANIZATION_PROFILE,
            CAN_CHANGE_ORGANIZATION_PROFILE,
            CAN_DELETE_ORGANIZATION_PROFILE,
            CAN_VIEW_ORGANIZATION_PROFILE,
            IS_ORGANIZATION_OWNER,
        ],
        Project: [
            CAN_ADD_PROJECT,
            CAN_ADD_PROJECT_XFORM,
            CAN_ADD_SUBMISSIONS_PROJECT,
            CAN_CHANGE_PROJECT,
            CAN_DELETE_PROJECT,
            CAN_EXPORT_PROJECT,
            CAN_TRANSFER_PROJECT_OWNERSHIP,
            CAN_VIEW_PROJECT,
            CAN_VIEW_PROJECT_ALL,
            CAN_VIEW_PROJECT_DATA,
            CAN_ADD_PROJECT_ENTITYLIST,
        ],
        UserProfile: [
            CAN_ADD_PROJECT_TO_PROFILE,
            CAN_ADD_XFORM_TO_PROFILE,
            CAN_ADD_USERPROFILE,
            CAN_CHANGE_USERPROFILE,
            CAN_DELETE_USERPROFILE,
            CAN_VIEW_PROFILE,
        ],
        XForm: [
            CAN_ADD_SUBMISSIONS,
            CAN_ADD_XFORM,
            CAN_CHANGE_XFORM,
            CAN_DELETE_SUBMISSION,
            CAN_DELETE_XFORM,
            CAN_EXPORT_XFORM,
            CAN_VIEW_XFORM,
            CAN_VIEW_XFORM_ALL,
            CAN_VIEW_XFORM_DATA,
            CAN_MOVE_TO_FOLDER,
            CAN_TRANSFER_OWNERSHIP,
        ],
        EntityList: [
            CAN_ADD_ENTITYLIST,
            CAN_VIEW_ENTITYLIST,
            CAN_CHANGE_ENTITYLIST,
            CAN_DELETE_ENTITYLIST,
        ],
    }


ROLES_ORDERED = [
    ReadOnlyRoleNoDownload,
    ReadOnlyRole,
    DataEntryOnlyRole,
    DataEntryMinorRole,
    DataEntryRole,
    EditorNoDownload,
    EditorMinorRole,
    EditorRole,
    ManagerRole,
    OwnerRole,
]

ROLES = {role.name: role for role in ROLES_ORDERED}


def is_organization(obj):
    """
    Some OrganizationProfiles have a pointer to the UserProfile, but no
    UserProfiles do. Check for that first since it avoids a database hit.
    """
    try:
        return hasattr(obj, "userprofile_ptr") or obj.organizationprofile is not None
    except OrganizationProfile.DoesNotExist:
        return False


def is_organization_user(user):
    """Return True if the auth ``User`` row backs an organization account.

    ``is_organization`` operates on a profile, not a ``User`` (a raw ``User``
    has no ``organizationprofile`` accessor). Organization accounts always have
    a profile, so a missing profile means the user is not an organization.
    """
    return hasattr(user, "profile") and is_organization(user.profile)


def get_role(permissions, obj):
    """
    Return the user role for the given obj permissions.
    """
    for role in reversed(ROLES_ORDERED):
        if role.has_role(permissions, obj):
            return role.name
    return None


def get_role_in_org(user, organization):
    """
    Return the user role in the organization.
    """
    perms = get_perms(user, organization)

    if "is_org_owner" in perms:
        return OwnerRole.name

    return get_role(perms, organization) or MemberRole.name


def is_organization_admin(user, organization):
    """Return True if ``user`` is an owner or manager of ``organization``.

    Owners are members of the organization's Owners team or holders of the
    owner role on the organization; managers hold the manager role.

    :param user: The user to check if admin in org
    :param organization: The organization to check in
    :return: True of the user is an admin, False otherwise
    """
    return (
        organization.is_organization_owner(user)
        or OwnerRole.user_has_role(user, organization)
        or ManagerRole.user_has_role(user, organization)
    )


def get_user_perms(obj):
    """
    Return XFormUserObjectPermission or ProjectUserObjectPermission queryset.
    """
    model = XFormUserObjectPermission if isinstance(obj, XForm) else None
    model = ProjectUserObjectPermission if isinstance(obj, Project) else model

    return (
        queryset_iterator(model.objects.filter(content_object_id=obj.pk))
        if model
        else None
    )


def get_group_perms(obj):
    """
    Return XFormGroupObjectPermission or ProjectGroupObjectPermission queryset.
    """
    model = XFormGroupObjectPermission if isinstance(obj, XForm) else None
    model = ProjectGroupObjectPermission if isinstance(obj, Project) else model

    return (
        queryset_iterator(model.objects.filter(content_object_id=obj.pk))
        if model
        else None
    )


def _get_group_users_with_perms(obj, attach_perms=False, user_perms=None):
    """
    Returns a list of users in the groups with permissions on the object obj.
    """
    group_obj_perms = get_group_perms(obj)
    if group_obj_perms is None:
        return get_users_with_perms(
            obj, attach_perms=attach_perms, with_group_users=True
        )
    group_users = {}
    if attach_perms:
        if user_perms:
            group_users.update(user_perms)
        _cache = {}
        for perm in group_obj_perms:
            if perm.group not in _cache:
                _cache[perm.group] = perm.group.user_set.all()
            for user in _cache[perm.group]:
                if user in group_users:
                    group_users[user].add(perm.permission.codename)
                else:
                    group_users[user] = set([perm.permission.codename])
    else:
        group_users = set() if not user_perms else set(user_perms)
        for perm in group_obj_perms.distinct("group"):
            group_users.union(set(user for user in perm.group.user_set.all()))
        group_users = list(group_obj_perms)

    return group_users


def _get_users_with_perms(obj, attach_perms=False, with_group_users=None):
    """
    Returns a list of users with their permissions on an object obj.
    """
    user_obj_perms = get_user_perms(obj)
    if user_obj_perms is None:
        return get_users_with_perms(
            obj, attach_perms=attach_perms, with_group_users=with_group_users
        )
    user_perms = {}
    if attach_perms:
        for perm in user_obj_perms:
            if perm.user in user_perms:
                user_perms[perm.user].add(perm.permission.codename)
            else:
                user_perms[perm.user] = set([perm.permission.codename])
    else:
        user_perms = [
            perm.user for perm in user_obj_perms.only("user").distinct("user")
        ]

    if with_group_users:
        user_perms = _get_group_users_with_perms(obj, attach_perms, user_perms)

    return user_perms


# pylint: disable=invalid-name
def get_object_users_with_permissions(
    obj,
    username=False,
    with_group_users=False,  # pylint: disable=invalid-name
):
    """
    Returns users, roles and permissions for an object.

    :param obj: object, the object to check permissions on
    :param username: bool, when True set username instead of a User object
    """
    result = []

    if obj:
        users_with_perms = _get_users_with_perms(
            obj, attach_perms=True, with_group_users=with_group_users
        ).items()

        result = []
        for user, permissions in users_with_perms:
            # create missing user profile
            try:
                profile = user.profile
            except UserProfile.DoesNotExist:
                profile = UserProfile.objects.create(user=user)

            result.append(
                {
                    "user": user.username if username else user,
                    "first_name": user.first_name,
                    "last_name": user.last_name,
                    "role": get_role(permissions, obj),
                    "is_org": is_organization(profile),
                    "gravatar": profile.gravatar,
                    "metadata": profile.metadata,
                }
            )

    return result


# pylint: disable=invalid-name
def get_team_project_default_permissions(team, project):
    """
    Return team role for given project.
    """
    perms = get_perms(team, project)

    return get_role(perms, project) or ""


def _check_meta_perms_enabled(xform):
    """
    Check for meta-perms settings in the xform metadata model.
    :param xform:
    :return: bool
    """
    return xform.metadata_set.filter(data_type=XFORM_META_PERMS).count() > 0


def can_view_submission(user, instance):
    """
    Return True if ``user`` may view the submission ``instance``.

    The user needs ``view_xform`` on the submission's form. When the form's
    meta permissions are enabled and the form's data is not public, a user
    without ``view_xform_all`` may only view their own submissions, and only
    with ``view_xform_data`` — the same rules the queryset filters apply to
    data reads.
    """
    xform = instance.xform
    perms = set(ObjectPermissionChecker(user).get_perms(xform))

    if CAN_VIEW_XFORM not in perms:
        return False

    if (
        CAN_VIEW_XFORM_ALL in perms
        or xform.shared_data
        or not _check_meta_perms_enabled(xform)
    ):
        return True

    return CAN_VIEW_XFORM_DATA in perms and instance.user_id == user.pk


# pylint: disable=invalid-name
def exclude_items_from_queryset_using_xform_meta_perms(xform, user, queryset):
    """
    Exclude instances from the queryset if meta-perms have been enabled
    """
    if (
        user.has_perm(CAN_VIEW_XFORM_ALL, xform)
        or xform.shared_data
        or not _check_meta_perms_enabled(xform)
    ):
        return queryset
    if user.has_perm(CAN_VIEW_XFORM_DATA, xform):
        return queryset.exclude(~Q(user=user), xform=xform)
    return queryset.none()


def can_read_all_xform_data(user, xform):
    """Returns whether ``user`` may read every submission, whatever the meta perms."""
    return xform.shared_data or user.has_perm(CAN_VIEW_XFORM_ALL, xform)


def export_dataview_query_string(
    user, export, can_read_all_data=can_read_all_xform_data
):
    """Returns ``?dataview=<pk>`` if ``user`` reaches ``export`` only via its dataview.

    Pass a cached ``can_read_all_data`` when calling it once per export.
    """
    dataview_pk = export.options.get("dataview_pk")
    if not dataview_pk or can_read_all_data(user, export.xform):
        return ""

    return f"?dataview={dataview_pk}"


def require_xform_data_access(user, xform):
    """Raises unless ``user`` may read the submissions.

    403 if they can view the form, else 404.
    """
    if xform.shared_data or user.has_perm(CAN_VIEW_XFORM_DATA, xform):
        return

    if user.has_perm(CAN_VIEW_XFORM, xform):
        raise PermissionDenied

    raise Http404


def filter_queryset_xform_meta_perms(xform, user, instance_queryset):
    """
    Check for the specific perms if meta-perms have been enabled
    CAN_VIEW_XFORM_ALL ==> User should be able to view all the data
    CAN_VIEW_XFORM_DATA ===> User should be able to view his/her submitted
    data.  Otherwise should raise forbidden error.
    :param xform:
    :param user:
    :param instance_queryset:
    :return: data
    """
    if (
        user.has_perm(CAN_VIEW_XFORM_ALL, xform)
        or xform.shared_data
        or not _check_meta_perms_enabled(xform)
    ):
        return instance_queryset
    if user.has_perm(CAN_VIEW_XFORM_DATA, xform):
        return instance_queryset.filter(user=user)

    return instance_queryset.none()


def filter_queryset_xform_meta_perms_sql(xform, user, query):
    """
    Check for the specific perms if meta-perms have been enabled
    CAN_VIEW_XFORM_ALL ==> User should be able to view all the data
    CAN_VIEW_XFORM_DATA ===> User should be able to view his/her submitted
     data. Otherwise should raise forbidden error.
    :param xform:
    :param user:
    :param instance_queryset:
    :return: data
    """
    if (
        user.has_perm(CAN_VIEW_XFORM_ALL, xform)
        or xform.shared_data
        or not _check_meta_perms_enabled(xform)
    ):
        return query
    if user.has_perm(CAN_VIEW_XFORM_DATA, xform):
        try:
            if query and isinstance(query, six.string_types):
                query = json.loads(query)
                if isinstance(query, list):
                    query = query[0]
            else:
                query = {}

            query.update({"_submitted_by": user.username})
            return query
        except (ValueError, AttributeError):
            query_list = []
            query_list.append({"_submitted_by": user.username})
            query_list.append(query)
            return query_list
    raise NoRecordsPermission()


def set_project_perms_to_object(obj: Any, project: Project) -> None:
    """Apply project permissions to an object

    Args:
        obj: Object to set permissions for
        project: Project under which the object belongs to
    """
    owners = project.organization.team_set.filter(
        name=f"{project.organization.username}#{OWNER_TEAM_NAME}",
        organization=project.organization,
    )

    if owners:
        OwnerRole.add(owners[0], obj)

    for perm in get_object_users_with_permissions(project, with_group_users=True):
        user = perm["user"]
        role_name = perm["role"]
        role = ROLES.get(role_name)

        if isinstance(obj, XForm) and user == obj.created_by:
            OwnerRole.add(user, obj)

        elif role:
            role.add(user, obj)

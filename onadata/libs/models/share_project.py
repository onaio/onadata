# -*- coding: utf-8 -*-
"""
ShareProject model - facilitate sharing of a project to a user.
"""

from django.contrib.auth import get_user_model
from django.db import connection, transaction

from onadata.libs.permissions import (
    ROLES,
    ManagerRole,
    OwnerRole,
    ReadOnlyRoleNoDownload,
)
from onadata.libs.utils.cache_tools import (
    PROJ_PERM_CACHE,
    clear_project_owner_cache,
    safe_cache_delete,
)
from onadata.libs.utils.common_tags import XFORM_META_PERMS
from onadata.libs.utils.model_tools import queryset_iterator
from onadata.libs.utils.project_utils import propagate_project_permissions_async
from onadata.libs.utils.xform_utils import (
    clear_permissions_cache,
    update_role_by_meta_xform_perms,
)

# pylint: disable=invalid-name
User = get_user_model()

# The first key of the advisory lock that ``lock_project_shares`` takes. Give
# any other advisory lock in onadata a different first key.
PROJECT_SHARES_LOCK_SPACE = 1


def lock_project_shares(project_pk):
    """Wait for, and hold until the transaction ends, the lock that orders the
    share changes of a project.

    It is an advisory lock, not a lock on the project row. A share writes form
    permissions, which take a key share lock on each form row. A form save can
    hold its form row and then update the project row. A lock on the project
    row would take the two rows in the opposite order and could deadlock.
    """
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT pg_advisory_xact_lock(%s, %s)",
            [PROJECT_SHARES_LOCK_SPACE, project_pk],
        )


def remove_xform_permissions(project, user, role):
    """Remove user permissions to all forms for the given ``project``."""
    # remove role from project forms as well
    xform_qs = project.xform_set.all()
    for xform in queryset_iterator(xform_qs):
        # pylint: disable=protected-access
        role._remove_obj_permissions(user, xform)
        # Removed MergedXForm permissions if XForm is also a MergedXForm
        if hasattr(xform, "mergedxform"):
            role._remove_obj_permissions(user, xform.mergedxform)


def remove_entity_list_permissions(project, user, role):
    """Remove user permissions for all entitylists for the given project"""
    entity_list_qs = project.entity_lists.all()
    for entity_list in queryset_iterator(entity_list_qs):
        # pylint: disable=protected-access
        role._remove_obj_permissions(user, entity_list)


class ShareProject:
    """Share project with a user."""

    def __init__(self, project, username, role, remove=False):
        self.project = project
        self.username = username
        self.role = role
        self.remove = remove

    @property
    def user(self):
        """Return the user object for the given ``self.username``."""
        return User.objects.get(username=self.username)

    # pylint: disable=unused-argument
    @transaction.atomic()
    def save(self, **kwargs):
        """Assigns role permissions to a project for the user."""
        # pylint: disable=too-many-nested-blocks
        # Taken even where nothing is gated: a repeat share queued while a gate
        # was on must still be ordered with a later downgrade.
        lock_project_shares(self.project.pk)
        clear_project_owner_cache(self.project.pk)
        safe_cache_delete(f"{PROJ_PERM_CACHE}{self.project.pk}")
        if self.remove:
            self.__remove_user()
        else:
            role = ROLES.get(self.role)

            if role and self.user and self.project:
                role.add(self.user, self.project)

                # apply same role to forms under the project
                xform_qs = self.project.xform_set.all()
                for xform in queryset_iterator(xform_qs):
                    # check if there is xform meta perms set
                    if xform.metadata_set.filter(
                        data_type=XFORM_META_PERMS
                    ) and role not in [ReadOnlyRoleNoDownload, ManagerRole, OwnerRole]:
                        update_role_by_meta_xform_perms(
                            xform, user=self.user, user_role=role
                        )
                    else:
                        clear_permissions_cache(xform)
                        role.add(self.user, xform)

                    # Set MergedXForm permissions if XForm is also a MergedXForm
                    if hasattr(xform, "mergedxform"):
                        role.add(self.user, xform.mergedxform)

                # Apply same role to EntityLists under project
                entity_list_qs = self.project.entity_lists.all()
                for entity_list in queryset_iterator(entity_list_qs):
                    role.add(self.user, entity_list)

        # clear cache
        clear_project_owner_cache(self.project.pk)
        safe_cache_delete(f"{PROJ_PERM_CACHE}{self.project.pk}")
        # propagate KPI permissions
        propagate_project_permissions_async.apply_async(args=[self.project.pk])

    @transaction.atomic()
    def __remove_user(self):
        role = ROLES.get(self.role)

        if role and self.user and self.project:
            remove_xform_permissions(self.project, self.user, role)
            remove_entity_list_permissions(self.project, self.user, role)
            # pylint: disable=protected-access
            role._remove_obj_permissions(self.user, self.project)

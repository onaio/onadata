"""Tests for module onadata.libs.models.share_project"""

from unittest.mock import call, patch

from django.db import connection, transaction

from guardian.shortcuts import get_perms

from onadata.apps.logger.models.data_view import DataView
from onadata.apps.logger.models.entity_list import EntityList
from onadata.apps.logger.models.xform import XForm
from onadata.apps.main.tests.test_base import TestBase
from onadata.libs.models.share_project import (
    PROJECT_SHARES_LOCK_SPACE,
    ShareProject,
)
from onadata.libs.permissions import ManagerRole, ReadOnlyRole
from onadata.libs.tests.models.dataview_test_utils import create_cross_project_dataview


@patch(
    "onadata.libs.models.share_project.propagate_project_permissions_async.apply_async"
)
class ShareProjectTestCase(TestBase):
    """Tests for model ShareProject"""

    def setUp(self):
        super().setUp()

        self._publish_transportation_form()
        self.dataview_form = XForm.objects.all().order_by("-pk")[0]
        DataView.objects.create(
            name="Demo",
            xform=self.dataview_form,
            project=self.project,
            matches_parent=True,
            columns=[],
        )
        self.merged_xf = self._create_merged_dataset()
        self.entity_list = EntityList.objects.create(name="trees", project=self.project)
        self.alice = self._create_user("alice", "Yuao8(-)")
        cross_project_dataview = create_cross_project_dataview(self.project, self.xform)
        self.foreign_xform = cross_project_dataview.xform
        ReadOnlyRole.add(self.alice, self.foreign_xform)

    def test_share(self, mock_propagate):
        """A project is shared with a user

        Permissions assigned to project, xform, mergedxform and dataview
        """
        instance = ShareProject(self.project, self.alice, "manager")
        with patch(
            "onadata.libs.models.share_project.clear_project_owner_cache"
        ) as mock_clear_project_owner_cache, patch(
            "onadata.libs.models.share_project.safe_cache_delete"
        ) as mock_safe_cache_delete:
            instance.save()
        self.alice.refresh_from_db()
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.project))
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.xform))
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.dataview_form))
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.merged_xf))
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.merged_xf.xform_ptr))
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.entity_list))
        self.assertEqual(
            set(get_perms(self.alice, self.foreign_xform)),
            set(ReadOnlyRole.class_to_permissions[XForm]),
        )
        mock_propagate.assert_called_once_with(args=[self.project.pk])
        # Cache is invalidated
        mock_clear_project_owner_cache.assert_has_calls(
            [call(self.project.pk), call(self.project.pk)]
        )
        mock_safe_cache_delete.assert_has_calls(
            [
                call(f"ps-project_permissions-{self.project.pk}"),
                call(f"ps-project_permissions-{self.project.pk}"),
            ]
        )

    def test_remove(self, mock_propagate):
        """A user is removed from a project

        Permissions removed from project, xform, mergedxform and dataview
        """
        # Simulate share project
        ManagerRole.add(self.alice, self.project)
        ManagerRole.add(self.alice, self.xform)
        ManagerRole.add(self.alice, self.dataview_form)
        ManagerRole.add(self.alice, self.merged_xf)
        ManagerRole.add(self.alice, self.merged_xf.xform_ptr)
        ManagerRole.add(self.alice, self.entity_list)
        # Confirm project shared
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.project))
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.xform))
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.dataview_form))
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.merged_xf))
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.merged_xf.xform_ptr))
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.entity_list))
        # Remove user
        instance = ShareProject(self.project, self.alice, "manager", True)
        with patch(
            "onadata.libs.models.share_project.clear_project_owner_cache"
        ) as mock_clear_project_owner_cache, patch(
            "onadata.libs.models.share_project.safe_cache_delete"
        ) as mock_safe_cache_delete:
            instance.save()
        self.assertFalse(ManagerRole.user_has_role(self.alice, self.project))
        self.assertFalse(ManagerRole.user_has_role(self.alice, self.xform))
        self.assertFalse(ManagerRole.user_has_role(self.alice, self.dataview_form))
        self.assertFalse(ManagerRole.user_has_role(self.alice, self.merged_xf))
        self.assertFalse(
            ManagerRole.user_has_role(self.alice, self.merged_xf.xform_ptr)
        )
        self.assertFalse(ManagerRole.user_has_role(self.alice, self.entity_list))
        self.assertEqual(
            set(get_perms(self.alice, self.foreign_xform)),
            set(ReadOnlyRole.class_to_permissions[XForm]),
        )
        mock_propagate.assert_called_once_with(args=[self.project.pk])
        # Cache is invalidated
        mock_clear_project_owner_cache.assert_has_calls(
            [call(self.project.pk), call(self.project.pk)]
        )
        mock_safe_cache_delete.assert_has_calls(
            [
                call(f"ps-project_permissions-{self.project.pk}"),
                call(f"ps-project_permissions-{self.project.pk}"),
            ]
        )

    def test_a_role_change_holds_the_project_shares_lock(self, mock_propagate):
        """A change to a lower role takes the lock a repeat share holds while it
        checks the role."""
        ManagerRole.add(self.alice, self.project)
        self.assertFalse(self._holds_project_shares_lock())

        with transaction.atomic():
            ShareProject(self.project, self.alice.username, ReadOnlyRole.name).save()
            # The lock lasts until the outer transaction ends.
            self.assertTrue(self._holds_project_shares_lock())

        self.assertFalse(self._holds_project_shares_lock())
        self.assertTrue(ReadOnlyRole.user_has_role(self.alice, self.project))
        self.assertFalse(ManagerRole.user_has_role(self.alice, self.project))
        mock_propagate.assert_called_once_with(args=[self.project.pk])

    def _holds_project_shares_lock(self):
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_locks WHERE locktype = 'advisory' "
                "AND classid = %s AND objid = %s AND objsubid = 2 "
                "AND pid = pg_backend_pid() AND granted",
                [PROJECT_SHARES_LOCK_SPACE, self.project.pk],
            )
            return cursor.fetchone()[0] > 0

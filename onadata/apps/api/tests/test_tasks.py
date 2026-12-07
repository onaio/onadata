"""Tests for module onadata.apps.api.tasks"""

import sys
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.db import DatabaseError, OperationalError
from django.utils import timezone

from guardian.shortcuts import get_user_perms
from multidb.pinning import use_master

from onadata.apps.api.tasks import (
    ShareProject,
    delete_xform_submissions_async,
    regenerate_form_instance_json,
    send_project_invitation_email_async,
    share_project_async,
)
from onadata.apps.logger.models import Instance, ProjectInvitation, XForm
from onadata.apps.main.tests.test_base import TestBase
from onadata.libs.permissions import ManagerRole, ReadOnlyRole
from onadata.libs.serializers.organization_serializer import OrganizationSerializer
from onadata.libs.test_utils.lagging_replica import lagging_replica
from onadata.libs.utils.cache_tools import ORG_PROFILE_CACHE
from onadata.libs.utils.email import ProjectInvitationEmail
from onadata.libs.utils.user_auth import get_user_default_project

User = get_user_model()


class SendProjectInivtationEmailAsyncTestCase(TestBase):
    """Tests for send_project_invitation_email_async"""

    def setUp(self) -> None:
        super().setUp()

        project = get_user_default_project(self.user)
        self.invitation = ProjectInvitation.objects.create(
            project=project,
            email="janedoe@example.com",
            role="manager",
        )

    @patch.object(ProjectInvitationEmail, "send")
    def test_sends_email(self, mock_send):
        """Test email is sent"""
        url = "https://example.com/register"
        send_project_invitation_email_async(self.invitation.id, url)
        mock_send.assert_called_once()


class RegenerateFormInstanceJsonTestCase(TestBase):
    """Tests for regenerate_form_instance_json"""

    def test_regenerates_instances_json(self):
        """Regenerates instances json"""

        def mock_get_full_dict(
            self, include_related=True
        ):  # pylint: disable=unused-argument
            return {}

        with patch.object(Instance, "get_full_dict", mock_get_full_dict):
            self._publish_transportation_form_and_submit_instance()

        cache_key = f"xfm-regenerate_instance_json_task-{self.xform.pk}"
        cache.set(cache_key, "foo")
        instance = self.xform.instances.first()
        self.assertFalse(instance.json)
        self.assertFalse(self.xform.is_instance_json_regenerated)
        regenerate_form_instance_json.delay(self.xform.pk)
        instance.refresh_from_db()
        self.assertTrue(instance.json)
        self.xform.refresh_from_db()
        self.assertTrue(self.xform.is_instance_json_regenerated)
        # task_id stored in cache should be deleted
        self.assertIsNone(cache.get(cache_key))

    def test_json_overriden(self):
        """Existing json is overriden"""

        def mock_get_full_dict(
            self, include_related=True
        ):  # pylint: disable=unused-argument
            return {"foo": "bar"}

        with patch.object(Instance, "get_full_dict", mock_get_full_dict):
            self._publish_transportation_form_and_submit_instance()

        instance = self.xform.instances.first()
        self.assertEqual(instance.json.get("foo"), "bar")
        regenerate_form_instance_json.delay(self.xform.pk)
        instance.refresh_from_db()
        self.assertFalse("foo" in instance.json)

    @patch("onadata.apps.api.tasks.logger.exception")
    def test_form_id_invalid(self, mock_log_exception):
        """An invalid xform_id is handled"""

        regenerate_form_instance_json.delay(sys.maxsize)

        mock_log_exception.assert_called_once()

    def test_already_generated(self):
        """Regeneration fails for a form whose regeneration has already been done"""

        def mock_get_full_dict(
            self, include_related=True
        ):  # pylint: disable=unused-argument
            return {}

        with patch.object(Instance, "get_full_dict", mock_get_full_dict):
            self._publish_transportation_form_and_submit_instance()

        self.xform.is_instance_json_regenerated = True
        self.xform.save()
        instance = self.xform.instances.first()
        self.assertFalse(instance.json)
        self.assertTrue(self.xform.is_instance_json_regenerated)
        regenerate_form_instance_json.delay(self.xform.pk)
        instance.refresh_from_db()
        self.assertFalse(instance.json)


def set_cache_for_org(org, request):
    """Utility to set org cache"""
    org_profile_json = OrganizationSerializer(org, context={"request": request}).data
    cache.set(f"{ORG_PROFILE_CACHE}{org.user.username}-owner", org_profile_json)


class ShareProjectAsyncTestCase(TestBase):
    """Tests for share_project_async"""

    def setUp(self):
        super().setUp()

        self._publish_transportation_form()
        self.alice = self._create_user("alice", "Yuao8(-)")

    def test_share(self):
        """Project is shared with user"""
        share_project_async.delay(self.project.id, "alice", "manager")

        self.assertTrue(ManagerRole.user_has_role(self.alice, self.project))

    def test_remove(self):
        """User is removed from project"""
        # Add user to project
        ManagerRole.add(self.alice, self.project)
        # Remove user
        share_project_async.delay(self.project.id, "alice", "manager", True)

        self.assertFalse(ManagerRole.user_has_role(self.alice, self.project))

    def test_a_repeat_checks_the_role_under_the_project_shares_lock(self):
        """A repeat share locks the shares of the project before it checks the
        role, so a role change cannot commit between the check and the share."""
        calls = Mock()
        calls.holds_roles.return_value = False
        with patch(
            "onadata.apps.api.tasks.lock_project_shares", calls.lock_project_shares
        ), patch("onadata.apps.api.tasks.holds_roles", calls.holds_roles):
            share_project_async.delay(
                self.project.id, "alice", "manager", repeat_only=True
            )

        self.assertEqual(
            [mock_call[0] for mock_call in calls.mock_calls],
            ["lock_project_shares", "holds_roles"],
        )
        calls.lock_project_shares.assert_called_once_with(self.project.id)

    def test_a_repeat_reads_the_role_from_the_primary(self):
        """A downgrade that a lagging replica has not replayed still stops a
        repeat share of the old role."""
        ShareProject(self.project, "alice", ManagerRole.name).save()

        with lagging_replica():
            # The eager propagate task enters its own use_master; nested, it
            # leaves this thread pinned to the primary.
            with use_master, patch(
                "onadata.libs.models.share_project."
                "propagate_project_permissions_async"
            ):
                ShareProject(self.project, "alice", ReadOnlyRole.name).save()
            self.assertTrue(
                ManagerRole.has_role(
                    get_user_perms(self.alice, self.project), self.project
                )
            )
            share_project_async.delay(
                self.project.id, "alice", ManagerRole.name, repeat_only=True
            )

        self.assertFalse(ManagerRole.user_has_role(self.alice, self.project))
        self.assertTrue(ReadOnlyRole.user_has_role(self.alice, self.project))

    @patch("onadata.apps.api.tasks.logger.exception")
    def test_invalid_project_id(self, mock_log):
        """Invalid projecct_id is handled"""
        share_project_async.delay(sys.maxsize, "alice", "manager")
        self.assertFalse(ManagerRole.user_has_role(self.alice, self.project))
        mock_log.assert_called_once()

    @patch.object(ShareProject, "save")
    @patch("onadata.apps.api.tasks.share_project_async.retry")
    def test_retry_exceptions(self, mock_retry, mock_share):
        """We retry calls for exceptions"""
        test_cases = [
            (DatabaseError, "DatabaseError"),
            (ConnectionError, "ConnectionError"),
            (OperationalError, "OperationalError"),
        ]

        for exception_class, exception_name in test_cases:
            with self.subTest(exception=exception_name):
                mock_share.side_effect = exception_class
                share_project_async.delay(self.project.id, "alice", "manager")

                self.assertTrue(mock_retry.called)

                _, kwargs = mock_retry.call_args_list[0]

                self.assertTrue(isinstance(kwargs["exc"], exception_class))

                mock_retry.reset_mock()
                mock_share.reset_mock()


class DeleteXFormSubmissionsAsyncLaggingReplicaTestCase(TestBase):
    """delete_xform_submissions_async against a lagging read replica"""

    def test_form_is_loaded_from_the_primary(self):
        """A count change the replica hasn't replayed doesn't hide the recount"""
        self._publish_transportation_form()
        self._make_submissions()
        restored, deleted = self.xform.instances.order_by("pk")[:2]
        Instance.objects.filter(pk=restored.pk).update(deleted_at=timezone.now())
        XForm.objects.filter(pk=self.xform.pk).update(num_of_submissions=3)

        with lagging_replica():
            Instance.objects.filter(pk=restored.pk).update(deleted_at=None)
            XForm.objects.filter(pk=self.xform.pk).update(num_of_submissions=4)
            self.assertEqual(XForm.objects.get(pk=self.xform.pk).num_of_submissions, 3)

            delete_xform_submissions_async.delay(
                self.xform.pk, self.user.pk, [deleted.pk]
            )

        self.xform.refresh_from_db()
        self.assertEqual(self.xform.num_of_submissions, 3)


@patch("onadata.apps.api.tasks.delete_xform_submissions")
class DeleteXFormSubmissionsAsyncTestCase(TestBase):
    """Tests for delete_xform_submissions_async"""

    def setUp(self):
        super().setUp()

        self._publish_transportation_form()

    def test_delete(self, mock_delete):
        """Submissions are deleted"""
        delete_xform_submissions_async.delay(self.xform.pk, self.user.pk, [1, 2], False)
        mock_delete.assert_called_once_with(self.xform, self.user, [1, 2], False)

    @patch("onadata.apps.api.tasks.delete_xform_submissions_async.retry")
    def test_retry_exceptions(self, mock_retry, mock_delete):
        """We retry calls for exceptions"""
        test_cases = [
            (DatabaseError, "DatabaseError"),
            (ConnectionError, "ConnectionError"),
            (OperationalError, "OperationalError"),
        ]

        for exception_class, exception_name in test_cases:
            with self.subTest(exception=exception_name):
                mock_delete.side_effect = exception_class
                delete_xform_submissions_async.delay(self.xform.pk, self.user.pk)

                self.assertTrue(mock_retry.called)

                _, kwargs = mock_retry.call_args_list[0]

                self.assertTrue(isinstance(kwargs["exc"], exception_class))

                mock_retry.reset_mock()
                mock_delete.reset_mock()

    @patch("onadata.apps.api.tasks.logger.exception")
    def test_xform_id_invalid(self, mock_logger, mock_delete):
        """Invalid xform_id is handled"""
        delete_xform_submissions_async.delay(sys.maxsize, self.user.pk)
        self.assertFalse(mock_delete.called)
        mock_logger.assert_called_once()

    @patch("onadata.apps.api.tasks.logger.exception")
    def test_user_id_invalid(self, mock_logger, mock_delete):
        """Invalid user_id is handled"""
        delete_xform_submissions_async.delay(self.xform.pk, sys.maxsize)
        self.assertFalse(mock_delete.called)
        mock_logger.assert_called_once()

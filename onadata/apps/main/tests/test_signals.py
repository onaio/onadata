"""Tests for onadata.apps.main.signals module"""

from datetime import datetime, timezone
from unittest.mock import Mock, patch

from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext

from onadata.apps.logger.models import Project, ProjectInvitation
from onadata.apps.main.tests.test_base import TestBase
from onadata.libs.permissions import EditorRole, ManagerRole
from onadata.libs.test_utils.stepup import project_shares_lock
from onadata.libs.utils.user_auth import get_user_default_project

User = get_user_model()


class AcceptProjectInvitationTestCase(TestBase):
    """Tests for accept_project_inviation"""

    def setUp(self):
        super().setUp()
        self.project = get_user_default_project(self.user)
        self.invitation = ProjectInvitation.objects.create(
            email="mike@example.com",
            project=self.project,
            role="editor",
        )
        self.mocked_now = datetime(2023, 6, 21, 14, 29, 0, tzinfo=timezone.utc)

    def test_accept_invitation(self):
        """Accept invitation works"""
        john_invitation = ProjectInvitation.objects.create(
            email="johndoe@example.com",
            project=self.project,
            role="manager",
        )
        project = Project.objects.create(
            name="Project 2",
            created_by=self.user,
            organization=self.user,
        )
        mike_invitation = ProjectInvitation.objects.create(
            email="mike@example.com",
            project=project,
            role="manager",
        )

        with patch("django.utils.timezone.now", Mock(return_value=self.mocked_now)):
            mike = User.objects.create(username="mike", email="mike@example.com")
            self.invitation.refresh_from_db()
            self.assertEqual(self.invitation.status, ProjectInvitation.Status.ACCEPTED)
            self.assertEqual(self.invitation.accepted_at, self.mocked_now)
            self.assertEqual(self.invitation.accepted_by, mike)
            self.assertTrue(EditorRole.user_has_role(mike, self.project))
            # other invitations are not touched
            john_invitation.refresh_from_db()
            self.assertEqual(john_invitation.status, ProjectInvitation.Status.PENDING)
            # other projects are shared
            mike_invitation.refresh_from_db()
            self.assertEqual(mike_invitation.status, ProjectInvitation.Status.ACCEPTED)
            self.assertEqual(mike_invitation.accepted_at, self.mocked_now)
            self.assertEqual(mike_invitation.accepted_by, mike)
            self.assertTrue(ManagerRole.user_has_role(mike, project))

    def test_the_share_locks_follow_the_project_order(self):
        """Two registrations that take the share locks in opposite orders can
        deadlock. Depends on the ``order_by`` in ``accept_project_invitation``."""
        later = Project.objects.create(
            name="Project 2", created_by=self.user, organization=self.user
        )
        self.invitation.delete()
        for project in (later, self.project):
            ProjectInvitation.objects.create(
                email="mike@example.com", project=project, role="editor"
            )
        self.assertLess(self.project.pk, later.pk)

        with CaptureQueriesContext(connection) as queries:
            User.objects.create(username="mike", email="mike@example.com")

        first = project_shares_lock(queries, self.project.pk)
        second = project_shares_lock(queries, later.pk)
        self.assertIsNotNone(first)
        self.assertIsNotNone(second)
        self.assertLess(first, second)

    def test_only_pending_accepted(self):
        """Only pending invitations are accepted"""
        self.invitation.status = ProjectInvitation.Status.REVOKED
        self.invitation.save()

        with patch("django.utils.timezone.now", Mock(return_value=self.mocked_now)):
            mike = User.objects.create(username="mike", email="mike@example.com")
            self.invitation.refresh_from_db()
            self.assertEqual(self.invitation.status, ProjectInvitation.Status.REVOKED)
            self.assertIsNone(self.invitation.accepted_at)
            self.assertIsNone(self.invitation.accepted_by)
            self.assertFalse(EditorRole.user_has_role(mike, self.project))

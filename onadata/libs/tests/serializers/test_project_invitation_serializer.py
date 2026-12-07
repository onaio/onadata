"""
Tests for the ProjectInvitationSerializer module.
"""

from unittest.mock import patch

from django.test.utils import override_settings

from rest_framework import serializers
from rest_framework.test import APIRequestFactory

from onadata.apps.api.tests.viewsets.test_abstract_viewset import TestAbstractViewSet
from onadata.apps.logger.models import ProjectInvitation
from onadata.libs.serializers.project_invitation_serializer import (
    ProjectInvitationSerializer,
)


@override_settings(PROJECT_INVITATION_URL={"*": "https://example.com/register"})
@patch(
    "onadata.libs.serializers.project_invitation_serializer"
    ".send_project_invitation_email_async.delay"
)
class TestProjectInvitationSerializerSave(TestAbstractViewSet):
    """``save()`` refuses what ``check_can_save()`` refuses, for a caller
    that does not call it first."""

    def setUp(self):
        super().setUp()
        self._project_create()
        self.request = APIRequestFactory().post("/")
        self.request.user = self.user

    def _serializer(self, instance=None, **data):
        payload = {
            "email": "jane@example.com",
            "role": "editor",
            "project": self.project.pk,
            **data,
        }
        serializer = ProjectInvitationSerializer(
            instance, data=payload, context={"request": self.request}
        )
        self.assertTrue(serializer.is_valid(), serializer.errors)
        return serializer

    def test_save_refuses_a_duplicate_pending_invitation(self, _send):
        """The first invitation saves, the second one for the same email does
        not."""
        self._serializer().save()
        self.assertEqual(self.project.invitations.count(), 1)

        with self.assertRaises(serializers.ValidationError):
            self._serializer().save()

        self.assertEqual(self.project.invitations.count(), 1)

    def test_save_refuses_an_update_to_an_accepted_invitation(self, _send):
        """Only a pending invitation can be changed."""
        invitation = self.project.invitations.create(
            email="jane@example.com",
            role="editor",
            status=ProjectInvitation.Status.ACCEPTED,
        )

        with self.assertRaises(serializers.ValidationError):
            self._serializer(invitation, role="readonly").save()

        invitation.refresh_from_db()
        self.assertEqual(invitation.role, "editor")

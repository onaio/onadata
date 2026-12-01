# -*- coding: utf-8 -*-
"""
Tests that the project and team gates count the owner of each form that a
project write makes public, moves, or makes someone an owner or manager of.

A form can have an owner other than its project's. Here ``otherinc`` owns a
form in a project that ``denoinc`` owns, and only ``otherinc`` can require
two-factor. Each refusal has a matching test in which the same request goes
through because ``otherinc`` does not require the action.
"""

import json
from unittest.mock import patch

from onadata.apps.api.tests.viewsets.test_stepup_org_two_factor_team_wiring import (
    TeamWiringTestCase,
)
from onadata.apps.api.tests.viewsets.test_stepup_org_two_factor_wiring import _url
from onadata.apps.api.tests.viewsets.test_stepup_sharing_gates import gating
from onadata.apps.api.tools import add_user_to_team
from onadata.apps.api.viewsets.project_viewset import ProjectViewSet
from onadata.apps.logger.models import XForm
from onadata.libs.permissions import ManagerRole
from onadata.libs.stepup.policy import (
    GATE_INVITE_PROJECT_ADMIN,
    GATE_PUBLISH_DATA,
    GATE_SHARE_PROJECT_ADMIN,
    GATE_SHARE_TEAM_ADMIN,
    GATE_TRANSFER_PROJECT,
)


@gating(
    GATE_INVITE_PROJECT_ADMIN,
    GATE_PUBLISH_DATA,
    GATE_SHARE_PROJECT_ADMIN,
    GATE_SHARE_TEAM_ADMIN,
    GATE_TRANSFER_PROJECT,
)
class TestProjectFormOwners(TeamWiringTestCase):
    """``self.org_project`` holds a private form that ``otherinc`` owns.
    ``denoinc`` requires nothing, so only the form owner can refuse."""

    def setUp(self):
        super().setUp()
        self.other = self._other_org()
        self._publish_xls_form_to_project()
        self.assertEqual(self.xform.project, self.org_project)
        XForm.objects.filter(pk=self.xform.pk).update(user=self.other.user)
        self.xform.refresh_from_db()
        self.assert_org_owns(self.xform.user, self.other)
        self.assertFalse(self.xform.shared)
        self._require([])

    def _patch_project(self, data):
        view = ProjectViewSet.as_view({"patch": "partial_update"})
        request = self.factory.patch("/", data=data, **self.extra)
        return view(request, pk=self.org_project.pk)

    def _share_project(self):
        view = ProjectViewSet.as_view({"put": "share"})
        request = self.factory.put(
            "/", data={"username": "alice", "role": ManagerRole.name}, **self.extra
        )
        return view(request, pk=self.org_project.pk)

    def _share_with_team(self):
        add_user_to_team(self.team, self.alice)
        return self._team_post(
            self.team,
            "share",
            {"role": ManagerRole.name, "project": self.org_project.pk},
        )

    def _invite_a_manager(self):
        view = ProjectViewSet.as_view({"post": "invitations"})
        request = self.factory.post(
            "/",
            data=json.dumps({"email": "jane@example.com", "role": ManagerRole.name}),
            content_type="application/json",
            **self.extra,
        )
        with patch(
            "onadata.libs.serializers.project_invitation_serializer"
            ".send_project_invitation_email_async.delay"
        ):
            return view(request, pk=self.org_project.pk)

    def _third_org(self):
        home = self.organization
        self._org_create({"org": "thirdinc"})
        third, self.organization = self.organization, home
        return third

    def _form_is_public(self):
        self.xform.refresh_from_db()
        return self.xform.shared and self.xform.shared_data

    def _alice_manages_the_form(self):
        return ManagerRole.user_has_role(self.alice, self.xform)

    def test_publishing_the_project_is_refused_when_the_form_owner_requires_it(
        self,
    ):
        self._require_of(self.other, [GATE_PUBLISH_DATA])

        self.assert_enrol_required(self._patch_project({"public": True}))
        self.assertFalse(self._form_is_public())

    def test_publishing_the_project_goes_through_when_not_required(self):
        self._require_of(self.other, [])

        response = self._patch_project({"public": True})

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(self._form_is_public())

    def test_a_transfer_is_refused_when_the_form_owner_requires_it(self):
        third = self._third_org()
        self._require_of(self.other, [GATE_TRANSFER_PROJECT])

        response = self._patch_project({"owner": _url("users", third.user.username)})

        self.assert_enrol_required(response)
        self.xform.refresh_from_db()
        self.assert_org_owns(self.xform.user, self.other)

    def test_a_transfer_goes_through_when_not_required(self):
        third = self._third_org()
        self._require_of(self.other, [])

        response = self._patch_project({"owner": _url("users", third.user.username)})

        self.assertEqual(response.status_code, 200, response.data)
        self.xform.refresh_from_db()
        self.assert_org_owns(self.xform.user, third)

    def test_sharing_the_project_is_refused_when_the_form_owner_requires_it(self):
        self._require_of(self.other, [GATE_SHARE_PROJECT_ADMIN])

        self.assert_enrol_required(self._share_project())
        self.assertFalse(self._alice_manages_the_form())

    def test_sharing_the_project_goes_through_when_not_required(self):
        self._require_of(self.other, [])

        self.assertEqual(self._share_project().status_code, 204)
        self.assertTrue(self._alice_manages_the_form())

    def test_a_role_held_only_through_a_team_still_counts_the_form_owner(self):
        """The share writes a direct grant, so a team role does not make the
        form's owner irrelevant."""
        self._require_of(self.other, [])
        self.assertEqual(self._share_with_team().status_code, 204)
        self.assertTrue(self._alice_manages_the_form())
        self._require_of(self.other, [GATE_SHARE_PROJECT_ADMIN])

        self.assert_enrol_required(self._share_project())

    def test_sharing_with_a_team_is_refused_when_the_form_owner_requires_it(self):
        self._require_of(self.other, [GATE_SHARE_TEAM_ADMIN])

        self.assert_enrol_required(self._share_with_team())
        self.assertFalse(self._alice_manages_the_form())

    def test_sharing_with_a_team_goes_through_when_not_required(self):
        self._require_of(self.other, [])

        self.assertEqual(self._share_with_team().status_code, 204)
        self.assertTrue(self._alice_manages_the_form())

    def test_inviting_a_manager_is_refused_when_the_form_owner_requires_it(self):
        self._require_of(self.other, [GATE_INVITE_PROJECT_ADMIN])

        self.assert_enrol_required(self._invite_a_manager())
        self.assertFalse(self.org_project.invitations.exists())

    def test_inviting_a_manager_goes_through_when_not_required(self):
        self._require_of(self.other, [])

        response = self._invite_a_manager()

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.org_project.invitations.get().role, ManagerRole.name)

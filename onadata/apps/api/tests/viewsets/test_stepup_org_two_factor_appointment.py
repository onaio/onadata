# -*- coding: utf-8 -*-
"""
Tests that an owner with no second factor cannot make another account an
owner or manager of what an organisation owns, whatever the organisation
requires. That account could pass every gate with its own factor.

Every refusal runs under ``skip_gate``, so the organisation's requirement is
the only reason for it. Each refusal has a matching test in which the same
request goes through because the organisation requires nothing.
"""

from django_otp.plugins.otp_totp.models import TOTPDevice

from onadata.apps.api.tests.viewsets.test_stepup_org_two_factor_wiring import (
    OrgWiringTestCase,
)
from onadata.apps.api.viewsets.organization_profile_viewset import (
    OrganizationProfileViewSet,
)
from onadata.apps.api.viewsets.project_viewset import ProjectViewSet
from onadata.libs.permissions import OwnerRole
from onadata.libs.stepup.policy import (
    GATE_GRANT_ORG_ADMIN,
    GATE_PUBLISH_DATA,
    GATE_SHARE_PROJECT_ADMIN,
)
from onadata.libs.test_utils.stepup import gating


@gating(GATE_PUBLISH_DATA, GATE_GRANT_ORG_ADMIN, GATE_SHARE_PROJECT_ADMIN)
class TestAppointingAnAdmin(OrgWiringTestCase):
    """``denoinc`` requires only ``publish-data``. ``self.user`` owns it and
    has no factor. ``alice`` is not a member."""

    def setUp(self):
        super().setUp()
        self.assertFalse(TOTPDevice.objects.filter(user=self.user).exists())
        self.alice = self._create_user("alice", "alice", create_profile=True)
        self.assertFalse(self.organization.is_organization_owner(self.alice))
        self.assertFalse(OwnerRole.user_has_role(self.alice, self.org_project))
        self._require([GATE_PUBLISH_DATA])

    def _add_owner(self):
        view = OrganizationProfileViewSet.as_view({"post": "members"})
        request = self.factory.post(
            "/",
            data={"username": "alice", "role": OwnerRole.name},
            format="json",
            **self.extra,
        )
        return view(request, user=self.organization.user.username)

    def _share_project_as_owner(self):
        view = ProjectViewSet.as_view({"put": "share"})
        request = self.factory.put(
            "/", data={"username": "alice", "role": OwnerRole.name}, **self.extra
        )
        return view(request, pk=self.org_project.pk)

    def test_adding_an_owner_is_refused_when_the_org_requires_anything(self):
        """``alice`` does not become an owner of ``denoinc``."""
        self.assert_enrol_required(self._add_owner())
        self.assertFalse(self.organization.is_organization_owner(self.alice))

    def test_adding_an_owner_goes_through_when_not_required(self):
        """The same appointment, once the organisation requires nothing."""
        self._require([])

        response = self._add_owner()

        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(self.organization.is_organization_owner(self.alice))

    def test_sharing_a_project_as_owner_is_refused_when_the_org_requires_anything(
        self,
    ):
        """``alice`` gets no role on the organisation's project."""
        self.assert_enrol_required(self._share_project_as_owner())
        self.assertFalse(OwnerRole.user_has_role(self.alice, self.org_project))

    def test_sharing_a_project_as_owner_goes_through_when_not_required(self):
        """The same share, once the organisation requires nothing."""
        self._require([])

        response = self._share_project_as_owner()

        self.assertEqual(response.status_code, 204, response.data)
        self.assertTrue(OwnerRole.user_has_role(self.alice, self.org_project))

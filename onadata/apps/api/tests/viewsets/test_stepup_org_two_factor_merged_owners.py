# -*- coding: utf-8 -*-
"""
Tests that a gate on a merged dataset counts the owners of its source forms.
The merged dataset serves their submissions, and a webhook on it is copied to
each of them.

Every refusal runs under ``skip_gate``, so the organisation's requirement is
the only reason for it. Each refusal has a matching test in which the same
request goes through because the organisation requires nothing.
"""

from guardian.shortcuts import get_perms

from onadata.apps.api.tests.viewsets.test_merged_xform_viewset import MD
from onadata.apps.api.tests.viewsets.test_stepup_org_two_factor_team_wiring import (
    TeamWiringTestCase,
)
from onadata.apps.api.tests.viewsets.test_stepup_org_two_factor_wiring import (
    SERVICE_URL,
    OrgWiringTestCase,
)
from onadata.apps.api.viewsets.xform_viewset import XFormViewSet
from onadata.apps.logger.models import MergedXForm, XForm
from onadata.apps.restservice.models import RestService
from onadata.apps.restservice.viewsets.restservices_viewset import RestServicesViewSet
from onadata.libs.permissions import ManagerRole
from onadata.libs.serializers.merged_xform_serializer import MergedXFormSerializer
from onadata.libs.stepup.policy import (
    GATE_CHANGE_WEBHOOK,
    GATE_PUBLISH_DATA,
    GATE_SHARE_TEAM_ADMIN,
)
from onadata.libs.test_utils.stepup import gating
from onadata.libs.utils.user_auth import get_user_default_project


class MergedDatasetTestCase(OrgWiringTestCase):
    """A private merged dataset in a personal project of ``self.user`` reads
    two of their forms. ``denoinc`` owns the project of one of them, and
    nothing else the merged dataset touches."""

    def setUp(self):
        super().setUp()
        own = get_user_default_project(self.user)
        self.assertEqual(own.organization, self.user)
        sources = [
            self._publish_markdown(MD, self.user, project=own, id_string=name)
            for name in ("a", "b")
        ]
        XForm.objects.filter(pk=sources[1].pk).update(project=self.org_project)
        self.merged = self._merge(own, sources)
        self.assertEqual(self.merged.user, self.user)
        self.assertEqual(self.merged.project, own)
        self.assertFalse(self.merged.shared_data)
        org_source = XForm.objects.get(pk=sources[1].pk)
        self.assertEqual(org_source.user, self.user)
        self.assert_org_owns(org_source.project.organization)
        self.assertFalse(RestService.objects.exists())

    def _merge(self, project, xforms):
        request = self.factory.post("/")
        request.user = self.user
        data = {
            "xforms": [
                f"http://testserver/api/v1/forms/{xform.pk}" for xform in xforms
            ],
            "name": "Merged Dataset",
            "project": f"http://testserver/api/v1/projects/{project.pk}",
        }
        serializer = MergedXFormSerializer(data=data, context={"request": request})
        self.assertTrue(serializer.is_valid(), serializer.errors)
        return MergedXForm.objects.get(pk=serializer.save().pk)


@gating(GATE_CHANGE_WEBHOOK, GATE_PUBLISH_DATA)
class TestMergedDatasetSourceOwners(MergedDatasetTestCase):
    def _add_webhook(self):
        view = RestServicesViewSet.as_view({"post": "create"})
        data = {
            "name": "generic_json",
            "service_url": SERVICE_URL,
            "xform": self.merged.pk,
        }
        request = self.factory.post("/", data=data, format="json", **self.extra)
        return view(request)

    def _share_data(self):
        view = XFormViewSet.as_view({"patch": "partial_update"})
        request = self.factory.patch("/", data={"public_data": True}, **self.extra)
        return view(request, pk=self.merged.pk)

    def _data_is_shared(self):
        return XForm.objects.get(pk=self.merged.pk).shared_data

    def test_a_webhook_is_refused_when_a_source_org_requires_it(self):
        """No webhook is added to the merged dataset or its sources."""
        self._require([GATE_CHANGE_WEBHOOK])

        self.assert_enrol_required(self._add_webhook())
        self.assertFalse(RestService.objects.exists())

    def test_a_webhook_goes_through_when_not_required(self):
        """The same webhook, once the organisation requires nothing."""
        self._require([])

        response = self._add_webhook()

        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(RestService.objects.filter(xform=self.merged.pk).exists())

    def test_sharing_the_data_is_refused_when_a_source_org_requires_it(self):
        """The merged dataset's data stays private."""
        self._require([GATE_PUBLISH_DATA])

        self.assert_enrol_required(self._share_data())
        self.assertFalse(self._data_is_shared())

    def test_sharing_the_data_goes_through_when_not_required(self):
        """The same change, once the organisation requires nothing."""
        self._require([])

        response = self._share_data()

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(self._data_is_shared())


@gating(GATE_SHARE_TEAM_ADMIN)
class TestMergedDatasetTeamOwners(MergedDatasetTestCase, TeamWiringTestCase):
    """``self.merge_team`` belongs to ``otherinc``, which requires nothing.
    So only ``denoinc``, through the source form, can refuse."""

    def setUp(self):
        super().setUp()
        other = self._other_org()
        self._require_of(other, [])
        self.merge_team = self._create_team(other, "mergeteam")
        self.merged_form = XForm.objects.get(pk=self.merged.pk)

    def _team_manages_the_merged_dataset(self):
        return ManagerRole.has_role(
            get_perms(self.merge_team, self.merged_form), self.merged_form
        )

    def _share(self):
        return self._team_post(
            self.merge_team,
            "share",
            {"role": ManagerRole.name, "project": self.merged.project_id},
        )

    def assert_denoinc_requires_it(self, response):
        self.assert_enrol_required(response)
        self.assertEqual(response.data["organization"], "denoinc")

    def test_a_team_share_is_refused_when_a_source_org_requires_anything(self):
        """The team would manage the merged dataset."""
        self._require([GATE_PUBLISH_DATA])

        self.assert_denoinc_requires_it(self._share())
        self.assertFalse(self._team_manages_the_merged_dataset())

    def test_a_team_share_goes_through_when_not_required(self):
        """The same share, once the organisation requires nothing."""
        self._require([])

        self.assertEqual(self._share().status_code, 204)
        self.assertTrue(self._team_manages_the_merged_dataset())

    def _team_manages_it_already(self):
        ManagerRole.add(self.merge_team, self.merged_form)
        self.assertTrue(self._team_manages_the_merged_dataset())
        self.assertFalse(self._in_team(self.merge_team))

    def test_joining_the_team_is_refused_when_a_source_org_requires_anything(self):
        """The new member would manage the merged dataset."""
        self._team_manages_it_already()
        self._require([GATE_PUBLISH_DATA])

        self.assert_denoinc_requires_it(self._join(self.merge_team))
        self.assertFalse(self._in_team(self.merge_team))

    def test_joining_the_team_goes_through_when_not_required(self):
        """The same join, once the organisation requires nothing."""
        self._team_manages_it_already()
        self._require([])

        self.assertEqual(self._join(self.merge_team).status_code, 201)
        self.assertTrue(self._in_team(self.merge_team))

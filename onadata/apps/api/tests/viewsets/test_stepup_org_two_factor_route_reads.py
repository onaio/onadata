# -*- coding: utf-8 -*-
"""
Tests that the project share, invitation, merge and webhook page routes count
the owners that the primary shows.

In each test, ``dave`` takes over a project on the primary while the replica
still shows ``bob`` as its owner. ``bob`` has a factor and sends no grant.
"""

from unittest.mock import patch

from django.urls import reverse

from multidb.pinning import use_master

from onadata.apps.api.tests.viewsets.test_merged_xform_viewset import MD
from onadata.apps.api.tests.viewsets.test_stepup_org_two_factor_wiring import (
    SERVICE_URL,
    _url,
)
from onadata.apps.api.tests.viewsets.test_stepup_primary_reads import (
    PrimaryReadTestCase,
)
from onadata.apps.api.viewsets.merged_xform_viewset import (
    MergedXFormViewSet,
    _source_owners,
)
from onadata.apps.api.viewsets.project_viewset import ProjectViewSet
from onadata.apps.logger.models import MergedXForm, Project, XForm
from onadata.apps.restservice.models import RestService
from onadata.apps.restservice.views import add_service
from onadata.libs.permissions import ManagerRole
from onadata.libs.stepup.owners import project_owners
from onadata.libs.stepup.pages import refuse_page_action
from onadata.libs.stepup.policy import (
    GATE_CHANGE_WEBHOOK,
    GATE_INVITE_PROJECT_ADMIN,
    GATE_SHARE_PROJECT_ADMIN,
    GATE_TRANSFER_PROJECT,
)
from onadata.libs.test_utils.lagging_replica import lagging_replica
from onadata.libs.test_utils.stepup import gating

PROJECT_VIEWSET = "onadata.apps.api.viewsets.project_viewset"


@gating(
    GATE_CHANGE_WEBHOOK,
    GATE_INVITE_PROJECT_ADMIN,
    GATE_SHARE_PROJECT_ADMIN,
    GATE_TRANSFER_PROJECT,
)
class TestProjectRoutesReadThePrimary(PrimaryReadTestCase):
    """Each check must count ``dave``, the owner the primary shows."""

    def setUp(self):
        super().setUp()
        self._publish_transportation_form()
        self.dave = self._create_user("dave", "dave")

    def _transfer_to_dave(self, project):
        """Inside ``lagging_replica``: give ``project`` to ``dave`` on the
        primary only."""
        Project.objects.filter(pk=project.pk).update(organization=self.dave)
        self.assertEqual(
            Project.objects.get(pk=project.pk).organization_id, self.user.pk
        )
        with use_master:
            self.assertEqual(
                Project.objects.get(pk=project.pk).organization_id, self.dave.pk
            )

    def assert_counts_dave(self, owners):
        """``owners`` wraps ``project_owners``, and its last call was for the
        project that ``dave`` now owns."""
        project = owners.call_args.args[0]
        self.assertEqual(project.pk, self.xform.project_id)
        self.assertEqual(project.organization_id, self.dave.pk)
        self.assertIn(self.dave.pk, set(project_owners(project)))

    def test_a_project_share_counts_the_account_it_has_moved_to(self):
        """Depends on the read of the project in
        ``ProjectViewSet._share_admin_refusal``."""
        view = ProjectViewSet.as_view({"put": "share"})
        request = self.factory.put(
            "/",
            data={"username": "alice", "role": ManagerRole.name},
            HTTP_AUTHORIZATION=f"Token {self.user.auth_token}",
        )

        with lagging_replica():
            self._transfer_to_dave(self.xform.project)
            with patch(
                f"{PROJECT_VIEWSET}.project_owners", wraps=project_owners
            ) as owners:
                response = view(request, pk=self.xform.project_id)

        self.assert_challenged(response, GATE_SHARE_PROJECT_ADMIN)
        self.assert_counts_dave(owners)

    def test_an_invitation_counts_the_account_the_project_has_moved_to(self):
        """Depends on the read of the project in
        ``ProjectViewSet._invite_admin_refusal``."""
        with lagging_replica():
            self._transfer_to_dave(self.xform.project)
            with patch(
                f"{PROJECT_VIEWSET}.project_owners", wraps=project_owners
            ) as owners:
                response = self._send(
                    ProjectViewSet,
                    "post",
                    "invitations",
                    {"email": "jane@example.com", "role": ManagerRole.name},
                    pk=self.xform.project_id,
                )

        self.assert_challenged(response, GATE_INVITE_PROJECT_ADMIN)
        self.assert_counts_dave(owners)

    def test_a_merge_counts_the_account_its_project_has_moved_to(self):
        """A merge hands the sources of ``bob`` to the account of the project.
        Depends on the validation in the gated section of ``gated_create``,
        which reads the project there."""
        project = self.xform.project
        sources = [
            self._publish_markdown(MD, self.user, project=project, id_string=name)
            for name in ("a", "b")
        ]
        data = {
            "xforms": [_url("forms", xform.pk) for xform in sources],
            "name": "Merged Dataset",
            "project": _url("projects", project.pk),
        }

        with lagging_replica():
            self._transfer_to_dave(project)
            with patch(
                "onadata.apps.api.viewsets.merged_xform_viewset._source_owners",
                wraps=_source_owners,
            ) as owners:
                response = self._send(MergedXFormViewSet, "post", "create", data)

        self.assert_challenged(response, GATE_TRANSFER_PROJECT)
        self.assertFalse(MergedXForm.objects.exists())
        merge_project, merged_sources = owners.call_args_list[0].args
        self.assertEqual(merge_project.organization_id, self.dave.pk)
        self.assertIn(self.dave.pk, set(_source_owners(merge_project, merged_sources)))

    def test_the_webhook_page_counts_the_project_a_form_has_moved_to(self):
        """Depends on the read of the form in ``_primary_form_owners``."""
        target = Project.objects.create(
            name="target", organization=self.dave, created_by=self.dave
        )
        url = reverse(
            add_service,
            kwargs={"username": self.user.username, "id_string": self.xform.id_string},
        )
        counted = set()

        def counting_refusal(request, action, owners=()):
            owners = list(owners)
            counted.update(owners)
            return refuse_page_action(request, action, owners=owners)

        with lagging_replica():
            XForm.objects.filter(pk=self.xform.pk).update(project=target)
            self.assertNotEqual(
                XForm.objects.get(pk=self.xform.pk).project_id, target.pk
            )
            with use_master:
                self.assertEqual(
                    XForm.objects.get(pk=self.xform.pk).project_id, target.pk
                )
            with patch(
                "onadata.apps.restservice.views.refuse_page_action",
                side_effect=counting_refusal,
            ) as refusal:
                response = self.client.post(
                    url, {"service_name": "generic_json", "service_url": SERVICE_URL}
                )

        self.assertEqual(response.status_code, 403)
        self.assertFalse(RestService.objects.exists())
        self.assertEqual(refusal.call_args.args[1], GATE_CHANGE_WEBHOOK)
        self.assertIn(self.dave.pk, counted)

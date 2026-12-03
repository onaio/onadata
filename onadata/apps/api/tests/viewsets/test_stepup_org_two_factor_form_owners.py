# -*- coding: utf-8 -*-
"""
Tests that the project and team gates count the owner of each form that a
project write makes public, moves, or makes someone an owner or manager of.

A form can have an owner other than its project's. Here ``otherinc`` owns a
form in a project that ``denoinc`` owns, or a form that a dataview in such a
project reads, and only ``otherinc`` can require two-factor. Each refusal has
a matching test in which the same request goes through because ``otherinc``
does not require the action.
"""

import json
from unittest.mock import patch

from guardian.shortcuts import get_perms
from multidb.pinning import use_master

from onadata.apps.api.models import Team
from onadata.apps.api.tests.viewsets.test_merged_xform_viewset import MD
from onadata.apps.api.tests.viewsets.test_stepup_org_two_factor_team_wiring import (
    TeamWiringTestCase,
)
from onadata.apps.api.tests.viewsets.test_stepup_org_two_factor_wiring import (
    TUTORIAL,
    OrgWiringTestCase,
    _url,
)
from onadata.apps.api.tests.viewsets.test_stepup_primary_reads import (
    PrimaryReadTestCase,
)
from onadata.apps.api.tools import add_user_to_team
from onadata.apps.api.viewsets.merged_xform_viewset import (
    MergedXFormViewSet,
    _source_owners,
)
from onadata.apps.api.viewsets.project_viewset import ProjectViewSet, _publish_owners
from onadata.apps.api.viewsets.team_viewset import TeamViewSet, _share_owners
from onadata.apps.api.viewsets.xform_viewset import XFormViewSet
from onadata.apps.logger.models import DataView, MergedXForm, Project, XForm
from onadata.apps.main.models import MetaData
from onadata.apps.main.tests.test_base import TestBase
from onadata.libs.permissions import EditorRole, ManagerRole, get_role
from onadata.libs.stepup.owners import form_owners
from onadata.libs.stepup.policy import (
    GATE_INVITE_PROJECT_ADMIN,
    GATE_PUBLISH_DATA,
    GATE_SHARE_FORM_ADMIN,
    GATE_SHARE_PROJECT_ADMIN,
    GATE_SHARE_TEAM_ADMIN,
    GATE_TRANSFER_PROJECT,
)
from onadata.libs.stepup.sharing import reapplying_appoints_admins
from onadata.libs.test_utils.lagging_replica import lagging_replica
from onadata.libs.test_utils.stepup import (
    EDITOR_BECOMES_OWNER,
    gating,
)
from onadata.libs.utils.common_tags import XFORM_META_PERMS

TEAM_VIEWSET = "onadata.apps.api.viewsets.team_viewset"
XFORM_VIEWSET = "onadata.apps.api.viewsets.xform_viewset"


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
        """Publishing the project is refused when the form owner requires it."""
        self._require_of(self.other, [GATE_PUBLISH_DATA])

        self.assert_enrol_required(self._patch_project({"public": True}))
        self.assertFalse(self._form_is_public())

    def test_publishing_the_project_goes_through_when_not_required(self):
        """Publishing the project goes through when not required."""
        self._require_of(self.other, [])

        response = self._patch_project({"public": True})

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(self._form_is_public())

    def test_a_transfer_is_refused_when_the_form_owner_requires_it(self):
        """A transfer is refused when the form owner requires it."""
        third = self._third_org()
        self._require_of(self.other, [GATE_TRANSFER_PROJECT])

        response = self._patch_project({"owner": _url("users", third.user.username)})

        self.assert_enrol_required(response)
        self.xform.refresh_from_db()
        self.assert_org_owns(self.xform.user, self.other)

    def test_a_transfer_goes_through_when_not_required(self):
        """A transfer goes through when not required."""
        third = self._third_org()
        self._require_of(self.other, [])

        response = self._patch_project({"owner": _url("users", third.user.username)})

        self.assertEqual(response.status_code, 200, response.data)
        self.xform.refresh_from_db()
        self.assert_org_owns(self.xform.user, third)

    def test_sharing_the_project_is_refused_when_the_form_owner_requires_it(self):
        """Sharing the project is refused when the form owner requires it."""
        self._require_of(self.other, [GATE_SHARE_PROJECT_ADMIN])

        self.assert_enrol_required(self._share_project())
        self.assertFalse(self._alice_manages_the_form())

    def test_sharing_the_project_goes_through_when_not_required(self):
        """Sharing the project goes through when not required."""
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
        """Sharing with a team is refused when the form owner requires it."""
        self._require_of(self.other, [GATE_SHARE_TEAM_ADMIN])

        self.assert_enrol_required(self._share_with_team())
        self.assertFalse(self._alice_manages_the_form())

    def test_sharing_with_a_team_goes_through_when_not_required(self):
        """Sharing with a team goes through when not required."""
        self._require_of(self.other, [])

        self.assertEqual(self._share_with_team().status_code, 204)
        self.assertTrue(self._alice_manages_the_form())

    def _team_manages(self, obj):
        return ManagerRole.has_role(get_perms(self.team, obj), obj)

    def _team_manages_the_form_only(self):
        ManagerRole.add(self.team, self.xform)
        self.assertTrue(self._team_manages(self.xform))
        self.assertFalse(self._team_manages(self.org_project))

    def test_a_team_share_ignores_a_form_the_team_manages_already(self):
        """The share gives the team a new role on the project only."""
        self._team_manages_the_form_only()
        self.assertFalse(reapplying_appoints_admins((self.xform,)))
        self._require_of(self.other, [GATE_SHARE_TEAM_ADMIN])

        self.assertEqual(self._share_with_team().status_code, 204)
        self.assertTrue(self._team_manages(self.org_project))

    def test_a_team_share_counts_that_form_when_its_meta_perms_promote_a_user(
        self,
    ):
        """A team share counts that form when its meta permissions promote a user."""
        self._team_manages_the_form_only()
        carol = self._create_user("carol", "carol", create_profile=True)
        EditorRole.add(carol, self.xform)
        self.assertNotEqual(carol, self.user)
        self.assertEqual(
            get_role(get_perms(carol, self.xform), self.xform), EditorRole.name
        )
        MetaData.xform_meta_permission(self.xform, data_value=EDITOR_BECOMES_OWNER)
        self.assertTrue(reapplying_appoints_admins((self.xform,)))
        self._require_of(self.other, [GATE_SHARE_TEAM_ADMIN])

        self.assert_enrol_required(self._share_with_team())
        self.assertFalse(self._team_manages(self.org_project))

    def test_inviting_a_manager_is_refused_when_the_form_owner_requires_it(self):
        """Inviting a manager is refused when the form owner requires it."""
        self._require_of(self.other, [GATE_INVITE_PROJECT_ADMIN])

        self.assert_enrol_required(self._invite_a_manager())
        self.assertFalse(self.org_project.invitations.exists())

    def test_inviting_a_manager_goes_through_when_not_required(self):
        """Inviting a manager goes through when not required."""
        self._require_of(self.other, [])

        response = self._invite_a_manager()

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self.org_project.invitations.get().role, ManagerRole.name)


class DataViewOwnersTestCase(OrgWiringTestCase):
    """A dataview in ``self.org_project`` reads a private form in a project
    that ``otherinc`` owns. Anyone can read a dataview in a public project.
    ``denoinc`` requires nothing, so only ``otherinc`` can refuse."""

    def setUp(self):
        super().setUp()
        self.other = self._other_org()
        self._project_create(
            {"name": "other project", "owner": _url("users", self.other.user.username)}
        )
        self._publish_xls_form_to_project(xlsform_path=TUTORIAL)
        self.assert_org_owns(self.xform.user, self.other)
        self.assert_org_owns(self.xform.project.organization, self.other)
        self.assertFalse(self.xform.shared_data)
        DataView.objects.create(
            name="filtered",
            xform=self.xform,
            project=self.org_project,
            columns=["name"],
        )
        self.assertFalse(self.org_project.shared)
        self.assertFalse(self.org_project.xform_set.exists())
        self._require([])

    def _patch(self, data):
        view = ProjectViewSet.as_view({"patch": "partial_update"})
        request = self.factory.patch("/", data=data, **self.extra)
        return view(request, pk=self.org_project.pk)

    def _make_public(self):
        return self._patch({"public": True})

    def _project_is_public(self):
        self.org_project.refresh_from_db()
        return self.org_project.shared


@gating(GATE_PUBLISH_DATA)
class TestPublicProjectDataViewOwners(DataViewOwnersTestCase):
    """Making the project public publishes the dataview's rows."""

    def test_publishing_is_refused_when_the_source_org_requires_it(self):
        """Publishing is refused when the source org requires it."""
        self._require_of(self.other, [GATE_PUBLISH_DATA])

        self.assert_enrol_required(self._make_public())
        self.assertFalse(self._project_is_public())

    def test_publishing_goes_through_when_the_source_org_does_not(self):
        """Publishing goes through when the source org does not."""
        self._require_of(self.other, [])

        response = self._make_public()

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(self._project_is_public())

    def test_the_source_projects_org_counts_for_a_form_it_does_not_own(self):
        """The source project's org counts for a form it does not own."""
        XForm.objects.filter(pk=self.xform.pk).update(user=self.user)
        self._require_of(self.other, [GATE_PUBLISH_DATA])

        self.assert_enrol_required(self._make_public())
        self.assertFalse(self._project_is_public())

    def test_a_dataview_over_public_data_does_not_count_its_source(self):
        """A dataview over public data does not count its source."""
        XForm.objects.filter(pk=self.xform.pk).update(shared_data=True)
        self._require_of(self.other, [GATE_PUBLISH_DATA])

        response = self._make_public()

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(self._project_is_public())


@gating(GATE_TRANSFER_PROJECT)
class TestTransferDataViewOwners(DataViewOwnersTestCase):
    """The dataview goes with the project, and keeps reading ``otherinc``'s
    form. The new owner's project permissions let its readers read the
    dataview, so ``otherinc`` counts for the transfer."""

    def _transfer_and_publish(self):
        return self._patch({"owner": _url("users", self.user.username), "public": True})

    def test_the_source_org_counts_for_a_transfer(self):
        """``otherinc`` requiring the transfer refuses it."""
        self._require_of(self.other, [GATE_TRANSFER_PROJECT])

        self.assert_enrol_required(self._transfer_and_publish())
        self.org_project.refresh_from_db()
        self.assert_org_owns(self.org_project.organization)
        self.assertFalse(self.org_project.shared)
        self._require_of(self.other, [])
        response = self._transfer_and_publish()
        self.assertEqual(response.status_code, 200, response.data)
        self.org_project.refresh_from_db()
        self.assertEqual(self.org_project.organization, self.user)
        self.assertTrue(self.org_project.shared)

    def test_the_projects_org_still_counts_for_a_transfer(self):
        """``denoinc`` requiring the transfer refuses it."""
        self._require([GATE_TRANSFER_PROJECT])

        self.assert_enrol_required(self._transfer_and_publish())
        self.org_project.refresh_from_db()
        self.assert_org_owns(self.org_project.organization)
        self.assertFalse(self.org_project.shared)


class MergedSourcesTestCase(OrgWiringTestCase):
    """``self.sources`` are private forms of ``self.user`` in a project that
    ``otherinc`` owns. ``denoinc`` requires nothing, so only ``otherinc`` can
    refuse."""

    def setUp(self):
        super().setUp()
        self.other = self._other_org()
        self._project_create(
            {"name": "other project", "owner": _url("users", self.other.user.username)}
        )
        other_project = self.project
        self.sources = [
            self._publish_markdown(MD, self.user, project=other_project, id_string=name)
            for name in ("a", "b")
        ]
        for xform in self.sources:
            self.assert_org_owns(xform.project.organization, self.other)
            self.assertFalse(xform.shared_data)
        self._require([])
        self.assertFalse(self.org_project.shared)

    def _merge(self, project):
        view = MergedXFormViewSet.as_view({"post": "create"})
        data = {
            "xforms": [_url("forms", xform.pk) for xform in self.sources],
            "name": "Merged Dataset",
            "project": _url("projects", project.pk),
        }
        response = view(self.factory.post("/", data=data, **self.extra))
        self.assertEqual(response.status_code, 201, response.data)
        merged = MergedXForm.objects.get(pk=response.data["id"])
        self.assertFalse(merged.shared)
        return merged

    def _patch(self, data):
        view = ProjectViewSet.as_view({"patch": "partial_update"})
        request = self.factory.patch("/", data=data, **self.extra)
        return view(request, pk=self.org_project.pk)

    def _make_public(self):
        return self._patch({"public": True})

    def _project_is_public(self):
        self.org_project.refresh_from_db()
        return self.org_project.shared


@gating(GATE_PUBLISH_DATA)
class TestPublicProjectMergedDatasetOwners(MergedSourcesTestCase):
    """A private merged dataset in ``self.org_project`` reads the sources.
    Saving the project public makes the merged dataset public, and it serves
    the submissions of the sources."""

    def setUp(self):
        super().setUp()
        self.merged = self._merge(self.org_project)

    def _merged_is_public(self):
        self.merged.refresh_from_db()
        return self.merged.shared

    def test_publishing_is_refused_when_the_source_org_requires_it(self):
        """``otherinc`` owns the merged dataset's source project."""
        self._require_of(self.other, [GATE_PUBLISH_DATA])

        self.assert_enrol_required(self._make_public())
        self.assertFalse(self._merged_is_public())

    def test_publishing_goes_through_when_the_source_org_does_not(self):
        """The same save goes through once ``otherinc`` requires nothing."""
        self._require_of(self.other, [])

        response = self._make_public()

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(self._merged_is_public())


@gating(GATE_PUBLISH_DATA)
class TestPublicProjectDataViewOnMergedDatasetOwners(MergedSourcesTestCase):
    """A dataview in ``self.org_project`` reads a merged dataset in a personal
    project. The dataview reads the rows of the sources, so making
    ``self.org_project`` public publishes them."""

    def setUp(self):
        super().setUp()
        self._project_create({"name": "personal"})
        self.assertEqual(self.project.organization, self.user)
        merged = self._merge(self.project)
        DataView.objects.create(
            name="filtered", xform=merged, project=self.org_project, columns=["fruit"]
        )
        self.assertFalse(MergedXForm.objects.filter(project=self.org_project).exists())

    def test_publishing_is_refused_when_the_source_org_requires_it(self):
        """``otherinc`` owns only the project of each source."""
        self._require_of(self.other, [GATE_PUBLISH_DATA])

        self.assert_enrol_required(self._make_public())
        self.assertFalse(self._project_is_public())

    def test_publishing_goes_through_when_the_source_org_does_not(self):
        """The same save goes through once ``otherinc`` requires nothing."""
        self._require_of(self.other, [])

        response = self._make_public()

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(self._project_is_public())


@gating(GATE_TRANSFER_PROJECT)
class TestTransferMergedDatasetOwners(MergedSourcesTestCase):
    """A transfer moves the merged dataset in ``self.org_project`` and gives
    the new owner's readers its sources' submissions."""

    def setUp(self):
        super().setUp()
        self.merged = self._merge(self.org_project)

    def _transfer(self):
        return self._patch({"owner": _url("users", self.user.username)})

    def test_a_transfer_is_refused_when_the_source_org_requires_it(self):
        """``otherinc`` owns only the project of each source."""
        self._require_of(self.other, [GATE_TRANSFER_PROJECT])

        self.assert_enrol_required(self._transfer())
        self.org_project.refresh_from_db()
        self.assert_org_owns(self.org_project.organization)

    def test_a_transfer_goes_through_when_the_source_org_does_not(self):
        """The same transfer goes through once ``otherinc`` requires
        nothing."""
        self._require_of(self.other, [])

        response = self._transfer()

        self.assertEqual(response.status_code, 200, response.data)
        self.org_project.refresh_from_db()
        self.assertEqual(self.org_project.organization, self.user)


class TestPublishOwnersReadThePrimary(TestBase):
    """The project save makes its private forms public on the primary.
    ``TestBase`` is a TransactionTestCase, as ``lagging_replica`` needs."""

    def test_a_form_the_replica_sees_as_public_counts(self):
        """``carol`` owns a form in a project of ``self.user``."""
        self._publish_transportation_form()
        project = self.xform.project
        carol = self._create_user("carol", "carol")
        XForm.objects.filter(pk=self.xform.pk).update(user=carol, shared=True)
        self.assertNotEqual(project.organization, carol)

        with lagging_replica():
            XForm.objects.filter(pk=self.xform.pk).update(shared=False)
            self.assertTrue(XForm.objects.get(pk=self.xform.pk).shared)

            owners = set(_publish_owners(project))

        self.assertIn(carol.pk, owners)


class TestShareAndMergeOwnersReadThePrimary(TestBase):
    """``carol`` owns ``self.xform``. ``TestBase`` is a TransactionTestCase,
    as ``lagging_replica`` needs."""

    def setUp(self):
        super().setUp()
        self._publish_transportation_form()
        self.carol = self._create_user("carol", "carol")
        XForm.objects.filter(pk=self.xform.pk).update(user=self.carol)
        self.xform.refresh_from_db()
        self.assertNotEqual(self.xform.project.organization, self.carol)

    def _dreamteam(self):
        organization = self._create_organization("denoinc", "Dennis", self.user)
        # Creating a team grants its organisation's created_by permissions on it.
        organization.created_by = self.user
        organization.save(update_fields=["created_by"])
        return Team.objects.create(
            name="dreamteam", organization=organization.user, created_by=self.user
        )

    def _meta_perms(self):
        return list(
            self.xform.metadata_set.filter(data_type=XFORM_META_PERMS).values_list(
                "data_value", flat=True
            )
        )

    def test_a_team_share_counts_a_form_the_replica_sees_elsewhere(self):
        """The form has just moved into the shared project."""
        team = self._dreamteam()
        project = Project.objects.create(
            name="shared", organization=self.user, created_by=self.user
        )

        with lagging_replica():
            XForm.objects.filter(pk=self.xform.pk).update(project=project)
            self.assertFalse(project.xform_set.exists())

            owners = set(_share_owners(team, project, ManagerRole.name, True))

        self.assertIn(self.carol.pk, owners)

    def test_a_team_share_counts_a_form_whose_new_meta_perms_raise_an_editor(self):
        """The form's meta permissions have just made an editor an owner, so
        an editor share makes the team an owner of it."""
        team = self._dreamteam()

        with lagging_replica():
            MetaData.xform_meta_permission(self.xform, data_value=EDITOR_BECOMES_OWNER)
            self.assertNotIn(EDITOR_BECOMES_OWNER, self._meta_perms())
            with use_master:
                self.assertEqual(self._meta_perms(), [EDITOR_BECOMES_OWNER])

            owners = set(_share_owners(team, self.xform.project, EditorRole.name, True))

        self.assertIn(self.carol.pk, owners)

    def test_a_merge_counts_the_account_a_source_project_has_moved_to(self):
        """``dave`` takes over the project of the source form. The replica
        still sees it in its old account."""
        project = self.xform.project
        dave = self._create_user("dave", "dave")

        with lagging_replica():
            Project.objects.filter(pk=project.pk).update(organization=dave)
            self.assertEqual(
                Project.objects.get(pk=project.pk).organization_id, self.user.pk
            )

            owners = set(_source_owners(project, [self.xform]))

        self.assertIn(dave.pk, owners)


@gating(GATE_SHARE_FORM_ADMIN, GATE_SHARE_TEAM_ADMIN)
class TestShareRoutesReadThePrimary(PrimaryReadTestCase):
    """The replica still shows the old project or organisation, so each
    share must count the owners the primary shows."""

    def setUp(self):
        super().setUp()
        self._publish_transportation_form()
        self.dave = self._create_user("dave", "dave")

    def test_a_form_share_counts_the_project_a_form_has_moved_to(self):
        """Depends on the read of the form in ``XFormViewSet.share``."""
        target = Project.objects.create(
            name="target", organization=self.dave, created_by=self.dave
        )

        with lagging_replica():
            XForm.objects.filter(pk=self.xform.pk).update(project=target)
            self.assertNotEqual(
                XForm.objects.get(pk=self.xform.pk).project_id, target.pk
            )
            with patch(f"{XFORM_VIEWSET}.form_owners", wraps=form_owners) as owners:
                response = self._send(
                    XFormViewSet,
                    "post",
                    "share",
                    {"username": "alice", "role": ManagerRole.name},
                    pk=self.xform.pk,
                )

        self.assert_challenged(response, GATE_SHARE_FORM_ADMIN)
        shared_form = owners.call_args.args[0]
        self.assertEqual(shared_form.project_id, target.pk)
        self.assertIn(self.dave.pk, set(form_owners(shared_form)))

    def test_a_team_share_counts_the_organisation_a_team_has_moved_to(self):
        """Depends on the locked team in the check of ``TeamViewSet.share``."""
        organization = self._create_organization_of_bob()
        team = Team.objects.create(
            name="denoinc#dreamteam",
            organization=organization.user,
            created_by=self.user,
        )

        with lagging_replica():
            Team.objects.filter(pk=team.pk).update(organization=self.dave)
            self.assertNotEqual(
                Team.objects.get(pk=team.pk).organization_id, self.dave.pk
            )
            with patch(f"{TEAM_VIEWSET}._share_owners", wraps=_share_owners) as owners:
                response = self._send(
                    TeamViewSet,
                    "post",
                    "share",
                    {"project": self.xform.project_id, "role": ManagerRole.name},
                    pk=team.pk,
                )

        self.assert_challenged(response, GATE_SHARE_TEAM_ADMIN)
        self.assertEqual(owners.call_args.args[0].organization_id, self.dave.pk)

    def test_a_team_share_counts_the_account_a_project_has_moved_to(self):
        """Depends on the read of the project in
        ``TeamViewSet._share_admin_refusal``. Without it, the forms read
        through the project also take the old project as theirs."""
        organization = self._create_organization_of_bob()
        team = Team.objects.create(
            name="denoinc#dreamteam",
            organization=organization.user,
            created_by=self.user,
        )
        project = self.xform.project

        with lagging_replica():
            Project.objects.filter(pk=project.pk).update(organization=self.dave)
            self.assertEqual(
                Project.objects.get(pk=project.pk).organization_id, self.user.pk
            )
            with use_master:
                self.assertEqual(
                    Project.objects.get(pk=project.pk).organization_id, self.dave.pk
                )
            with patch(f"{TEAM_VIEWSET}._share_owners", wraps=_share_owners) as owners:
                response = self._send(
                    TeamViewSet,
                    "post",
                    "share",
                    {"project": project.pk, "role": ManagerRole.name},
                    pk=team.pk,
                )

        self.assert_challenged(response, GATE_SHARE_TEAM_ADMIN)
        self.assertEqual(owners.call_args.args[1].organization_id, self.dave.pk)
        self.assertIn(self.dave.pk, set(_share_owners(*owners.call_args.args)))

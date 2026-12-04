# -*- coding: utf-8 -*-
"""
Tests that each gate passes the accounts owning what it touches, so an
organisation requiring two-factor for an action refuses a user with no factor
there.

Every refusal runs under ``skip_gate``, so the organisation's requirement is
the only reason for it. Each refusal has a matching test in which the same
request goes through because the organisation does not require the action.
"""

import json
import os
import re
from types import SimpleNamespace

from django.conf import settings
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.urls import reverse

from onadata.apps.api.models.organization_profile import OrganizationProfile
from onadata.apps.api.tests.viewsets.test_merged_xform_viewset import MD
from onadata.apps.api.tests.viewsets.test_stepup_org_two_factor import (
    OrgTwoFactorTestCase,
)
from onadata.apps.api.viewsets.dataview_viewset import DataViewViewSet
from onadata.apps.api.viewsets.merged_xform_viewset import MergedXFormViewSet
from onadata.apps.api.viewsets.metadata_viewset import MetaDataViewSet
from onadata.apps.api.viewsets.open_data_viewset import OpenDataViewSet
from onadata.apps.api.viewsets.user_profile_viewset import UserProfileViewSet
from onadata.apps.api.viewsets.xform_viewset import XFormViewSet
from onadata.apps.logger.models import (
    DataView,
    Instance,
    MergedXForm,
    OpenData,
    Project,
    XForm,
)
from onadata.apps.logger.models.open_data import get_or_create_opendata
from onadata.apps.main.models import MetaData, UserProfile
from onadata.apps.restservice.models import RestService
from onadata.apps.restservice.views import add_service
from onadata.apps.restservice.viewsets.restservices_viewset import RestServicesViewSet
from onadata.libs.permissions import ManagerRole, OwnerRole
from onadata.libs.stepup.gate import has_second_factor
from onadata.libs.stepup.policy import (
    ALWAYS_REQUIRED_ORG_ACTIONS,
    GATE_CHANGE_WEBHOOK,
    GATE_PUBLISH_DATA,
    GATE_REQUIRE_AUTH,
    GATE_SHARE_FORM_ADMIN,
    GATE_TRANSFER_PROJECT,
    gated_actions,
)
from onadata.libs.test_utils.stepup import (
    gating,
    project_and_form_locks,
)
from onadata.libs.utils.user_auth import get_user_default_project

ENROL_REQUIRED_PAGE = "Set up two-factor authentication before making this change."
TUTORIAL = os.path.join(
    settings.PROJECT_ROOT, "libs", "tests", "utils", "fixtures", "tutorial.xlsx"
)
SERVICE_URL = "https://example.com/hook"
OTHER_URL = "https://elsewhere.example.org/hook"


def _url(kind, pk):
    return f"http://testserver/api/v1/{kind}/{pk}"


class OrgWiringTestCase(OrgTwoFactorTestCase):
    """``self.user`` owns ``denoinc`` and has no second factor. ``denoinc``
    owns ``self.org_project``."""

    def setUp(self):
        super().setUp()
        self.assertFalse(has_second_factor(self.user))
        self._project_create({"name": "org project", "owner": self.org_url})
        self.org_project = self.project
        self.assert_org_owns(self.org_project.organization)

    def assert_org_owns(self, account, organization=None):
        self.assertEqual(account, (organization or self.organization).user)

    def assert_page_enrol_required(self, response):
        self.assertContains(response, ENROL_REQUIRED_PAGE, status_code=403)

    def _require_of(self, organization, actions):
        OrganizationProfile.objects.filter(pk=organization.pk).update(
            two_factor_required_actions=actions
        )
        organization.refresh_from_db()
        self.assertEqual(organization.two_factor_required_actions, actions)

    def _other_org(self):
        """A second organisation ``self.user`` owns. ``self.organization``
        stays ``denoinc``."""
        home = self.organization
        self._org_create({"org": "otherinc"})
        other, self.organization = self.organization, home
        return other

    def _personal_form_in_org_project(self, xlsform_path=None):
        """A form ``self.user`` owns, in a project ``denoinc`` owns."""
        self._project_create({"name": "personal"})
        self._publish_xls_form_to_project(xlsform_path=xlsform_path)
        XForm.objects.filter(pk=self.xform.pk).update(project=self.org_project)
        self.xform.refresh_from_db()
        self.assertEqual(self.xform.user, self.user)
        self.assert_org_owns(self.xform.project.organization)
        return self.xform


class DataViewWriteTestCase(OrgWiringTestCase):
    """``self.org_form`` is a private form of ``denoinc``. ``denoinc`` also owns
    ``self.public_project``, which is public."""

    def setUp(self):
        super().setUp()
        self._publish_xls_form_to_project(xlsform_path=TUTORIAL)
        self.org_form = self.xform
        self.assert_org_owns(self.org_form.user)
        self.assertFalse(self.org_form.shared_data)
        self._project_create({"name": "open org project", "owner": self.org_url})
        Project.objects.filter(pk=self.project.pk).update(shared=True)
        self.public_project = Project.objects.get(pk=self.project.pk)
        self.assertTrue(self.public_project.shared)
        self.assert_org_owns(self.public_project.organization)

    def _create(self, project, xform=None):
        view = DataViewViewSet.as_view({"post": "create"})
        data = {
            "name": "My DataView",
            "xform": _url("forms", (xform or self.org_form).pk),
            "project": _url("projects", project.pk),
            "columns": '["name", "age"]',
            "query": "[]",
        }
        return view(self.factory.post("/", data=data, **self.extra))

    def _move(self, dataview, project):
        view = DataViewViewSet.as_view({"patch": "partial_update"})
        request = self.factory.patch(
            "/", data={"project": _url("projects", project.pk)}, **self.extra
        )
        return view(request, pk=dataview.pk)

    def _private_dataview(self):
        return DataView.objects.create(
            name="existing",
            xform=self.org_form,
            project=self.org_project,
            columns=["name"],
        )


@gating(GATE_PUBLISH_DATA)
class TestDataViewOwners(DataViewWriteTestCase):
    def test_creating_a_public_dataview_is_refused_when_the_org_requires_it(self):
        """Creating a public dataview is refused when the org requires it."""
        self._require([GATE_PUBLISH_DATA])

        self.assert_enrol_required(self._create(self.public_project))
        self.assertFalse(DataView.objects.exists())

    def test_creating_a_public_dataview_goes_through_when_not_required(self):
        """Creating a public dataview goes through when not required."""
        self._require([GATE_TRANSFER_PROJECT])

        response = self._create(self.public_project)

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(DataView.objects.get().project, self.public_project)

    def test_moving_a_dataview_into_public_is_refused_when_the_org_requires_it(self):
        """Moving a dataview into public is refused when the org requires it."""
        dataview = self._private_dataview()
        self._require([GATE_PUBLISH_DATA])

        self.assert_enrol_required(self._move(dataview, self.public_project))
        dataview.refresh_from_db()
        self.assertEqual(dataview.project, self.org_project)

    def test_moving_a_dataview_into_public_goes_through_when_not_required(self):
        """Moving a dataview into public goes through when not required."""
        dataview = self._private_dataview()
        self._require([])

        response = self._move(dataview, self.public_project)

        self.assertEqual(response.status_code, 200, response.data)
        dataview.refresh_from_db()
        self.assertEqual(dataview.project, self.public_project)

    def test_the_dataview_projects_org_counts_for_a_personal_form(self):
        """The dataview's project's org counts for a personal form."""
        self._project_create({"name": "personal"})
        self._publish_xls_form_to_project(xlsform_path=TUTORIAL)
        personal_form = self.xform
        self.assertEqual(personal_form.user, self.user)
        self.assertEqual(personal_form.project.organization, self.user)
        self._require([GATE_PUBLISH_DATA])

        self.assert_enrol_required(self._create(self.public_project, personal_form))
        self.assertFalse(DataView.objects.exists())
        self._require([])
        response = self._create(self.public_project, personal_form)
        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(DataView.objects.get().xform, personal_form)


@gating(GATE_PUBLISH_DATA)
class TestDataViewWriteLocksTheProject(DataViewWriteTestCase):
    """A concurrent update can make the destination project public between the
    gate and the save. The write locks the project row and reads ``shared``
    from it before the gate. The lock stays until the save ends."""

    def _statements(self, write, status_code):
        self.assertTrue(gated_actions())
        with CaptureQueriesContext(connection) as queries:
            response = write()

        self.assertEqual(response.status_code, status_code, response.data)
        return [query["sql"] for query in queries.captured_queries]

    def _assert_read_locked_before(self, statements, project, write):
        """``project`` is locked, and its ``shared`` read after the lock,
        before the first statement that starts with ``write``."""
        writes = [i for i, sql in enumerate(statements) if sql.startswith(write)]
        self.assertTrue(writes, statements)
        before = statements[: writes[0]]
        locks = [
            index
            for index, sql in enumerate(before)
            if sql.endswith("FOR UPDATE")
            and 'FROM "logger_project"' in sql
            and re.search(rf"\b{project.pk}\b", sql)
        ]
        self.assertTrue(locks, statements)
        reads = [
            index
            for index, sql in enumerate(before)
            if index > locks[0]
            and '"logger_project"."shared"' in sql
            and re.search(rf'"logger_project"\."id" = {project.pk}\b', sql)
        ]
        self.assertTrue(reads, statements)

    def test_a_create_locks_the_project_before_the_insert(self):
        """The destination is the only project."""
        self._require([])

        statements = self._statements(lambda: self._create(self.public_project), 201)

        self.assertEqual(DataView.objects.get().project, self.public_project)
        self._assert_read_locked_before(
            statements, self.public_project, 'INSERT INTO "logger_dataview"'
        )

    def test_a_move_locks_both_projects_in_order_before_the_update(self):
        """The data view is locked after both projects. ``xform`` locks its
        projects in the same order, so the two cannot deadlock."""
        dataview = self._private_dataview()
        self.assertLess(self.org_project.pk, self.public_project.pk)
        self._require([])

        statements = self._statements(
            lambda: self._move(dataview, self.public_project), 200
        )

        dataview.refresh_from_db()
        self.assertEqual(dataview.project, self.public_project)
        update = 'UPDATE "logger_dataview"'
        self._assert_read_locked_before(statements, self.public_project, update)
        dataview_locks = [
            index
            for index, sql in enumerate(statements)
            if sql.endswith("FOR UPDATE") and 'FROM "logger_dataview"' in sql
        ]
        updates = [i for i, sql in enumerate(statements) if sql.startswith(update)]
        self.assertTrue(dataview_locks and updates, statements)
        self.assertLess(dataview_locks[0], updates[0])
        before_dataview = SimpleNamespace(
            captured_queries=[{"sql": sql} for sql in statements[: dataview_locks[0]]]
        )
        self.assertEqual(
            project_and_form_locks(before_dataview),
            [
                ("logger_project", self.org_project.pk),
                ("logger_project", self.public_project.pk),
                ("logger_xform", dataview.xform_id),
            ],
            statements,
        )


@gating(GATE_TRANSFER_PROJECT)
class TestMergedXFormOwners(OrgWiringTestCase):
    def _merge(self, project, xforms):
        view = MergedXFormViewSet.as_view({"post": "create"})
        data = {
            "xforms": [_url("forms", xform.pk) for xform in xforms],
            "name": "Merged Dataset",
            "project": _url("projects", project.pk),
        }
        return view(self.factory.post("/", data=data, **self.extra))

    def _personal_forms(self):
        project = get_user_default_project(self.user)
        forms = [
            self._publish_markdown(MD, self.user, project=project, id_string=name)
            for name in ("a", "b")
        ]
        for xform in forms:
            self.assertEqual(xform.user, self.user)
        return forms

    def test_merging_into_an_org_project_is_refused_when_the_org_requires_it(self):
        """Merging into an org project is refused when the org requires it."""
        forms = self._personal_forms()
        self._require([GATE_TRANSFER_PROJECT])

        self.assert_enrol_required(self._merge(self.org_project, forms))
        self.assertFalse(MergedXForm.objects.exists())

    def test_merging_into_an_org_project_goes_through_when_not_required(self):
        """Merging into an org project goes through when not required."""
        forms = self._personal_forms()
        self._require([])

        response = self._merge(self.org_project, forms)

        self.assertEqual(response.status_code, 201, response.data)
        merged = MergedXForm.objects.get(pk=response.data["id"])
        self.assertEqual(merged.project, self.org_project)

    @gating(GATE_PUBLISH_DATA, *ALWAYS_REQUIRED_ORG_ACTIONS)
    def test_an_org_requiring_another_action_refuses_merging_in(self):
        """Any requirement covers the transfer, so an org requiring only
        publish-data refuses a private merge into its project."""
        forms = self._personal_forms()
        self.assertFalse(self.org_project.shared)
        self._require([GATE_PUBLISH_DATA])

        self.assert_enrol_required(self._merge(self.org_project, forms))
        self.assertFalse(MergedXForm.objects.exists())
        self._require([])
        self.assertEqual(self._merge(self.org_project, forms).status_code, 201)

    def _personal_forms_in_org_project(self):
        """Forms ``self.user`` owns, in a project ``denoinc`` owns, so only
        their project names ``denoinc``."""
        forms = self._personal_forms()
        XForm.objects.filter(pk__in=[xform.pk for xform in forms]).update(
            project=self.org_project
        )
        for xform in forms:
            xform.refresh_from_db()
            self.assertEqual(xform.user, self.user)
            self.assert_org_owns(xform.project.organization)
            self.assertFalse(xform.shared_data)
        return forms

    def _own_public_project(self):
        project = get_user_default_project(self.user)
        Project.objects.filter(pk=project.pk).update(shared=True)
        project.refresh_from_db()
        self.assertEqual(project.organization, self.user)
        self.assertTrue(project.shared)
        return project

    @gating(GATE_PUBLISH_DATA)
    def test_the_source_forms_project_org_refuses_a_public_merge(self):
        """The source form's project's org refuses a public merge."""
        forms = self._personal_forms_in_org_project()
        public = self._own_public_project()
        self._require([GATE_PUBLISH_DATA])

        self.assert_enrol_required(self._merge(public, forms))
        self.assertFalse(MergedXForm.objects.exists())

    @gating(GATE_PUBLISH_DATA, *ALWAYS_REQUIRED_ORG_ACTIONS)
    def test_a_public_merge_of_org_project_forms_goes_through_with_no_requirement(
        self,
    ):
        """A public merge of org project forms goes through when the org
        requires nothing. Any requirement covers the transfer it makes."""
        forms = self._personal_forms_in_org_project()
        public = self._own_public_project()
        self._require([])

        response = self._merge(public, forms)

        self.assertEqual(response.status_code, 201, response.data)
        merged = MergedXForm.objects.get(pk=response.data["id"])
        self.assertEqual(merged.project, public)

    @gating(GATE_PUBLISH_DATA)
    def test_a_source_whose_data_is_public_does_not_count_for_a_public_merge(
        self,
    ):
        """Only the sources the merge publishes count. ``denoinc`` owns the
        project of a source whose data is public already."""
        public_source, private_source = self._personal_forms_in_org_project()
        XForm.objects.filter(pk=private_source.pk).update(
            project=get_user_default_project(self.user)
        )
        private_source.refresh_from_db()
        self.assertEqual(private_source.project.organization, self.user)
        public = self._own_public_project()
        self._require([GATE_PUBLISH_DATA])
        self.assert_enrol_required(self._merge(public, [public_source, private_source]))
        XForm.objects.filter(pk=public_source.pk).update(shared_data=True)
        public_source.refresh_from_db()

        response = self._merge(public, [public_source, private_source])

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(
            MergedXForm.objects.get(pk=response.data["id"]).project, public
        )


@gating(GATE_SHARE_FORM_ADMIN)
class TestShareFormOwners(OrgWiringTestCase):
    """Appointing a form owner or manager."""

    def setUp(self):
        super().setUp()
        self.alice = self._create_user_profile(
            {"username": "alice", "email": "alice@localhost.com"}
        ).user

    def _org_form(self):
        self._publish_xls_form_to_project()
        self.assert_org_owns(self.xform.user)
        self.assert_org_owns(self.xform.project.organization)
        return self.xform

    def _share(self, xform, role):
        self.assertFalse(role.user_has_role(self.alice, xform))
        view = XFormViewSet.as_view({"post": "share"})
        request = self.factory.post(
            "/", data={"username": "alice", "role": role.name}, **self.extra
        )
        return view(request, pk=xform.pk)

    def test_sharing_as_manager_is_refused_when_the_org_requires_it(self):
        """Sharing as manager is refused when the org requires it."""
        xform = self._org_form()
        self._require([GATE_SHARE_FORM_ADMIN])

        self.assert_enrol_required(self._share(xform, ManagerRole))
        self.assertFalse(ManagerRole.user_has_role(self.alice, xform))

    def test_sharing_as_manager_goes_through_when_not_required(self):
        """Sharing as manager goes through when not required."""
        xform = self._org_form()
        self._require([])

        response = self._share(xform, ManagerRole)

        self.assertEqual(response.status_code, 204, response.data)
        self.assertTrue(ManagerRole.user_has_role(self.alice, xform))

    def test_the_forms_project_org_counts_for_a_personal_form(self):
        """The form's project's org counts for a personal form."""
        xform = self._personal_form_in_org_project()
        self._require([GATE_SHARE_FORM_ADMIN])

        self.assert_enrol_required(self._share(xform, OwnerRole))
        self.assertFalse(OwnerRole.user_has_role(self.alice, xform))
        self._require([])
        self.assertEqual(self._share(xform, OwnerRole).status_code, 204)
        self.assertTrue(OwnerRole.user_has_role(self.alice, xform))


@gating(GATE_TRANSFER_PROJECT)
class TestXFormUpdateOwners(OrgWiringTestCase):
    """Moving a form by update counts the account it moves to."""

    def setUp(self):
        super().setUp()
        self._project_create({"name": "personal"})
        self.personal_project = self.project
        self._publish_xls_form_to_project()
        self.assertEqual(self.xform.user, self.user)
        self.assertEqual(self.xform.project, self.personal_project)
        self.assertEqual(self.personal_project.organization, self.user)
        self.assertFalse(self.org_project.shared)

    def _move(self, project):
        view = XFormViewSet.as_view({"patch": "partial_update"})
        request = self.factory.patch(
            "/", data={"project": _url("projects", project.pk)}, **self.extra
        )
        return view(request, pk=self.xform.pk)

    def test_moving_into_an_org_project_is_refused_when_the_org_requires_it(self):
        """Moving into an org project is refused when the org requires it."""
        self._require([GATE_TRANSFER_PROJECT])

        self.assert_enrol_required(self._move(self.org_project))
        self.xform.refresh_from_db()
        self.assertEqual(self.xform.project, self.personal_project)

    def test_moving_into_an_org_project_goes_through_when_not_required(self):
        """Moving into an org project goes through when not required."""
        self._require([])

        response = self._move(self.org_project)

        self.assertEqual(response.status_code, 200, response.data)
        self.xform.refresh_from_db()
        self.assertEqual(self.xform.project, self.org_project)


@gating(GATE_REQUIRE_AUTH)
class TestOrgProfileOwners(OrgWiringTestCase):
    """An organisation's require_auth, toggled through its user profile."""

    def setUp(self):
        super().setUp()
        self.assert_org_owns(self._org_profile().user)
        self.assertFalse(self._org_profile().require_auth)

    def _org_profile(self):
        return UserProfile.objects.get(user__username=self.organization.user.username)

    def _toggle_require_auth(self):
        view = UserProfileViewSet.as_view({"patch": "partial_update"})
        request = self.factory.patch(
            "/", data={"require_auth": True}, format="json", **self.extra
        )
        return view(request, user=self.organization.user.username)

    def test_toggling_require_auth_is_refused_when_the_org_requires_it(self):
        """Toggling ``require_auth`` is refused when the org requires it."""
        self._require([GATE_REQUIRE_AUTH])

        self.assert_enrol_required(self._toggle_require_auth())
        self.assertFalse(self._org_profile().require_auth)

    def test_toggling_require_auth_goes_through_when_not_required(self):
        """Toggling ``require_auth`` goes through when not required."""
        self._require([GATE_PUBLISH_DATA])

        response = self._toggle_require_auth()

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(self._org_profile().require_auth)


@gating(GATE_PUBLISH_DATA)
class TestLinkedDatasetOwners(OrgWiringTestCase):
    """A media row on a personal form that links to an org form or data view
    publishes the org's data, so the org's requirement applies."""

    def setUp(self):
        super().setUp()
        self._publish_xls_form_to_project()
        self.org_form = self.xform
        self.assert_org_owns(self.org_form.user)
        self._project_create({"name": "personal"})
        self._publish_xls_form_to_project()
        self.host = self.xform
        self.assertEqual(self.host.user, self.user)
        self.assertEqual(self.host.project.organization, self.user)

    def _link(self, value):
        view = MetaDataViewSet.as_view({"post": "create"})
        data = {"data_type": "media", "data_value": value, "xform": self.host.pk}
        return view(self.factory.post("/", data=data, **self.extra))

    def _links(self):
        return set(
            MetaData.objects.filter(
                object_id=self.host.pk, data_type="media"
            ).values_list("data_value", flat=True)
        )

    def _org_data_view(self):
        return DataView.objects.create(
            name="org view",
            xform=self.org_form,
            project=self.org_project,
            columns=["name"],
        )

    def test_a_form_link_is_refused_when_the_linked_org_requires_it(self):
        """The host form is personal, so only the linked form's org can
        refuse."""
        value = f"xform {self.org_form.pk} linked"
        self._require([GATE_PUBLISH_DATA])

        self.assert_enrol_required(self._link(value))
        self.assertNotIn(value, self._links())

    def test_a_form_link_goes_through_when_not_required(self):
        """The same link goes through when the org requires nothing."""
        value = f"xform {self.org_form.pk} linked"
        self._require([])

        response = self._link(value)

        self.assertEqual(response.status_code, 201, response.data)
        self.assertIn(value, self._links())

    def test_a_form_link_with_a_signed_key_is_refused_when_the_org_requires_it(self):
        """The serializer and the media download read the key with ``int()``,
        which takes a sign."""
        value = f"xform +{self.org_form.pk} linked"
        self._require([GATE_PUBLISH_DATA])

        self.assert_enrol_required(self._link(value))
        self.assertNotIn(value, self._links())
        self._require([])
        response = self._link(value)
        self.assertEqual(response.status_code, 201, response.data)
        self.assertIn(value, self._links())

    def test_a_data_view_link_is_refused_when_the_linked_org_requires_it(self):
        """A data view link serves its org form's data."""
        value = f"dataview {self._org_data_view().pk} linked"
        self._require([GATE_PUBLISH_DATA])

        self.assert_enrol_required(self._link(value))
        self.assertNotIn(value, self._links())

    def test_a_data_view_link_goes_through_when_not_required(self):
        """The same data view link goes through when the org requires
        nothing."""
        value = f"dataview {self._org_data_view().pk} linked"
        self._require([])

        response = self._link(value)

        self.assertEqual(response.status_code, 201, response.data)
        self.assertIn(value, self._links())


@gating(GATE_PUBLISH_DATA)
class TestMetaDataOwners(OrgWiringTestCase):
    """A public link on a form, a project or a submission."""

    def setUp(self):
        super().setUp()
        self._publish_xls_form_to_project()
        self.assert_org_owns(self.xform.user)

    def _create_link(self, field, content_object):
        view = MetaDataViewSet.as_view({"post": "create"})
        data = {
            "data_type": "public_link",
            "data_value": "True",
            field: content_object.pk,
        }
        return view(self.factory.post("/", data=data, **self.extra))

    def _org_submission(self):
        survey = self.surveys[0]
        path = os.path.join(
            self.main_directory,
            "fixtures",
            "transportation",
            "instances",
            survey,
            f"{survey}.xml",
        )
        self._make_submission(path, username=self.organization.user.username)
        self.assertEqual(self.response.status_code, 201)
        instance = Instance.objects.get(xform=self.xform)
        self.assert_org_owns(instance.xform.user)
        return instance

    def _assert_link(self, content_object, on):
        self.assertEqual(bool(MetaData.public_link(content_object)), on)

    def test_a_form_link_is_refused_when_the_org_requires_it(self):
        """A form link is refused when the org requires it."""
        self._require([GATE_PUBLISH_DATA])

        self.assert_enrol_required(self._create_link("xform", self.xform))
        self._assert_link(self.xform, False)

    def test_a_form_link_goes_through_when_not_required(self):
        """A form link goes through when not required."""
        self._require([])

        response = self._create_link("xform", self.xform)

        self.assertEqual(response.status_code, 201, response.data)
        self._assert_link(self.xform, True)

    def test_a_project_link_is_refused_when_the_org_requires_it(self):
        """A project link is refused when the org requires it."""
        self._require([GATE_PUBLISH_DATA])

        self.assert_enrol_required(self._create_link("project", self.org_project))
        self._assert_link(self.org_project, False)

    def test_a_project_link_goes_through_when_not_required(self):
        """A project link goes through when not required."""
        self._require([])

        response = self._create_link("project", self.org_project)

        self.assertEqual(response.status_code, 201, response.data)
        self._assert_link(self.org_project, True)

    def test_a_submission_link_is_refused_when_its_forms_org_requires_it(self):
        """A submission link is refused when its form's org requires it."""
        instance = self._org_submission()
        self._require([GATE_PUBLISH_DATA])

        self.assert_enrol_required(self._create_link("instance", instance))
        self._assert_link(instance, False)

    def test_a_submission_link_goes_through_when_not_required(self):
        """A submission link goes through when not required."""
        instance = self._org_submission()
        self._require([])

        response = self._create_link("instance", instance)

        self.assertEqual(response.status_code, 201, response.data)
        self._assert_link(instance, True)

    def test_the_forms_project_org_counts_for_a_personal_form(self):
        """The form's project's org counts for a personal form."""
        xform = self._personal_form_in_org_project()
        self._require([GATE_PUBLISH_DATA])

        self.assert_enrol_required(self._create_link("xform", xform))
        self._assert_link(xform, False)
        self._require([])
        self.assertEqual(self._create_link("xform", xform).status_code, 201)
        self._assert_link(xform, True)


@gating(GATE_PUBLISH_DATA)
class TestOpenDataOwners(OrgWiringTestCase):
    def setUp(self):
        super().setUp()
        self._publish_xls_form_to_project()
        self.assert_org_owns(self.xform.user)
        self.assertFalse(OpenData.objects.exists())

    def _request(self, method, action, data, **kwargs):
        view = OpenDataViewSet.as_view({method: action})
        request = getattr(self.factory, method)(
            "/", data=json.dumps(data), content_type="application/json", **self.extra
        )
        return view(request, **kwargs)

    def _create(self, xform=None):
        payload = {
            "object_id": (xform or self.xform).pk,
            "name": "tableau",
            "data_type": "xform",
        }
        return self._request("post", "create", payload)

    def _inactive_link(self):
        open_data, _created = get_or_create_opendata(self.xform)
        OpenData.objects.filter(pk=open_data.pk).update(active=False)
        open_data.refresh_from_db()
        self.assertFalse(open_data.active)
        return open_data

    def _reactivate(self, open_data):
        return self._request(
            "patch", "partial_update", {"active": True}, uuid=open_data.uuid
        )

    def test_creating_a_link_is_refused_when_the_org_requires_it(self):
        """Creating a link is refused when the org requires it."""
        self._require([GATE_PUBLISH_DATA])

        self.assert_enrol_required(self._create())
        self.assertFalse(OpenData.objects.exists())

    def test_creating_a_link_goes_through_when_not_required(self):
        """Creating a link goes through when not required."""
        self._require([])

        response = self._create()

        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(OpenData.objects.get(object_id=self.xform.pk).active)

    def test_reactivating_a_link_is_refused_when_the_org_requires_it(self):
        """Reactivating a link is refused when the org requires it."""
        open_data = self._inactive_link()
        self._require([GATE_PUBLISH_DATA])

        self.assert_enrol_required(self._reactivate(open_data))
        open_data.refresh_from_db()
        self.assertFalse(open_data.active)

    def test_reactivating_a_link_goes_through_when_not_required(self):
        """Reactivating a link goes through when not required."""
        open_data = self._inactive_link()
        self._require([])

        response = self._reactivate(open_data)

        self.assertEqual(response.status_code, 200, response.data)
        open_data.refresh_from_db()
        self.assertTrue(open_data.active)

    def test_the_forms_project_org_counts_for_a_personal_form(self):
        """The form's project's org counts for a personal form."""
        xform = self._personal_form_in_org_project()
        self._require([GATE_PUBLISH_DATA])

        self.assert_enrol_required(self._create(xform))
        self.assertFalse(OpenData.objects.filter(object_id=xform.pk).exists())
        self._require([])
        self.assertEqual(self._create(xform).status_code, 201)
        self.assertTrue(OpenData.objects.filter(object_id=xform.pk).exists())


@gating(GATE_CHANGE_WEBHOOK)
class TestRestServiceOwners(OrgWiringTestCase):
    def setUp(self):
        super().setUp()
        self._publish_xls_form_to_project()
        self.assert_org_owns(self.xform.user)
        self.assertFalse(RestService.objects.exists())

    def _request(self, method, data, **kwargs):
        view = RestServicesViewSet.as_view(
            {"post": "create", "patch": "partial_update"}
        )
        request = getattr(self.factory, method)(
            "/", data=data, format="json", **self.extra
        )
        return view(request, **kwargs)

    def _create(self, xform=None):
        data = {
            "name": "generic_json",
            "service_url": SERVICE_URL,
            "xform": (xform or self.xform).pk,
        }
        return self._request("post", data)

    def _service(self):
        return RestService.objects.create(
            xform=self.xform, name="generic_json", service_url=SERVICE_URL
        )

    def _post_page(self):
        url = reverse(
            add_service,
            kwargs={
                "username": self.organization.user.username,
                "id_string": self.xform.id_string,
            },
        )
        return self.client.post(
            url, {"service_name": "generic_json", "service_url": SERVICE_URL}
        )

    def _service_urls(self):
        return list(RestService.objects.values_list("service_url", flat=True))

    def test_creating_a_webhook_is_refused_when_the_org_requires_it(self):
        """Creating a webhook is refused when the org requires it."""
        self._require([GATE_CHANGE_WEBHOOK])

        self.assert_enrol_required(self._create())
        self.assertFalse(RestService.objects.exists())

    def test_creating_a_webhook_goes_through_when_not_required(self):
        """Creating a webhook goes through when not required."""
        self._require([])

        response = self._create()

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(self._service_urls(), [SERVICE_URL])

    def test_redirecting_a_webhook_is_refused_when_the_org_requires_it(self):
        """Redirecting a webhook is refused when the org requires it."""
        service = self._service()
        self._require([GATE_CHANGE_WEBHOOK])

        response = self._request("patch", {"service_url": OTHER_URL}, pk=service.pk)

        self.assert_enrol_required(response)
        service.refresh_from_db()
        self.assertEqual(service.service_url, SERVICE_URL)

    def test_redirecting_a_webhook_goes_through_when_not_required(self):
        """Redirecting a webhook goes through when not required."""
        service = self._service()
        self._require([])

        response = self._request("patch", {"service_url": OTHER_URL}, pk=service.pk)

        self.assertEqual(response.status_code, 200, response.data)
        service.refresh_from_db()
        self.assertEqual(service.service_url, OTHER_URL)

    def test_the_forms_project_org_counts_for_a_personal_form(self):
        """The form's project's org counts for a personal form."""
        xform = self._personal_form_in_org_project()
        self._require([GATE_CHANGE_WEBHOOK])

        self.assert_enrol_required(self._create(xform))
        self.assertFalse(RestService.objects.exists())
        self._require([])
        self.assertEqual(self._create(xform).status_code, 201)
        self.assertEqual(self._service_urls(), [SERVICE_URL])

    def test_the_page_refuses_a_webhook_when_the_org_requires_it(self):
        """The page refuses a webhook when the org requires it."""
        self._require([GATE_CHANGE_WEBHOOK])

        self.assert_page_enrol_required(self._post_page())
        self.assertFalse(RestService.objects.exists())

    def test_the_page_adds_a_webhook_when_not_required(self):
        """The page adds a webhook when not required."""
        self._require([])

        response = self._post_page()

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self._service_urls(), [SERVICE_URL])

# -*- coding: utf-8 -*-
"""
Tests for the step-up gates on form metadata that grants roles, publishes a
form, or says where TextIt posts submissions.
"""

import os

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.db import connection
from django.test.utils import CaptureQueriesContext, override_settings

from guardian.shortcuts import get_user_perms

from onadata.apps.api.models.organization_profile import create_organization_team
from onadata.apps.api.tests.viewsets.test_stepup_form_and_transfer_gates import (
    GateTestCase,
)
from onadata.apps.api.tools import add_user_to_team
from onadata.apps.api.viewsets.metadata_viewset import MetaDataViewSet
from onadata.apps.logger.models import DataView, EntityList, Project, XForm
from onadata.apps.main.models import MetaData
from onadata.libs.permissions import (
    EditorMinorRole,
    EditorRole,
    ManagerRole,
    OwnerRole,
)
from onadata.libs.serializers.metadata_serializer import (
    create_xform_meta_permissions,
)
from onadata.libs.stepup.policy import (
    GATE_CHANGE_WEBHOOK,
    GATE_PUBLISH_DATA,
    GATE_SHARE_FORM_ADMIN,
)
from onadata.libs.test_utils.stepup import (
    EDITOR_BECOMES_MANAGER,
    EDITOR_BECOMES_OWNER,
    EDITOR_STAYS_BELOW_ADMIN,
    gating,
    project_and_form_locks,
    project_shares_lock,
)
from onadata.libs.utils.common_tags import TEXTIT, XFORM_META_PERMS

DEFAULT_META_PERMS = "editor|dataentry|readonly"
TEXTIT_SETTINGS = "token|flow-uuid|contact-uuid"
OTHER_TEXTIT_SETTINGS = "other-token|flow-uuid|contact-uuid"


class MetaDataGateTestCase(GateTestCase):
    """A published form and requests against its metadata."""

    def setUp(self):
        super().setUp()
        self._publish_xls_form_to_project()

    def _create(self, data_type, data_value, headers=None):
        view = MetaDataViewSet.as_view({"post": "create"})
        data = {
            "data_type": data_type,
            "data_value": data_value,
            "xform": self.xform.pk,
        }
        request = self.factory.post("/", data=data, **{**self.extra, **(headers or {})})
        return view(request)

    def _update(self, metadata, data, headers=None, method="put"):
        view = MetaDataViewSet.as_view({"put": "update", "patch": "partial_update"})
        request = getattr(self.factory, method)(
            "/",
            data={"xform": self.xform.pk, **data},
            **{**self.extra, **(headers or {})},
        )
        return view(request, pk=metadata.pk)

    def _destroy(self, metadata, headers=None):
        view = MetaDataViewSet.as_view({"delete": "destroy"})
        request = self.factory.delete("/", **{**self.extra, **(headers or {})})
        return view(request, pk=metadata.pk)


@gating(GATE_SHARE_FORM_ADMIN)
class TestMetaPermsGate(MetaDataGateTestCase):
    """Meta permissions give a form's editors the role in their slot, so a
    stolen session must not be able to name owner or manager there."""

    audience = GATE_SHARE_FORM_ADMIN

    def setUp(self):
        super().setUp()
        self.alice = self._create_user_profile(
            {"username": "alice", "email": "alice@localhost.com"}
        ).user
        EditorRole.add(self.alice, self.xform)
        # Publishing gives every form this row, so a create updates it.
        self.assertEqual(self._meta_perms().data_value, DEFAULT_META_PERMS)

    def _meta_perms(self):
        return MetaData.xform_meta_permission(self.xform)

    def test_naming_owner_in_a_slot_is_challenged(self):
        """The 401 names the audience, nothing is stored and the editor
        stays an editor."""
        response = self._create(XFORM_META_PERMS, EDITOR_BECOMES_OWNER)

        self.assert_challenged(response)
        self.assertEqual(self._meta_perms().data_value, DEFAULT_META_PERMS)
        self.assertFalse(OwnerRole.user_has_role(self.alice, self.xform))

    def test_a_grant_makes_the_editor_an_owner(self):
        """With a grant the meta permissions are stored and applied."""
        grant = self._grant()

        response = self._create(
            XFORM_META_PERMS, EDITOR_BECOMES_OWNER, self._with_grant(grant)
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(self._meta_perms().data_value, EDITOR_BECOMES_OWNER)
        self.assertTrue(OwnerRole.user_has_role(self.alice, self.xform))
        self.assert_spent(grant)

    def test_meta_perms_without_an_admin_slot_are_not_challenged(self):
        """No slot names owner or manager, so nobody becomes an admin."""
        self.assert_challenged(self._create(XFORM_META_PERMS, EDITOR_BECOMES_OWNER))

        response = self._create(XFORM_META_PERMS, EDITOR_STAYS_BELOW_ADMIN)

        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(EditorMinorRole.user_has_role(self.alice, self.xform))
        self.assertFalse(OwnerRole.user_has_role(self.alice, self.xform))

    def test_raising_a_slot_to_owner_is_challenged(self):
        """An update is gated too, and a manager slot raised to owner
        appoints owners."""
        metadata = MetaData.xform_meta_permission(
            self.xform, data_value=EDITOR_BECOMES_MANAGER
        )

        response = self._update(
            metadata, {"data_value": EDITOR_BECOMES_OWNER}, method="patch"
        )

        self.assert_challenged(response)
        metadata.refresh_from_db()
        self.assertEqual(metadata.data_value, EDITOR_BECOMES_MANAGER)

    def test_keeping_an_admin_slot_is_not_challenged(self):
        """Writing back a slot that already names manager, applied to every
        editor, appoints nobody new."""
        applied_admin_slot = "manager|dataentry|readonly"
        metadata = create_xform_meta_permissions(applied_admin_slot, self.xform)
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.xform))
        self.assert_challenged(
            self._update(metadata, {"data_value": EDITOR_BECOMES_OWNER}, method="patch")
        )

        response = self._update(
            metadata,
            {"data_type": XFORM_META_PERMS, "data_value": applied_admin_slot},
        )

        self.assertEqual(response.status_code, 200, response.data)
        metadata.refresh_from_db()
        self.assertEqual(metadata.data_value, applied_admin_slot)
        self.assertFalse(OwnerRole.user_has_role(self.alice, self.xform))

    def test_writing_back_a_slot_that_promotes_an_editor_is_challenged(self):
        """Every write applies the value to all the form's users, so an
        unchanged one still appoints an editor it has not reached yet."""
        unapplied_admin_slot = "manager|dataentry|readonly"
        metadata = MetaData.xform_meta_permission(
            self.xform, data_value=unapplied_admin_slot
        )
        self.assertFalse(ManagerRole.user_has_role(self.alice, self.xform))

        response = self._update(
            metadata,
            {"data_type": XFORM_META_PERMS, "data_value": unapplied_admin_slot},
        )

        self.assert_challenged(response)
        self.assertFalse(ManagerRole.user_has_role(self.alice, self.xform))

    def test_a_grant_lets_a_promoting_write_back_through(self):
        """With a grant the unchanged value is applied and the editor becomes
        a manager."""
        unapplied_admin_slot = "manager|dataentry|readonly"
        metadata = MetaData.xform_meta_permission(
            self.xform, data_value=unapplied_admin_slot
        )
        grant = self._grant()

        response = self._update(
            metadata,
            {"data_type": XFORM_META_PERMS, "data_value": unapplied_admin_slot},
            self._with_grant(grant),
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.xform))
        self.assert_spent(grant)

    def _first_and_later_rows(self, first_value, later_value):
        """Two meta permissions rows of the form. The write of either applies
        the first in primary key order."""
        first = self._meta_perms()
        MetaData.objects.filter(pk=first.pk).update(data_value=first_value)
        later = MetaData.objects.create(
            content_object=self.xform,
            data_type=XFORM_META_PERMS,
            data_value=later_value,
        )
        self.assertLess(first.pk, later.pk)
        self.assertEqual(self._meta_perms().data_value, first_value)
        return later

    def test_writing_a_later_row_that_reapplies_an_admin_first_row_is_challenged(
        self,
    ):
        """The gate checks the row that the write applies, not the row it
        edits."""
        later = self._first_and_later_rows(
            EDITOR_BECOMES_MANAGER, EDITOR_STAYS_BELOW_ADMIN
        )
        self.assertFalse(ManagerRole.user_has_role(self.alice, self.xform))

        response = self._update(
            later,
            {"data_type": XFORM_META_PERMS, "data_value": EDITOR_STAYS_BELOW_ADMIN},
        )

        self.assert_challenged(response)
        self.assertFalse(ManagerRole.user_has_role(self.alice, self.xform))

    def test_a_grant_lets_the_later_row_reapply_the_first(self):
        """With a grant the write goes through and applies the first row."""
        later = self._first_and_later_rows(
            EDITOR_BECOMES_MANAGER, EDITOR_STAYS_BELOW_ADMIN
        )
        grant = self._grant()

        response = self._update(
            later,
            {"data_type": XFORM_META_PERMS, "data_value": EDITOR_STAYS_BELOW_ADMIN},
            self._with_grant(grant),
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.xform))
        self.assert_spent(grant)

    def test_a_write_takes_the_share_lock_before_the_project(self):
        """A repeat share checks the meta permissions under the share lock of
        the project and applies them later. A write of them waits for that
        lock, so it cannot change them in between. It takes the lock before
        the project row, as a share does."""
        metadata = self._meta_perms()

        with CaptureQueriesContext(connection) as queries:
            response = self._update(
                metadata,
                {"data_type": XFORM_META_PERMS, "data_value": DEFAULT_META_PERMS},
            )

        self.assertEqual(response.status_code, 200, response.data)
        share_lock = project_shares_lock(queries, self.xform.project_id)
        self.assertIsNotNone(share_lock, "The share lock is not taken.")
        project_lock = next(
            index
            for index, query in enumerate(queries.captured_queries)
            if 'FROM "logger_project"' in query["sql"] and "FOR UPDATE" in query["sql"]
        )
        self.assertLess(share_lock, project_lock)

    def _first_meta_perms_lock(self, queries):
        """The index of the first query that locks a meta permissions row."""
        return next(
            index
            for index, query in enumerate(queries.captured_queries)
            if 'FROM "main_metadata"' in query["sql"] and "FOR UPDATE" in query["sql"]
        )

    def test_a_create_locks_the_row_before_the_share_lock(self):
        """A create of meta permissions updates the row of the form in place.
        An update or delete of that row locks it and then takes the share lock.
        A create that took them in the other order could deadlock with one
        and fail after it spent its grant."""
        metadata = self._meta_perms()
        with CaptureQueriesContext(connection) as queries:
            response = self._update(
                metadata,
                {"data_type": XFORM_META_PERMS, "data_value": DEFAULT_META_PERMS},
            )
        self.assertEqual(response.status_code, 200, response.data)
        self.assertLess(
            self._first_meta_perms_lock(queries),
            project_shares_lock(queries, self.xform.project_id),
        )

        with CaptureQueriesContext(connection) as queries:
            response = self._create(XFORM_META_PERMS, EDITOR_STAYS_BELOW_ADMIN)

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["id"], metadata.pk)
        share_lock = project_shares_lock(queries, self.xform.project_id)
        self.assertIsNotNone(share_lock, "The share lock is not taken.")
        self.assertLess(self._first_meta_perms_lock(queries), share_lock)

    def test_a_slot_role_held_only_through_a_team_is_challenged(self):
        """Applying meta permissions writes a direct grant, which stays after
        the editor leaves the team that makes them a manager."""
        unapplied_admin_slot = "manager|dataentry|readonly"
        metadata = MetaData.xform_meta_permission(
            self.xform, data_value=unapplied_admin_slot
        )
        self._org_create()
        team = create_organization_team(self.organization, "form managers")
        ManagerRole.add(team, self.xform)
        add_user_to_team(team, self.alice)
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.xform))
        self.assertTrue(
            EditorRole.has_role(get_user_perms(self.alice, self.xform), self.xform)
        )

        response = self._update(
            metadata,
            {"data_type": XFORM_META_PERMS, "data_value": unapplied_admin_slot},
        )

        self.assert_challenged(response)
        self.assertFalse(
            ManagerRole.has_role(get_user_perms(self.alice, self.xform), self.xform)
        )

    def test_an_invalid_value_keeps_the_grant(self):
        """Validation comes first, so a malformed value does not spend it."""
        self.assert_challenged(self._create(XFORM_META_PERMS, EDITOR_BECOMES_OWNER))
        grant = self._grant()

        response = self._create(
            XFORM_META_PERMS, "owner|not-a-role", self._with_grant(grant)
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.assert_unspent(grant)
        self.assertEqual(self._meta_perms().data_value, DEFAULT_META_PERMS)

    def test_meta_permissions_on_a_project_keep_the_grant(self):
        """Meta permissions apply to a form only, so a write on a project
        answers 400 before the gate, not 500 after it."""
        grant = self._grant()
        request = self.factory.post(
            "/",
            data={
                "data_type": XFORM_META_PERMS,
                "data_value": EDITOR_BECOMES_OWNER,
                "project": self.project.pk,
            },
            **{**self.extra, **self._with_grant(grant)},
        )

        response = MetaDataViewSet.as_view({"post": "create"})(request)

        self.assertEqual(response.status_code, 400, response.data)
        self.assert_unspent(grant)
        self.assertEqual(self._meta_perms().data_value, DEFAULT_META_PERMS)


@gating(GATE_PUBLISH_DATA)
class TestPublicLinkGate(MetaDataGateTestCase):
    """A public link lets anyone holding it read the form, so a stolen session
    must not be able to turn one on."""

    audience = GATE_PUBLISH_DATA

    def setUp(self):
        super().setUp()
        self.assertFalse(MetaData.public_link(self.xform))

    def test_turning_on_a_public_link_is_challenged(self):
        """The 401 names the audience and the link stays off."""
        response = self._create("public_link", "True")

        self.assert_challenged(response)
        self.assertFalse(MetaData.public_link(self.xform))

    def test_a_grant_turns_the_link_on(self):
        """With a grant the link is on."""
        grant = self._grant()

        response = self._create("public_link", "True", self._with_grant(grant))

        self.assertEqual(response.status_code, 201, response.data)
        self.assertTrue(MetaData.public_link(self.xform))
        self.assert_spent(grant)

    def test_turning_a_link_on_by_update_is_challenged(self):
        """An update that flips an off link on is gated too."""
        MetaData.public_link(self.xform, False)
        metadata = MetaData.objects.get(data_type="public_link")

        response = self._update(
            metadata, {"data_type": "public_link", "data_value": "True"}
        )

        self.assert_challenged(response)
        metadata.refresh_from_db()
        self.assertEqual(metadata.data_value, "False")

    def test_turning_a_link_off_is_not_challenged(self):
        """Withdrawing the link publishes nothing."""
        self.assert_challenged(self._create("public_link", "True"))

        response = self._create("public_link", "False")

        self.assertEqual(response.status_code, 201, response.data)
        self.assertFalse(MetaData.public_link(self.xform))

    def test_rewriting_an_on_link_is_not_challenged(self):
        """A link that is already on publishes nothing new."""
        MetaData.public_link(self.xform, False)
        metadata = MetaData.objects.get(data_type="public_link")
        self.assert_challenged(
            self._update(metadata, {"data_type": "public_link", "data_value": "True"})
        )
        MetaData.public_link(self.xform, True)
        self.assertTrue(MetaData.public_link(self.xform))

        response = self._update(
            metadata, {"data_type": "public_link", "data_value": "True"}
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(MetaData.public_link(self.xform))


@gating(GATE_PUBLISH_DATA)
class TestLinkedDatasetGate(MetaDataGateTestCase):
    """A media row that links to a form or data view lets anyone who can read
    the host form's media download that data, so it publishes the data."""

    audience = GATE_PUBLISH_DATA
    media_url = "https://example.com/data.csv"

    def setUp(self):
        super().setUp()
        self.link = f"xform {self.xform.pk} linked"

    def _media_values(self):
        return set(
            MetaData.objects.filter(
                object_id=self.xform.pk, data_type="media"
            ).values_list("data_value", flat=True)
        )

    def test_linking_a_form_is_challenged(self):
        """The 401 names the audience and no link is stored."""
        response = self._create("media", self.link)

        self.assert_challenged(response)
        self.assertNotIn(self.link, self._media_values())

    def test_a_grant_links_the_form(self):
        """With a grant the link is stored."""
        grant = self._grant()

        response = self._create("media", self.link, self._with_grant(grant))

        self.assertEqual(response.status_code, 201, response.data)
        self.assertIn(self.link, self._media_values())
        self.assert_spent(grant)

    def test_linking_a_data_view_is_challenged(self):
        """A data view link serves the data of the view's form."""
        data_view = DataView.objects.create(
            name="linked view",
            xform=self.xform,
            project=self.project,
            columns=["name"],
        )
        link = f"dataview {data_view.pk} linked"

        response = self._create("media", link)

        self.assert_challenged(response)
        self.assertNotIn(link, self._media_values())

    def test_a_media_file_is_not_challenged(self):
        """An uploaded file serves no form's data."""
        self.assert_challenged(self._create("media", self.link))
        path = os.path.join(
            settings.PROJECT_ROOT,
            "apps",
            "main",
            "tests",
            "fixtures",
            "transportation",
            "screenshot.png",
        )

        self._add_form_metadata(self.xform, "media", "screenshot.png", path)

        self.assertIn("screenshot.png", self._media_values())

    def test_a_media_url_is_not_challenged(self):
        """A URL row points elsewhere and serves no form's data."""
        self.assert_challenged(self._create("media", self.link))

        response = self._create("media", self.media_url)

        self.assertEqual(response.status_code, 201, response.data)
        self.assertIn(self.media_url, self._media_values())

    def test_turning_a_url_row_into_a_link_is_challenged(self):
        """A PATCH without the type reads the type the row already has."""
        MetaData.media_add_uri(self.xform, self.media_url)
        row = MetaData.objects.get(data_type="media", data_value=self.media_url)

        response = self._update(row, {"data_value": self.link}, method="patch")

        self.assert_challenged(response)
        row.refresh_from_db()
        self.assertEqual(row.data_value, self.media_url)

    def _entity_list(self, project):
        return EntityList.objects.create(name="trees", project=project)

    def test_linking_an_entity_list_is_challenged(self):
        """The media download serves an entity list link as well."""
        link = f"entity_list {self._entity_list(self.project).pk} trees"

        response = self._create("media", link)

        self.assert_challenged(response)
        self.assertNotIn(link, self._media_values())

    def test_turning_a_url_row_into_an_entity_list_link_is_challenged(self):
        """A PATCH without the type is validated and gated as a media row."""
        MetaData.media_add_uri(self.xform, self.media_url)
        row = MetaData.objects.get(data_type="media", data_value=self.media_url)
        link = f"entity_list {self._entity_list(self.project).pk} trees"

        response = self._update(row, {"data_value": link}, method="patch")

        self.assert_challenged(response)
        row.refresh_from_db()
        self.assertEqual(row.data_value, self.media_url)

    def test_a_patch_cannot_link_data_the_user_cannot_manage(self):
        """Without the type, the link target is still checked. The grant makes
        sure that the check, not the gate, refuses it."""
        alice = self._user("alice")
        alices_project = Project.objects.create(
            name="alice's", organization=alice, created_by=alice
        )
        self.assertFalse(ManagerRole.user_has_role(self.user, alices_project))
        MetaData.media_add_uri(self.xform, self.media_url)
        row = MetaData.objects.get(data_type="media", data_value=self.media_url)
        link = f"entity_list {self._entity_list(alices_project).pk} trees"
        grant = self._grant()

        response = self._update(
            row, {"data_value": link}, self._with_grant(grant), method="patch"
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.assert_unspent(grant)
        row.refresh_from_db()
        self.assertEqual(row.data_value, self.media_url)

    def test_rewriting_a_link_is_not_challenged(self):
        """A row that already links to the form publishes nothing new."""
        response = self._create("media", self.link, self._with_grant(self._grant()))
        self.assertEqual(response.status_code, 201, response.data)
        row = MetaData.objects.get(pk=response.data["id"])

        response = self._update(row, {"data_type": "media", "data_value": self.link})

        self.assertEqual(response.status_code, 200, response.data)
        row.refresh_from_db()
        self.assertEqual(row.data_value, self.link)


@gating(GATE_PUBLISH_DATA)
class TestHiddenPublicLinkGate(MetaDataGateTestCase):
    """A form can have more than one public link row. The reader takes the
    first in primary key order, so an off row can hide an on row."""

    audience = GATE_PUBLISH_DATA

    def setUp(self):
        super().setUp()
        content_type = ContentType.objects.get_for_model(XForm)
        self.hiding, self.hidden = (
            MetaData.objects.create(
                content_type=content_type,
                object_id=self.xform.pk,
                data_type="public_link",
                data_value=value,
            )
            for value in ("False", "True")
        )
        self.assertLess(self.hiding.pk, self.hidden.pk)
        self.assertFalse(MetaData.public_link(self.xform))

    def test_retyping_the_hiding_row_is_challenged(self):
        """Retyping the off row would uncover the on row, so it answers 401 and
        stays."""
        response = self._update(
            self.hiding, {"data_type": "data_license", "data_value": "CC-BY"}
        )

        self.assert_challenged(response)
        self.hiding.refresh_from_db()
        self.assertEqual(self.hiding.data_type, "public_link")
        self.assertFalse(MetaData.public_link(self.xform))

    def test_deleting_the_hiding_row_is_challenged(self):
        """Deleting the off row would uncover the on row, so it answers 401 and
        stays."""
        response = self._destroy(self.hiding)

        self.assert_challenged(response)
        self.assertTrue(MetaData.objects.filter(pk=self.hiding.pk).exists())
        self.assertFalse(MetaData.public_link(self.xform))

    def test_a_grant_lets_the_hiding_row_go(self):
        """A grant deletes the off row, which turns the hidden link on."""
        grant = self._grant()

        response = self._destroy(self.hiding, self._with_grant(grant))

        self.assertEqual(response.status_code, 204)
        self.assertTrue(MetaData.public_link(self.xform))
        self.assert_spent(grant)

    def test_deleting_the_hidden_row_is_not_challenged(self):
        """Deleting the hidden on row needs no grant and leaves the link off."""
        self.assert_challenged(self._destroy(self.hiding))

        response = self._destroy(self.hidden)

        self.assertEqual(response.status_code, 204)
        self.assertFalse(MetaData.objects.filter(pk=self.hidden.pk).exists())
        self.assertFalse(MetaData.public_link(self.xform))

    def test_retyping_the_hidden_row_is_not_challenged(self):
        """Retyping the hidden on row needs no grant and leaves the link off."""
        self.assert_challenged(self._destroy(self.hiding))

        response = self._update(
            self.hidden, {"data_type": "data_license", "data_value": "CC-BY"}
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(MetaData.public_link(self.xform))


@gating(GATE_CHANGE_WEBHOOK)
class TestTextItSettingsGate(MetaDataGateTestCase):
    """A form's TextIt service posts submissions with the token and contacts
    in its metadata, the same reach the webhook gate protects."""

    audience = GATE_CHANGE_WEBHOOK

    def setUp(self):
        super().setUp()
        self.assertIsNone(MetaData.textit(self.xform))

    def test_setting_textit_is_challenged(self):
        """The 401 names the audience and nothing is stored."""
        response = self._create(TEXTIT, TEXTIT_SETTINGS)

        self.assert_challenged(response)
        self.assertIsNone(MetaData.textit(self.xform))

    def test_a_grant_lets_textit_be_set(self):
        """With a grant the settings are stored."""
        grant = self._grant()

        response = self._create(TEXTIT, TEXTIT_SETTINGS, self._with_grant(grant))

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(MetaData.textit(self.xform), TEXTIT_SETTINGS)
        self.assert_spent(grant)

    def test_changing_textit_is_challenged(self):
        """An update to other settings is gated and leaves them as they
        were."""
        MetaData.textit(self.xform, data_value=TEXTIT_SETTINGS)
        metadata = MetaData.objects.get(data_type=TEXTIT)

        response = self._update(
            metadata, {"data_type": TEXTIT, "data_value": OTHER_TEXTIT_SETTINGS}
        )

        self.assert_challenged(response)
        self.assertEqual(MetaData.textit(self.xform), TEXTIT_SETTINGS)

    def test_writing_back_the_same_settings_is_not_challenged(self):
        """Unchanged settings send nothing anywhere new."""
        MetaData.textit(self.xform, data_value=TEXTIT_SETTINGS)
        metadata = MetaData.objects.get(data_type=TEXTIT)
        self.assert_challenged(
            self._update(
                metadata, {"data_type": TEXTIT, "data_value": OTHER_TEXTIT_SETTINGS}
            )
        )

        response = self._update(
            metadata, {"data_type": TEXTIT, "data_value": TEXTIT_SETTINGS}
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(MetaData.textit(self.xform), TEXTIT_SETTINGS)


def _rows(xform, data_type, values):
    """A metadata row of ``data_type`` on ``xform`` for each of ``values``, in
    primary key order."""
    content_type = ContentType.objects.get_for_model(XForm)
    return [
        MetaData.objects.create(
            content_type=content_type,
            object_id=xform.pk,
            data_type=data_type,
            data_value=value,
        )
        for value in values
    ]


@gating(GATE_CHANGE_WEBHOOK)
class TestHiddenTextItGate(MetaDataGateTestCase):
    """A form can have more than one TextIt row. The reader takes the first in
    primary key order, so a change to that row can make the settings of
    another row apply."""

    audience = GATE_CHANGE_WEBHOOK

    def setUp(self):
        super().setUp()
        self.first, self.hidden = _rows(
            self.xform, TEXTIT, (TEXTIT_SETTINGS, OTHER_TEXTIT_SETTINGS)
        )
        self.assertLess(self.first.pk, self.hidden.pk)
        self.assertEqual(MetaData.textit(self.xform), TEXTIT_SETTINGS)

    def test_retyping_the_first_row_is_challenged(self):
        """Retyping the first row would apply the hidden settings, so it answers 401."""
        response = self._update(
            self.first, {"data_type": "data_license", "data_value": "CC-BY"}
        )

        self.assert_challenged(response)
        self.first.refresh_from_db()
        self.assertEqual(self.first.data_type, TEXTIT)
        self.assertEqual(MetaData.textit(self.xform), TEXTIT_SETTINGS)

    def test_deleting_the_first_row_is_challenged(self):
        """Deleting the first row would apply the hidden settings, so it answers 401."""
        response = self._destroy(self.first)

        self.assert_challenged(response)
        self.assertTrue(MetaData.objects.filter(pk=self.first.pk).exists())
        self.assertEqual(MetaData.textit(self.xform), TEXTIT_SETTINGS)

    def test_a_grant_lets_the_first_row_go(self):
        """A grant deletes the first row, which makes the hidden settings apply."""
        grant = self._grant()

        response = self._destroy(self.first, self._with_grant(grant))

        self.assertEqual(response.status_code, 204)
        self.assertEqual(MetaData.textit(self.xform), OTHER_TEXTIT_SETTINGS)
        self.assert_spent(grant)

    def test_deleting_the_hidden_row_is_not_challenged(self):
        """The first row still applies, so nothing sends anywhere new."""
        self.assert_challenged(self._destroy(self.first))

        response = self._destroy(self.hidden)

        self.assertEqual(response.status_code, 204)
        self.assertFalse(MetaData.objects.filter(pk=self.hidden.pk).exists())
        self.assertEqual(MetaData.textit(self.xform), TEXTIT_SETTINGS)

    def test_retyping_the_hidden_row_is_not_challenged(self):
        """Retyping the hidden row needs no grant, and the first row still applies."""
        self.assert_challenged(self._destroy(self.first))

        response = self._update(
            self.hidden, {"data_type": "data_license", "data_value": "CC-BY"}
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(MetaData.textit(self.xform), TEXTIT_SETTINGS)


@gating(GATE_PUBLISH_DATA, GATE_CHANGE_WEBHOOK)
class TestFirstRowWritesLockTheForm(MetaDataGateTestCase):
    """The gates on public link and TextIt rows read the other rows of the
    form. Two writes that each read the other's row before it changes could
    both pass. Each write locks the form row before the check and holds the
    lock until the write."""

    def assert_form_locked_before_write(self, queries, write):
        """The form row is locked ``FOR UPDATE`` before the ``write``
        statement."""
        statements = [query["sql"] for query in queries.captured_queries]
        locks = [
            index
            for index, sql in enumerate(statements)
            if 'FROM "logger_xform"' in sql and "FOR UPDATE" in sql
        ]
        writes = [
            index for index, sql in enumerate(statements) if sql.startswith(write)
        ]
        self.assertTrue(locks, "The form row is not locked.")
        self.assertTrue(writes, f"No {write} statement.")
        self.assertLess(locks[0], writes[0])

    def test_a_create_locks_the_form(self):
        """A create locks the form row before it inserts the metadata row."""
        with CaptureQueriesContext(connection) as queries:
            response = self._create("public_link", "False")

        self.assertEqual(response.status_code, 201, response.data)
        self.assert_form_locked_before_write(queries, 'INSERT INTO "main_metadata"')

    def test_a_create_locks_the_project_before_the_form(self):
        """The write saves the form, which writes its project's row, so it
        takes the project first, as a project update does."""
        with CaptureQueriesContext(connection) as queries:
            response = self._create("public_link", "False")

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(
            project_and_form_locks(queries),
            [
                ("logger_project", self.xform.project_id),
                ("logger_xform", self.xform.pk),
            ],
        )

    def test_an_update_locks_the_form(self):
        """An update locks the form row before it writes the metadata row."""
        (row,) = _rows(self.xform, "public_link", ("False",))

        with CaptureQueriesContext(connection) as queries:
            response = self._update(
                row, {"data_type": "public_link", "data_value": "False"}
            )

        self.assertEqual(response.status_code, 200, response.data)
        self.assert_form_locked_before_write(queries, 'UPDATE "main_metadata"')

    def test_a_delete_locks_the_form(self):
        """A delete locks the form row before it deletes the public link row."""
        (row,) = _rows(self.xform, "public_link", ("False",))

        with CaptureQueriesContext(connection) as queries:
            response = self._destroy(row)

        self.assertEqual(response.status_code, 204)
        self.assert_form_locked_before_write(queries, 'DELETE FROM "main_metadata"')

    def test_a_textit_delete_locks_the_form(self):
        """A delete locks the form row before it deletes the TextIt row."""
        (row,) = _rows(self.xform, TEXTIT, (TEXTIT_SETTINGS,))

        with CaptureQueriesContext(connection) as queries:
            response = self._destroy(row)

        self.assertEqual(response.status_code, 204)
        self.assert_form_locked_before_write(queries, 'DELETE FROM "main_metadata"')

    @override_settings(STEP_UP={"MODE": "local", "ACTIONS": []})
    def test_an_update_takes_no_lock_where_nothing_is_gated(self):
        """No gate reads the other rows, so nothing needs the lock."""
        (row,) = _rows(self.xform, "public_link", ("False",))

        with CaptureQueriesContext(connection) as queries:
            response = self._update(
                row, {"data_type": "public_link", "data_value": "True"}
            )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(
            any("FOR UPDATE" in query["sql"] for query in queries.captured_queries)
        )

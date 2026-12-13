# -*- coding: utf-8 -*-
"""
Tests for the step-up gates on transferring a project or moving a form to
another account, on weakening a form's protection, and on publishing a form's
data by moving it into a public project or by opening an open-data link to it.
"""

import json
import os
from unittest.mock import patch

from django.conf import settings
from django.db import connection
from django.shortcuts import get_object_or_404
from django.test.utils import CaptureQueriesContext, override_settings

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from kombu.exceptions import OperationalError
from oidc.stepup_grants import spend_grant

from onadata.apps.api.tools import add_user_to_organization
from onadata.apps.api.viewsets.open_data_viewset import OpenDataViewSet
from onadata.apps.api.viewsets.project_viewset import ProjectViewSet
from onadata.apps.api.viewsets.xform_viewset import XFormViewSet
from onadata.apps.logger.models import OpenData, Project, XForm
from onadata.apps.logger.models.open_data import get_or_create_opendata
from onadata.libs.models.share_project import ShareProject
from onadata.libs.permissions import EditorRole, OwnerRole
from onadata.libs.stepup.policy import (
    GATE_DISABLE_FORM_ENCRYPTION,
    GATE_FORM_REQUIRE_AUTH,
    GATE_PUBLISH_DATA,
    GATE_SHARE_FORM_ADMIN,
    GATE_TRANSFER_PROJECT,
)
from onadata.libs.test_utils.stepup import (
    StepUpGateTestCase,
    gating,
    project_and_form_locks,
)
from onadata.libs.utils.xform_utils import set_project_perms_to_xform_async

ONE_GATED_CHANGE = "one_gated_change_per_request"


class GateTestCase(StepUpGateTestCase):
    """Adds assertions for a request that makes two gated changes."""

    def assert_one_gated_change(self, response, audiences):
        """Refused before any grant was spent, naming every gated change."""
        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(response.data["error"], ONE_GATED_CHANGE)
        self.assertCountEqual(response.data["audiences"], audiences)

    def assert_unspent(self, grant):
        """The request left ``grant`` for a later one."""
        self.assertTrue(spend_grant(self.user.pk, self.audience, grant))

    def _patch_form(self, data, headers=None):
        view = XFormViewSet.as_view({"patch": "partial_update"})
        request = self.factory.patch(
            "/", data=data, **{**self.extra, **(headers or {})}
        )
        return view(request, pk=self.xform.pk)


@gating(GATE_TRANSFER_PROJECT)
class TestTransferProjectGate(GateTestCase):
    """Moving a project to another account hands that account's admins its
    forms and data, so a stolen session must not be able to do it."""

    audience = GATE_TRANSFER_PROJECT

    def setUp(self):
        super().setUp()
        self._project_create()
        self._org_create()
        self.org_user = self.organization.user
        self.org_url = f"http://testserver/api/v1/users/{self.org_user.username}"
        self.user_url = f"http://testserver/api/v1/users/{self.user.username}"
        self.assertEqual(self.project.organization, self.user)

    def _patch(self, data, headers=None):
        view = ProjectViewSet.as_view({"patch": "partial_update"})
        request = self.factory.patch(
            "/", data=data, **{**self.extra, **(headers or {})}
        )
        return view(request, pk=self.project.pk)

    def _owner(self):
        self.project.refresh_from_db()
        return self.project.organization

    def test_transferring_a_project_is_challenged(self):
        """Without a grant, a new owner answers 401 and the project stays with the
        user."""
        response = self._patch({"owner": self.org_url})

        self.assert_challenged(response)
        self.assertEqual(self._owner(), self.user)

    def test_a_full_update_transferring_a_project_is_challenged(self):
        """A full update writes ``owner`` too, without the transfer command."""
        view = ProjectViewSet.as_view({"put": "update"})
        data = {"name": "demo", "owner": self.org_url, "public": False}
        request = self.factory.put("/", data=data, **self.extra)

        response = view(request, pk=self.project.pk)

        self.assert_challenged(response)
        self.assertEqual(self._owner(), self.user)

    def test_a_grant_lets_the_transfer_through(self):
        """A grant moves the project to the organisation and is spent."""
        grant = self._grant()

        response = self._patch({"owner": self.org_url}, self._with_grant(grant))

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self._owner(), self.org_user)
        self.assert_spent(grant)

    def test_keeping_the_owner_is_not_challenged(self):
        """A PATCH that names the current owner needs no grant, so the rename is
        saved."""
        self.assert_challenged(self._patch({"owner": self.org_url}))

        response = self._patch({"owner": self.user_url, "name": "renamed"})

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self._owner(), self.user)
        self.assertEqual(self.project.name, "renamed")

    def test_keeping_an_organisation_owner_leaves_member_roles(self):
        """Only a transfer resets the roles of the organisation members."""
        self._project_create({"name": "org project", "owner": self.org_url})
        self.assertEqual(self.project.organization, self.org_user)
        alice = self._user("alice")
        add_user_to_organization(self.organization, alice)
        ShareProject(self.project, "alice", EditorRole.name).save()
        self.assertTrue(EditorRole.user_has_role(alice, self.project))

        response = self._patch({"owner": self.org_url, "name": "renamed"})

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self._owner(), self.org_user)
        self.assertEqual(self.project.name, "renamed")
        self.assertTrue(EditorRole.user_has_role(alice, self.project))

    def test_a_name_taken_in_the_new_account_keeps_the_grant(self):
        """The clash is found before the gate, so nothing is spent and the
        new account gets no role on the project."""
        Project.objects.create(
            name="DEMO", organization=self.org_user, created_by=self.user
        )
        self.assertFalse(OwnerRole.user_has_role(self.org_user, self.project))
        grant = self._grant()

        response = self._patch({"owner": self.org_url}, self._with_grant(grant))

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("name", response.data)
        self.assert_unspent(grant)
        self.assertEqual(self._owner(), self.user)
        self.assertFalse(OwnerRole.user_has_role(self.org_user, self.project))

    def test_a_renaming_transfer_does_not_clash_on_the_old_name(self):
        """The new account has a project under the old name only. The
        transfer writes the new owner and the new name in one save, so the
        old name never lands there."""
        Project.objects.create(
            name="demo", organization=self.org_user, created_by=self.user
        )
        self.assertEqual(self.project.name, "demo")
        grant = self._grant()

        response = self._patch(
            {"owner": self.org_url, "name": "renamed"}, self._with_grant(grant)
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self._owner(), self.org_user)
        self.assertEqual(self.project.name, "renamed")
        self.assert_spent(grant)

    def test_a_transfer_without_permission_hides_the_names_there(self):
        """A caller who cannot add projects to an account gets the permission
        error, whether or not the name is taken there. The stored name differs
        in case, so DRF's exact unique-together check does not answer first."""
        alice = self._user("alice")
        Project.objects.create(name="SECRET", organization=alice, created_by=alice)
        self.assertTrue(
            Project.objects.filter(name__iexact="secret", organization=alice).exists()
        )
        alice_url = f"http://testserver/api/v1/users/{alice.username}"

        response = self._patch({"owner": alice_url, "name": "Secret"})

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("owner", response.data)
        self.assertIn("You do not have permission", str(response.data["owner"]))
        self.assertNotIn("name", response.data)
        self.assertEqual(self._owner(), self.user)
        self.assertEqual(self.project.name, "demo")

    def test_a_failed_transfer_leaves_no_permissions(self):
        """The new owner's role is written before the transfer runs, so a
        failing transfer must take it back."""
        with patch(
            "onadata.libs.serializers.project_serializer.call_command",
            side_effect=RuntimeError("transfer failed"),
        ):
            with self.assertRaises(RuntimeError):
                self._patch({"owner": self.org_url}, self._with_grant(self._grant()))

        self.assertEqual(self._owner(), self.user)
        self.assertFalse(OwnerRole.user_has_role(self.org_user, self.project))

    @gating(GATE_TRANSFER_PROJECT, GATE_PUBLISH_DATA)
    def test_a_transfer_that_also_publishes_is_refused_whole(self):
        """A transfer that also makes the project public answers 400 and changes
        nothing."""
        grant = self._grant()

        response = self._patch(
            {"name": "renamed", "owner": self.org_url, "public": True},
            self._with_grant(grant),
        )

        self.assert_one_gated_change(
            response, [GATE_TRANSFER_PROJECT, GATE_PUBLISH_DATA]
        )
        self.assert_unspent(grant)
        self.assertEqual(self._owner(), self.user)
        self.assertEqual(self.project.name, "demo")
        self.assertFalse(self.project.shared)


@gating(GATE_FORM_REQUIRE_AUTH)
class TestFormRequireAuthGate(GateTestCase):
    """A form that stops requiring authentication can be downloaded and
    submitted to by anyone, so a stolen session must not be able to drop it."""

    audience = GATE_FORM_REQUIRE_AUTH

    def setUp(self):
        super().setUp()
        self._publish_xls_form_to_project()
        self._set_require_auth(True)

    def _set_require_auth(self, value):
        XForm.objects.filter(pk=self.xform.pk).update(require_auth=value)
        self.assertEqual(self._require_auth(), value)

    def _require_auth(self):
        self.xform.refresh_from_db()
        return self.xform.require_auth

    def test_turning_off_require_auth_is_challenged(self):
        """Without a grant, turning off ``require_auth`` answers 401 and the value stays
        on."""
        response = self._patch_form({"require_auth": False})

        self.assert_challenged(response)
        self.assertTrue(self._require_auth())

    def test_a_grant_lets_require_auth_off(self):
        """A grant turns off ``require_auth`` and is spent."""
        grant = self._grant()

        response = self._patch_form({"require_auth": False}, self._with_grant(grant))

        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(self._require_auth())
        self.assert_spent(grant)

    def test_turning_on_require_auth_is_not_challenged(self):
        """Turning on ``require_auth`` needs no grant, but turning it off does."""
        self.assert_challenged(self._patch_form({"require_auth": False}))
        self._set_require_auth(False)

        response = self._patch_form({"require_auth": True})

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(self._require_auth())

    def test_keeping_require_auth_on_is_not_challenged(self):
        """A PATCH that keeps ``require_auth`` on needs no grant, so the edit is
        saved."""
        self.assert_challenged(self._patch_form({"require_auth": False}))

        response = self._patch_form({"require_auth": True, "description": "renamed"})

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(self._require_auth())
        self.assertEqual(self.xform.description, "renamed")

    @gating(GATE_FORM_REQUIRE_AUTH, GATE_PUBLISH_DATA)
    def test_dropping_require_auth_while_publishing_is_refused_whole(self):
        """Turning off ``require_auth`` and publishing data at once answers 400 and
        changes nothing."""
        grant = self._grant()

        response = self._patch_form(
            {"require_auth": False, "public_data": True}, self._with_grant(grant)
        )

        self.assert_one_gated_change(
            response, [GATE_FORM_REQUIRE_AUTH, GATE_PUBLISH_DATA]
        )
        self.assert_unspent(grant)
        self.assertTrue(self._require_auth())
        self.assertFalse(self.xform.shared_data)


@gating(GATE_SHARE_FORM_ADMIN)
class TestFormCreatorGate(GateTestCase):
    """The creator of a form is made its owner when the project's
    permissions are applied to the form again, so a change of creator
    appoints an owner."""

    audience = GATE_SHARE_FORM_ADMIN

    def setUp(self):
        super().setUp()
        self._publish_xls_form_to_project()
        self.alice = self._user("alice")
        self.assertEqual(self.xform.created_by, self.user)

    def _set_creator(self, user, headers=None):
        return self._patch_form(
            {"created_by": f"http://testserver/api/v1/users/{user.username}"},
            headers,
        )

    def _creator(self):
        self.xform.refresh_from_db()
        return self.xform.created_by

    def test_changing_the_creator_is_challenged(self):
        """Without a grant, a new ``created_by`` answers 401 and the creator stays."""
        response = self._set_creator(self.alice)

        self.assert_challenged(response)
        self.assertEqual(self._creator(), self.user)

    def test_a_grant_lets_the_creator_change(self):
        """A grant sets the new creator and is spent."""
        grant = self._grant()

        response = self._set_creator(self.alice, self._with_grant(grant))

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self._creator(), self.alice)
        self.assert_spent(grant)

    def test_keeping_the_creator_is_not_challenged(self):
        """A PATCH that names the current creator needs no grant."""
        self.assert_challenged(self._set_creator(self.alice))

        response = self._set_creator(self.user)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self._creator(), self.user)


@gating(GATE_DISABLE_FORM_ENCRYPTION)
class TestDisableFormEncryptionGate(GateTestCase):
    """Turning encryption off stores the next submissions readable, so a
    stolen session must not be able to do it."""

    audience = GATE_DISABLE_FORM_ENCRYPTION

    def setUp(self):
        super().setUp()
        self._publish_xls_form_to_project()
        self._encrypt_xform(self.xform, self._create_kms_key(self.user))
        self.assertTrue(self._encrypted())
        self.assertTrue(self.xform.is_managed)
        self.assertEqual(self.xform.num_of_submissions, 0)

    def _encrypted(self):
        self.xform.refresh_from_db()
        return self.xform.encrypted

    def test_disabling_encryption_is_challenged(self):
        """Without a grant, turning off encryption answers 401 and the form stays
        encrypted."""
        response = self._patch_form({"enable_kms_encryption": False})

        self.assert_challenged(response)
        self.assertTrue(self._encrypted())

    def test_a_grant_lets_encryption_off(self):
        """A grant turns off encryption and is spent."""
        grant = self._grant()

        response = self._patch_form(
            {"enable_kms_encryption": False}, self._with_grant(grant)
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertFalse(self._encrypted())
        self.assert_spent(grant)

    def test_enabling_encryption_is_not_challenged(self):
        """Turning on encryption needs no grant, but turning it off does."""
        self.assert_challenged(self._patch_form({"enable_kms_encryption": False}))

        response = self._patch_form({"enable_kms_encryption": True})

        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(self._encrypted())

    def test_a_form_with_submissions_is_not_challenged(self):
        """Encryption stays on for a form with submissions, so the refusal
        that follows must not cost the grant."""
        self.assert_challenged(self._patch_form({"enable_kms_encryption": False}))
        XForm.objects.filter(pk=self.xform.pk).update(num_of_submissions=1)
        grant = self._grant()

        response = self._patch_form(
            {"enable_kms_encryption": False}, self._with_grant(grant)
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("already has submissions", str(response.data))
        self.assert_unspent(grant)
        self.assertTrue(self._encrypted())

    def test_moving_the_version_off_its_key_first_is_still_challenged(self):
        """The write looks up the managed key of the version it saves, so
        restoring the keyed version while turning encryption off is gated even
        when the stored version has no key."""
        keyed_version = self.xform.version
        response = self._patch_form({"version": "unkeyed"})
        self.assertEqual(response.status_code, 200, response.data)
        self.assertTrue(self._encrypted())
        self.assertFalse(self.xform.kms_keys.filter(version="unkeyed").exists())

        response = self._patch_form(
            {"version": keyed_version, "enable_kms_encryption": False}
        )

        self.assert_challenged(response)
        self.assertTrue(self._encrypted())

    def test_moving_the_version_off_its_key_while_disabling_keeps_the_grant(self):
        """The write refuses to turn off encryption for a version with no
        managed key, so that refusal must not cost the grant."""
        grant = self._grant()

        response = self._patch_form(
            {"version": "unkeyed", "enable_kms_encryption": False},
            self._with_grant(grant),
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("not via managed keys", str(response.data))
        self.assert_unspent(grant)
        self.assertTrue(self._encrypted())


def _new_public_key():
    """A PEM RSA public key, as a client sends it."""
    private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    return (
        private_key.public_key()
        .public_bytes(
            serialization.Encoding.PEM,
            serialization.PublicFormat.SubjectPublicKeyInfo,
        )
        .decode()
    )


@gating(GATE_DISABLE_FORM_ENCRYPTION)
class TestReplaceFormKeyGate(GateTestCase):
    """A new public key on an encrypted form encrypts the next submissions for
    whoever holds its private key. For a stolen session, that is the same as
    turning encryption off."""

    audience = GATE_DISABLE_FORM_ENCRYPTION

    def setUp(self):
        super().setUp()
        self._publish_xls_form_to_project()
        self.first_key = _new_public_key()
        response = self._patch_form({"public_key": self.first_key})
        self.assertEqual(response.status_code, 200, response.data)
        self.xform.refresh_from_db()
        self.assertTrue(self.xform.encrypted)
        self.assertFalse(self.xform.is_managed)
        self.stored_key = self.xform.public_key
        self.assertTrue(self.stored_key)

    def _key(self):
        self.xform.refresh_from_db()
        return self.xform.public_key

    def test_replacing_the_key_is_challenged(self):
        """Without a grant, a new key answers 401 and the form keeps its key."""
        response = self._patch_form({"public_key": _new_public_key()})

        self.assert_challenged(response)
        self.assertEqual(self._key(), self.stored_key)
        self.assertIn(self.stored_key, self.xform.xml)

    def test_a_grant_lets_the_key_change(self):
        """A grant puts the new key on the form and is spent."""
        grant = self._grant()

        response = self._patch_form(
            {"public_key": _new_public_key()}, self._with_grant(grant)
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertNotEqual(self._key(), self.stored_key)
        self.assertTrue(self.xform.encrypted)
        self.assert_spent(grant)

    def test_sending_the_same_key_is_not_challenged(self):
        """Only a different key is gated."""
        self.assert_challenged(self._patch_form({"public_key": _new_public_key()}))

        response = self._patch_form({"public_key": self.first_key})

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self._key(), self.stored_key)

    def test_the_same_key_in_another_layout_is_not_challenged(self):
        """Line ends do not make a new key."""
        self.assert_challenged(self._patch_form({"public_key": _new_public_key()}))
        crlf_key = self.first_key.replace("\n", "\r\n")
        self.assertNotEqual(crlf_key, self.first_key)

        response = self._patch_form({"public_key": crlf_key})

        self.assertEqual(response.status_code, 200, response.data)

    def test_the_key_of_a_form_with_no_public_key_field_is_not_a_new_key(self):
        """A form published with a key in its settings holds the key in its
        form JSON only."""
        XForm.objects.filter(pk=self.xform.pk).update(public_key="")
        self.xform.refresh_from_db()
        self.assertTrue(self.xform.encrypted)
        self.assertEqual(self.xform.public_key, "")
        self.assertEqual(self.xform.json_dict()["public_key"], self.stored_key)
        self.assert_challenged(self._patch_form({"public_key": _new_public_key()}))

        response = self._patch_form({"public_key": self.first_key})

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self._key(), self.stored_key)

    def test_a_new_key_while_disabling_encryption_keeps_the_grant(self):
        """The write refuses to turn off encryption that is not managed, so
        that refusal must not cost the grant."""
        grant = self._grant()

        response = self._patch_form(
            {"public_key": _new_public_key(), "enable_kms_encryption": False},
            self._with_grant(grant),
        )

        self.assertEqual(response.status_code, 400, response.data)
        self.assertIn("not via managed keys", str(response.data))
        self.assert_unspent(grant)
        self.assertEqual(self._key(), self.stored_key)


@gating(GATE_PUBLISH_DATA)
class TestMoveFormIntoPublicProjectGate(GateTestCase):
    """A private form moved into a public project becomes public, data
    included, so a stolen session must not be able to move it there."""

    audience = GATE_PUBLISH_DATA

    def setUp(self):
        super().setUp()
        self._publish_xls_form_to_project()
        self.private_project = self.project
        self.assertFalse(self.xform.shared)
        self.assertFalse(self.xform.shared_data)
        self.public_project = self._public_project("open")

    def _public_project(self, name, owner_url=None):
        extra = {"owner": owner_url} if owner_url else {}
        self._project_create({"name": name, **extra})
        Project.objects.filter(pk=self.project.pk).update(shared=True)
        self.project.refresh_from_db()
        self.assertTrue(self.project.shared)
        return self.project

    def _move(self, project, headers=None):
        view = ProjectViewSet.as_view({"post": "forms"})
        request = self.factory.post(
            "/",
            data={"formid": self.xform.pk},
            **{**self.extra, **(headers or {})},
        )
        return view(request, pk=project.pk)

    def _reload(self):
        self.xform.refresh_from_db()

    def test_moving_a_private_form_into_a_public_project_is_challenged(self):
        """Without a grant, the move answers 401 and the form and its data stay
        private."""
        response = self._move(self.public_project)

        self.assert_challenged(response)
        self._reload()
        self.assertEqual(self.xform.project, self.private_project)
        self.assertFalse(self.xform.shared_data)

    def test_a_grant_lets_the_form_move(self):
        """A grant moves the form into the public project, shares its data and is
        spent."""
        grant = self._grant()

        response = self._move(self.public_project, self._with_grant(grant))

        self.assertEqual(response.status_code, 201, response.data)
        self._reload()
        self.assertEqual(self.xform.project, self.public_project)
        self.assertTrue(self.xform.shared_data)
        self.assert_spent(grant)

    def test_moving_into_a_private_project_is_not_challenged(self):
        """A move into a private project needs no grant and keeps the data private."""
        self.assert_challenged(self._move(self.public_project))
        self._project_create({"name": "closed"})
        closed = self.project
        self.assertFalse(closed.shared)

        response = self._move(closed)

        self.assertEqual(response.status_code, 201, response.data)
        self._reload()
        self.assertEqual(self.xform.project, closed)
        self.assertFalse(self.xform.shared_data)

    def test_moving_a_public_form_is_not_challenged(self):
        """A form that is already public moves into a public project without a grant."""
        self.assert_challenged(self._move(self.public_project))
        XForm.objects.filter(pk=self.xform.pk).update(shared=True, shared_data=True)

        response = self._move(self.public_project)

        self.assertEqual(response.status_code, 201, response.data)
        self._reload()
        self.assertEqual(self.xform.project, self.public_project)

    def test_the_move_itself_makes_the_form_public(self):
        """The visibility changes under the move's locks, not in the queued
        permission task."""
        with patch("onadata.apps.api.tools.set_project_perms_to_xform_async") as task:
            response = self._move(self.public_project, self._with_grant(self._grant()))

        self.assertEqual(response.status_code, 201, response.data)
        task.delay.assert_called_once()
        self._reload()
        self.assertTrue(self.xform.shared)
        self.assertTrue(self.xform.shared_data)

    def test_the_queued_task_keeps_a_later_unpublish(self):
        """A public form moves without a grant. An unpublish that commits
        before the queued task runs stays: the task does not publish the form
        again."""
        XForm.objects.filter(pk=self.xform.pk).update(shared=True, shared_data=True)
        with patch("onadata.apps.api.tools.set_project_perms_to_xform_async") as task:
            response = self._move(self.public_project)
        self.assertEqual(response.status_code, 201, response.data)
        XForm.objects.filter(pk=self.xform.pk).update(shared=False, shared_data=False)

        args, kwargs = task.delay.call_args
        set_project_perms_to_xform_async(*args, **kwargs)

        self._reload()
        self.assertEqual(self.xform.project, self.public_project)
        self.assertFalse(self.xform.shared)
        self.assertFalse(self.xform.shared_data)

    def test_the_synchronous_fallback_leaves_visibility_alone(self):
        """Without a broker the permissions apply in the request, after the
        move's locks are gone, so they skip the visibility too."""
        with patch(
            "onadata.apps.api.tools.set_project_perms_to_xform_async.delay",
            side_effect=OperationalError,
        ), patch("onadata.apps.api.tools.set_project_perms_to_xform") as fallback:
            response = self._move(self.public_project, self._with_grant(self._grant()))

        self.assertEqual(response.status_code, 201, response.data)
        fallback.assert_called_once()
        self.assertEqual(fallback.call_args.kwargs, {"set_visibility": False})

    def test_an_invalid_move_keeps_the_grant(self):
        """The id_string check comes first, so a clash does not spend it."""
        self.assert_challenged(self._move(self.public_project))
        private_xform = self.xform
        self._org_create()
        org_url = f"http://testserver/api/v1/users/{self.organization.user.username}"
        org_project = self._public_project("org open", owner_url=org_url)
        self._publish_xls_form_to_project()
        self.assertEqual(self.xform.id_string, private_xform.id_string)
        self.xform = private_xform
        grant = self._grant()

        response = self._move(org_project, self._with_grant(grant))

        self.assertEqual(response.status_code, 400, response.data)
        self.assert_unspent(grant)
        self._reload()
        self.assertEqual(self.xform.project, self.private_project)
        self.assertFalse(self.xform.shared_data)

    def _publish_a_copy_in_the_public_project(self):
        """The same XLSForm in the public project of the same account. It gets
        another id_string but keeps the sms_id_string of the form."""
        private_xform = self.xform
        self.project = self.public_project
        self._publish_xls_form_to_project()
        copy = self.xform
        self.xform = private_xform
        self.assertEqual(copy.project, self.public_project)
        self.assertEqual(copy.user, self.xform.user)
        self.assertNotEqual(copy.id_string, self.xform.id_string)
        self.assertEqual(copy.sms_id_string, self.xform.sms_id_string)

    def test_a_move_onto_a_taken_sms_id_string_keeps_the_grant(self):
        """The database refuses a second form with the same sms_id_string in a
        project. That check comes before the gate, so the clash does not spend
        the grant."""
        self._publish_a_copy_in_the_public_project()
        grant = self._grant()

        response = self._move(self.public_project, self._with_grant(grant))

        self.assertEqual(response.status_code, 400, response.data)
        self.assert_unspent(grant)
        self._reload()
        self.assertEqual(self.xform.project, self.private_project)

    def test_an_update_onto_a_taken_sms_id_string_keeps_the_grant(self):
        """The same clash, named in an update, is refused before the gate."""
        self._publish_a_copy_in_the_public_project()
        grant = self._grant()

        response = self._patch_project(self.public_project, self._with_grant(grant))

        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(
            str(response.data["project"][0]),
            "A form with the same id_string or sms_id_string already exists "
            "in this project.",
        )
        self.assert_unspent(grant)
        self._reload()
        self.assertEqual(self.xform.project, self.private_project)

    def _move_a_stale_public_copy(self, project):
        """Move the form as loaded while public, after an unpublish commits.
        The patch hands the move that loaded copy."""
        XForm.objects.filter(pk=self.xform.pk).update(shared=True, shared_data=True)
        stale = XForm.objects.get(pk=self.xform.pk)
        XForm.objects.filter(pk=self.xform.pk).update(shared=False, shared_data=False)
        self.assertTrue(stale.shared_data)

        def load(model, **kwargs):
            return stale if model is XForm else get_object_or_404(model, **kwargs)

        with patch("onadata.apps.api.tools.get_object_or_404", side_effect=load):
            return self._move(project)

    def test_the_move_reads_the_form_on_the_locked_row(self):
        """The check sees the form private, as it is once locked."""
        response = self._move_a_stale_public_copy(self.public_project)

        self.assert_challenged(response)
        self._reload()
        self.assertEqual(self.xform.project, self.private_project)
        self.assertFalse(self.xform.shared)
        self.assertFalse(self.xform.shared_data)

    @override_settings(STEP_UP={"MODE": "local", "ACTIONS": []})
    def test_a_move_writes_only_the_fields_it_changes(self):
        """Where nothing is gated the form is not locked, so the save must
        not write back the visibility of the loaded copy."""
        self._project_create({"name": "closed"})
        closed = self.project
        self.assertFalse(closed.shared)

        response = self._move_a_stale_public_copy(closed)

        self.assertEqual(response.status_code, 201, response.data)
        self._reload()
        self.assertEqual(self.xform.project, closed)
        self.assertFalse(self.xform.shared)
        self.assertFalse(self.xform.shared_data)

    def test_the_move_reads_the_project_on_the_locked_row(self):
        """The check sees the destination public, as it is once locked, not
        as the view loaded it."""
        self._project_create({"name": "closed"})
        closed = self.project
        stale = Project.objects.get(pk=closed.pk)
        Project.objects.filter(pk=closed.pk).update(shared=True)
        self.assertFalse(stale.shared)

        with patch.object(ProjectViewSet, "get_object", return_value=stale):
            response = self._move(closed)

        self.assert_challenged(response)
        self._reload()
        self.assertEqual(self.xform.project, self.private_project)

    def test_a_move_locks_both_projects_before_the_form(self):
        """The form save writes the destination project's row. The move locks
        the projects first, as an update does, so the two cannot deadlock."""
        self._project_create({"name": "closed"})
        closed = self.project
        self.assertLess(self.private_project.pk, closed.pk)

        with CaptureQueriesContext(connection) as queries:
            response = self._move(closed)

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(
            project_and_form_locks(queries),
            [
                ("logger_project", self.private_project.pk),
                ("logger_project", closed.pk),
                ("logger_xform", self.xform.pk),
            ],
        )

    def _patch_project(self, project, headers=None):
        url = f"http://testserver/api/v1/projects/{project.pk}"
        return self._patch_form({"project": url}, headers)

    def test_moving_by_update_into_a_public_project_is_challenged(self):
        """The same account's public project, named in an update."""
        response = self._patch_project(self.public_project)

        self.assert_challenged(response)
        self._reload()
        self.assertEqual(self.xform.project, self.private_project)

    def test_a_grant_lets_the_update_move_the_form(self):
        """A grant lets an update move the form into the public project and is spent."""
        grant = self._grant()

        response = self._patch_project(self.public_project, self._with_grant(grant))

        self.assertEqual(response.status_code, 200, response.data)
        self._reload()
        self.assertEqual(self.xform.project, self.public_project)
        self.assert_spent(grant)

    def test_moving_by_update_into_a_private_project_is_not_challenged(self):
        """An update that moves the form into a private project needs no grant."""
        self.assert_challenged(self._patch_project(self.public_project))
        self._project_create({"name": "closed"})
        closed = self.project
        self.assertFalse(closed.shared)

        response = self._patch_project(closed)

        self.assertEqual(response.status_code, 200, response.data)
        self._reload()
        self.assertEqual(self.xform.project, closed)

    def test_unpublishing_while_moving_into_a_public_project_is_challenged(self):
        """A form that is not public takes on its project's visibility, data
        included. So an update that makes a public form private and moves it
        into a public project needs a grant, though the move alone does not."""
        XForm.objects.filter(pk=self.xform.pk).update(shared=True)
        url = f"http://testserver/api/v1/projects/{self.public_project.pk}"

        response = self._patch_form({"project": url, "public": False})

        self.assert_challenged(response)
        self._reload()
        self.assertEqual(self.xform.project, self.private_project)
        self.assertTrue(self.xform.shared)
        self.assertFalse(self.xform.shared_data)
        response = self._patch_project(self.public_project)
        self.assertEqual(response.status_code, 200, response.data)

    def test_hiding_the_data_while_moving_into_a_public_project_is_challenged(self):
        """The ``public_data`` twin of the test above: a form whose data is
        made private while it moves into a public project needs a grant,
        though the move alone does not."""
        XForm.objects.filter(pk=self.xform.pk).update(shared_data=True)
        url = f"http://testserver/api/v1/projects/{self.public_project.pk}"

        response = self._patch_form({"project": url, "public_data": False})

        self.assert_challenged(response)
        self._reload()
        self.assertEqual(self.xform.project, self.private_project)
        self.assertFalse(self.xform.shared)
        self.assertTrue(self.xform.shared_data)
        response = self._patch_project(self.public_project)
        self.assertEqual(response.status_code, 200, response.data)

    def test_an_update_locks_the_project_before_the_form(self):
        """A form save writes its project's row, and a project update writes
        the rows of its forms. Both lock the project first, so they cannot
        deadlock."""
        with CaptureQueriesContext(connection) as queries:
            response = self._patch_form({"description": "renamed"})

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(
            project_and_form_locks(queries),
            [
                ("logger_project", self.private_project.pk),
                ("logger_xform", self.xform.pk),
            ],
        )

    def test_a_move_locks_both_projects_in_primary_key_order(self):
        """Two forms that move past each other between two projects then lock
        the projects in the same order."""
        XForm.objects.filter(pk=self.xform.pk).update(project=self.public_project)
        self.assertLess(self.private_project.pk, self.public_project.pk)

        with CaptureQueriesContext(connection) as queries:
            response = self._patch_project(self.private_project)

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(
            project_and_form_locks(queries),
            [
                ("logger_project", self.private_project.pk),
                ("logger_project", self.public_project.pk),
                ("logger_xform", self.xform.pk),
            ],
        )
        self._reload()
        self.assertEqual(self.xform.project, self.private_project)


@gating(GATE_TRANSFER_PROJECT)
class TestMoveFormToAnotherAccountGate(GateTestCase):
    """Moving a form into another account's project makes that account its
    owner, data included, so a stolen session must not be able to do it."""

    audience = GATE_TRANSFER_PROJECT

    def setUp(self):
        super().setUp()
        self._publish_xls_form_to_project()
        self.own_project = self.project
        self._org_create()
        self.org_user = self.organization.user
        self.org_url = f"http://testserver/api/v1/users/{self.org_user.username}"
        self._project_create({"name": "org project", "owner": self.org_url})
        self.org_project = self.project
        self.assertEqual(self.xform.user, self.user)
        self.assertEqual(self.org_project.organization, self.org_user)
        self.assertFalse(self.org_project.shared)

    def _move(self, project, headers=None):
        view = ProjectViewSet.as_view({"post": "forms"})
        request = self.factory.post(
            "/",
            data={"formid": self.xform.pk},
            **{**self.extra, **(headers or {})},
        )
        return view(request, pk=project.pk)

    def test_moving_a_form_to_another_account_is_challenged(self):
        """The 401 names the audience and the form stays where it was."""
        response = self._move(self.org_project)

        self.assert_challenged(response)
        self.xform.refresh_from_db()
        self.assertEqual(self.xform.project, self.own_project)
        self.assertEqual(self.xform.user, self.user)

    def test_a_grant_lets_the_form_move(self):
        """With a grant the other account owns the form."""
        grant = self._grant()

        response = self._move(self.org_project, self._with_grant(grant))

        self.assertEqual(response.status_code, 201, response.data)
        self.xform.refresh_from_db()
        self.assertEqual(self.xform.project, self.org_project)
        self.assertEqual(self.xform.user, self.org_user)
        self.assert_spent(grant)

    def test_moving_within_the_account_is_not_challenged(self):
        """The form keeps its owner, so nothing is handed over."""
        self.assert_challenged(self._move(self.org_project))
        self._project_create({"name": "closed"})
        closed = self.project

        response = self._move(closed)

        self.assertEqual(response.status_code, 201, response.data)
        self.xform.refresh_from_db()
        self.assertEqual(self.xform.project, closed)
        self.assertEqual(self.xform.user, self.user)

    @staticmethod
    def _project_url(project):
        return f"http://testserver/api/v1/projects/{project.pk}"

    def test_changing_a_forms_owner_is_challenged(self):
        """An update naming another owner is a transfer too."""
        response = self._patch_form({"owner": self.org_url})

        self.assert_challenged(response)
        self.xform.refresh_from_db()
        self.assertEqual(self.xform.user, self.user)

    def test_moving_a_form_by_update_is_challenged(self):
        """An update naming another account's project is a transfer too."""
        response = self._patch_form({"project": self._project_url(self.org_project)})

        self.assert_challenged(response)
        self.xform.refresh_from_db()
        self.assertEqual(self.xform.project, self.own_project)

    def test_a_grant_lets_the_owner_change(self):
        """With a grant the update hands the form over."""
        grant = self._grant()

        response = self._patch_form({"owner": self.org_url}, self._with_grant(grant))

        self.assertEqual(response.status_code, 200, response.data)
        self.xform.refresh_from_db()
        self.assertEqual(self.xform.user, self.org_user)
        self.assert_spent(grant)

    def test_moving_by_update_within_the_account_is_not_challenged(self):
        """An update to another of the owner's projects hands nothing over."""
        self.assert_challenged(self._patch_form({"owner": self.org_url}))
        self._project_create({"name": "closed"})
        closed = self.project

        response = self._patch_form({"project": self._project_url(closed)})

        self.assertEqual(response.status_code, 200, response.data)
        self.xform.refresh_from_db()
        self.assertEqual(self.xform.project, closed)
        self.assertEqual(self.xform.user, self.user)

    @gating(GATE_TRANSFER_PROJECT, GATE_PUBLISH_DATA)
    def test_a_move_that_also_publishes_is_refused_whole(self):
        """Into another account's public project is two gated changes."""
        Project.objects.filter(pk=self.org_project.pk).update(shared=True)
        grant = self._grant()

        response = self._move(self.org_project, self._with_grant(grant))

        self.assert_one_gated_change(
            response, [GATE_TRANSFER_PROJECT, GATE_PUBLISH_DATA]
        )
        self.assert_unspent(grant)
        self.xform.refresh_from_db()
        self.assertEqual(self.xform.project, self.own_project)
        self.assertFalse(self.xform.shared_data)


@gating(GATE_PUBLISH_DATA)
class TestOpenDataLinkGate(GateTestCase):
    """An open-data link reads a form's data without logging in, so a stolen
    session must not be able to open one."""

    audience = GATE_PUBLISH_DATA

    def setUp(self):
        super().setUp()
        self._publish_xls_form_to_project()
        self.assertFalse(OpenData.objects.exists())

    def _request(self, method, action, data, headers=None, **kwargs):
        view = OpenDataViewSet.as_view({method: action})
        request = getattr(self.factory, method)(
            "/",
            data=json.dumps(data),
            content_type="application/json",
            **{**self.extra, **(headers or {})},
        )
        return view(request, **kwargs)

    def _create(self, headers=None, **data):
        payload = {
            "object_id": self.xform.pk,
            "name": "tableau",
            "data_type": "xform",
            **data,
        }
        return self._request("post", "create", payload, headers)

    def _patch(self, open_data, data, headers=None):
        return self._request(
            "patch", "partial_update", data, headers, uuid=open_data.uuid
        )

    def _link(self, active=True):
        open_data = get_or_create_opendata(self.xform)[0]
        OpenData.objects.filter(pk=open_data.pk).update(active=active)
        open_data.refresh_from_db()
        self.assertEqual(open_data.active, active)
        return open_data

    def test_creating_a_link_is_challenged(self):
        """Without a grant, a new open-data link answers 401 and none is stored."""
        response = self._create()

        self.assert_challenged(response)
        self.assertFalse(OpenData.objects.exists())

    def test_a_grant_lets_the_link_be_created(self):
        """A grant creates an active link, returns its uuid and is spent."""
        grant = self._grant()

        response = self._create(self._with_grant(grant))

        self.assertEqual(response.status_code, 201, response.data)
        open_data = OpenData.objects.get()
        self.assertTrue(open_data.active)
        self.assertEqual(response.data["uuid"], open_data.uuid)
        self.assert_spent(grant)

    def test_asking_for_an_existing_link_is_not_challenged(self):
        """A create for a form that has an active link returns that link without a
        grant."""
        self.assert_challenged(self._create())
        open_data = self._link()

        response = self._create()

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["uuid"], open_data.uuid)
        self.assertEqual(OpenData.objects.count(), 1)

    def test_the_existing_link_stays_locked_through_the_create(self):
        """A link deleted after the check cannot let the create insert a new
        one without a grant."""
        open_data = self._link()

        with CaptureQueriesContext(connection) as queries:
            response = self._create()

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(response.data["uuid"], open_data.uuid)
        object_id = f'"logger_opendata"."object_id" = {self.xform.pk}'
        self.assertTrue(
            any(
                'FROM "logger_opendata"' in query["sql"]
                and object_id in query["sql"]
                and "FOR UPDATE" in query["sql"]
                for query in queries.captured_queries
            )
        )

    def test_an_invalid_link_keeps_the_grant(self):
        """Validation comes first, so an unsupported data type does not
        spend it."""
        self.assert_challenged(self._create())
        grant = self._grant()

        response = self._create(self._with_grant(grant), data_type="dataview")

        self.assertEqual(response.status_code, 400)
        self.assert_unspent(grant)
        self.assertFalse(OpenData.objects.exists())

    def test_reactivating_a_link_is_challenged(self):
        """Without a grant, turning an inactive link on answers 401 and it stays off."""
        open_data = self._link(active=False)

        response = self._patch(open_data, {"active": True})

        self.assert_challenged(response)
        open_data.refresh_from_db()
        self.assertFalse(open_data.active)

    def test_a_grant_reactivates_the_link(self):
        """A grant turns an inactive link on and is spent."""
        open_data = self._link(active=False)
        grant = self._grant()

        response = self._patch(open_data, {"active": True}, self._with_grant(grant))

        self.assertEqual(response.status_code, 200, response.data)
        open_data.refresh_from_db()
        self.assertTrue(open_data.active)
        self.assert_spent(grant)

    def test_pointing_a_link_at_another_form_is_challenged(self):
        """Without a grant, a new ``object_id`` answers 401 and the link keeps its
        form."""
        open_data = self._link()
        first_form = self.xform
        self._publish_xls_form_to_project(
            xlsform_path=os.path.join(
                settings.PROJECT_ROOT,
                "libs",
                "tests",
                "utils",
                "fixtures",
                "hxl_example",
                "hxl_example.xlsx",
            )
        )
        self.assertNotEqual(self.xform.pk, first_form.pk)

        response = self._patch(open_data, {"object_id": self.xform.pk})

        self.assert_challenged(response)
        open_data.refresh_from_db()
        self.assertEqual(open_data.object_id, first_form.pk)

    def test_deactivating_a_link_is_not_challenged(self):
        """Turning a link off needs no grant, but turning it on does."""
        open_data = self._link(active=False)
        self.assert_challenged(self._patch(open_data, {"active": True}))
        OpenData.objects.filter(pk=open_data.pk).update(active=True)

        response = self._patch(open_data, {"active": False})

        self.assertEqual(response.status_code, 200, response.data)
        open_data.refresh_from_db()
        self.assertFalse(open_data.active)

    def test_renaming_an_active_link_is_not_challenged(self):
        """A rename that keeps an active link on needs no grant."""
        open_data = self._link(active=False)
        self.assert_challenged(self._patch(open_data, {"active": True}))
        OpenData.objects.filter(pk=open_data.pk).update(active=True)

        response = self._patch(open_data, {"name": "renamed", "active": True})

        self.assertEqual(response.status_code, 200, response.data)
        open_data.refresh_from_db()
        self.assertEqual(open_data.name, "renamed")
        self.assertTrue(open_data.active)

    def test_an_invalid_reactivation_keeps_the_grant(self):
        """Validation comes first, so an unsupported data type does not
        spend it."""
        open_data = self._link(active=False)
        self.assert_challenged(self._patch(open_data, {"active": True}))
        grant = self._grant()

        response = self._patch(
            open_data,
            {"active": True, "data_type": "dataview"},
            self._with_grant(grant),
        )

        self.assertEqual(response.status_code, 400)
        self.assert_unspent(grant)
        open_data.refresh_from_db()
        self.assertFalse(open_data.active)

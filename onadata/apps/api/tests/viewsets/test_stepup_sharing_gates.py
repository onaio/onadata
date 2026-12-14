# -*- coding: utf-8 -*-
"""
Tests for the step-up gates on sharing forms and projects with an admin role
and on making their data public.

Every test that expects a request through first shows that the gate is
active. Removing the gate then fails that test too.
"""

import json
from unittest.mock import patch

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import connection
from django.test.utils import CaptureQueriesContext, override_settings

from guardian.shortcuts import get_user_perms
from oidc.stepup_grants import spend_grant

from onadata.apps.api.models.organization_profile import create_organization_team
from onadata.apps.api.tasks import share_project_async
from onadata.apps.api.tools import add_user_to_team
from onadata.apps.api.viewsets.project_viewset import ProjectViewSet, _publishes_data
from onadata.apps.api.viewsets.xform_viewset import XFormViewSet
from onadata.apps.logger.models import EntityList, Project, ProjectInvitation, XForm
from onadata.apps.logger.models.project import ProjectUserObjectPermission
from onadata.apps.main.tests.test_base import TestBase
from onadata.libs.models.share_project import ShareProject
from onadata.libs.models.share_xform import ShareXForm
from onadata.libs.permissions import (
    EditorMinorRole,
    EditorRole,
    ManagerRole,
    OwnerRole,
    ReadOnlyRole,
)
from onadata.libs.stepup.policy import (
    GATE_INVITE_PROJECT_ADMIN,
    GATE_PUBLISH_DATA,
    GATE_SHARE_FORM_ADMIN,
    GATE_SHARE_PROJECT_ADMIN,
)
from onadata.libs.stepup.sharing import (
    admin_roles_granted,
    grants_admin_role,
    project_admin_roles_granted,
)
from onadata.libs.test_utils.lagging_replica import lagging_replica
from onadata.libs.test_utils.stepup import (
    EDITOR_BECOMES_MANAGER,
    EDITOR_BECOMES_OWNER,
    EDITOR_STAYS_BELOW_ADMIN,
    StepUpGateTestCase,
    gating,
    project_and_form_locks,
    project_shares_lock,
    queries_and_calls,
)
from onadata.libs.tests.stepup.test_challenge import FEDERATED_SERVER

SHARE_TASK = "onadata.libs.serializers.share_project_serializer.share_project_async"

PROJECT_VIEWSET = "onadata.apps.api.viewsets.project_viewset"
XFORM_VIEWSET = "onadata.apps.api.viewsets.xform_viewset"


@gating(GATE_SHARE_PROJECT_ADMIN)
class TestShareProjectAdminGate(StepUpGateTestCase):
    """An owner or manager of a project can share it on and delete it, so a
    stolen session must not be able to appoint one."""

    audience = GATE_SHARE_PROJECT_ADMIN

    def setUp(self):
        super().setUp()
        self._project_create()
        self.alice = self._user("alice")
        self.tom = self._user("tom")

    def _share(self, username, role, headers=None, **extra_data):
        view = ProjectViewSet.as_view({"put": "share"})
        request = self.factory.put(
            "/",
            data={"username": username, "role": role, **extra_data},
            **{**self.extra, **(headers or {})},
        )
        return view(request, pk=self.project.pk)

    def test_sharing_as_owner_is_challenged(self):
        """Without a grant, an owner share answers 401 and the user gets no owner
        role."""
        response = self._share("alice", OwnerRole.name)

        self.assert_challenged(response)
        self.assertFalse(OwnerRole.user_has_role(self.alice, self.project))

    def test_sharing_as_manager_is_challenged(self):
        """Without a grant, a manager share answers 401 and the user gets no manager
        role."""
        response = self._share("alice", ManagerRole.name)

        self.assert_challenged(response)
        self.assertFalse(ManagerRole.user_has_role(self.alice, self.project))

    def test_a_grant_lets_the_share_through(self):
        """A grant makes the user a manager of the project and is spent."""
        grant = self._grant()

        response = self._share("alice", ManagerRole.name, self._with_grant(grant))

        self.assertEqual(response.status_code, 204)
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.project))
        self.assert_spent(grant)

    def test_one_new_admin_among_several_users_is_challenged(self):
        """A share is gated when one of its users is a new owner, even if another is
        not."""
        ShareProject(self.project, "alice", OwnerRole.name).save()
        self.assertTrue(OwnerRole.user_has_role(self.alice, self.project))

        response = self._share("alice,tom", OwnerRole.name)

        self.assert_challenged(response)
        self.assertFalse(OwnerRole.user_has_role(self.tom, self.project))

    def test_a_non_admin_role_is_not_challenged(self):
        """An editor share needs no grant, but a manager share does."""
        self.assert_challenged(self._share("tom", ManagerRole.name))

        response = self._share("alice", EditorRole.name)

        self.assertEqual(response.status_code, 204)
        self.assertTrue(EditorRole.user_has_role(self.alice, self.project))

    def test_a_role_every_target_already_holds_is_not_challenged(self):
        """A manager share to a user who is already a manager needs no grant."""
        ShareProject(self.project, "alice", ManagerRole.name).save()
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.project))
        self.assert_challenged(self._share("tom", ManagerRole.name))

        response = self._share("alice", ManagerRole.name)

        self.assertEqual(response.status_code, 204)
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.project))

    @patch(SHARE_TASK)
    def test_a_waived_share_is_queued_as_a_repeat(self, task):
        """The task then checks the role again before it writes."""
        ShareProject(self.project, "alice", ManagerRole.name).save()
        grant = self._grant()

        self.assertEqual(
            self._share("tom", ManagerRole.name, self._with_grant(grant)).status_code,
            204,
        )
        self.assertIsNone(task.apply_async.call_args.kwargs["kwargs"])
        self.assertEqual(self._share("alice", ManagerRole.name).status_code, 204)
        self.assertEqual(
            task.apply_async.call_args.kwargs["kwargs"], {"repeat_only": True}
        )

    def test_a_repeat_share_after_a_revocation_writes_nothing(self):
        """A removal that commits before the queued share runs stands."""
        ShareProject(self.project, "tom", ManagerRole.name).save()
        tom_perms = ProjectUserObjectPermission.objects.filter(
            user=self.tom, content_object=self.project
        )
        old_rows = set(tom_perms.values_list("pk", flat=True))
        self.assertTrue(old_rows)
        share_project_async(self.project.pk, "tom", ManagerRole.name, repeat_only=True)
        # A repeat that still holds the role writes its rows again.
        self.assertFalse(old_rows & set(tom_perms.values_list("pk", flat=True)))
        self.assertTrue(ManagerRole.user_has_role(self.tom, self.project))
        ShareProject(self.project, "alice", ManagerRole.name).save()
        ShareProject(self.project, "alice", ManagerRole.name, remove=True).save()
        self.assertFalse(ManagerRole.user_has_role(self.alice, self.project))

        share_project_async(
            self.project.pk, "alice", ManagerRole.name, repeat_only=True
        )

        self.assertFalse(ManagerRole.user_has_role(self.alice, self.project))

    def test_a_role_held_only_through_a_team_is_challenged(self):
        """The share writes a direct grant, which stays after the user leaves
        the team."""
        self._org_create()
        team = create_organization_team(self.organization, "project managers")
        ManagerRole.add(team, self.project)
        add_user_to_team(team, self.alice)
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.project))

        response = self._share("alice", ManagerRole.name)

        self.assert_challenged(response)
        self.assertFalse(
            ManagerRole.has_role(get_user_perms(self.alice, self.project), self.project)
        )

    def test_a_role_not_held_on_an_entity_list_is_challenged(self):
        """The share also grants the role on each entity list of the
        project, and with it the right to change and delete them."""
        self._publish_xls_form_to_project()
        ShareProject(self.project, "alice", ManagerRole.name).save()
        entity_list = EntityList.objects.create(name="trees", project=self.project)
        for obj in (self.project, self.xform):
            self.assertTrue(ManagerRole.has_role(get_user_perms(self.alice, obj), obj))
        self.assertFalse(
            ManagerRole.has_role(get_user_perms(self.alice, entity_list), entity_list)
        )

        self.assert_challenged(self._share("alice", ManagerRole.name))
        self.assertFalse(
            ManagerRole.has_role(get_user_perms(self.alice, entity_list), entity_list)
        )

        ManagerRole.add(self.alice, entity_list)
        response = self._share("alice", ManagerRole.name)

        self.assertEqual(response.status_code, 204)

    def test_removing_an_admin_is_not_challenged(self):
        """Removing an owner needs no grant, but adding one does."""
        ShareProject(self.project, "alice", OwnerRole.name).save()
        self.assertTrue(OwnerRole.user_has_role(self.alice, self.project))
        self.assert_challenged(self._share("tom", OwnerRole.name))

        response = self._share("alice", OwnerRole.name, remove=True)

        self.assertEqual(response.status_code, 204)
        self.assertFalse(OwnerRole.user_has_role(self.alice, self.project))

    def test_an_invalid_share_keeps_the_grant(self):
        """Validation comes first, so an unknown username does not spend it."""
        self.assert_challenged(self._share("alice", OwnerRole.name))
        grant = self._grant()

        response = self._share("nobody", OwnerRole.name, self._with_grant(grant))

        self.assertEqual(response.status_code, 400)
        self.assertTrue(spend_grant(self.user.pk, self.audience, grant))

    def test_the_admin_check_runs_only_where_gated(self):
        """The admin role check runs only when the deployment gates project admin
        shares."""
        with patch(
            f"{PROJECT_VIEWSET}.project_admin_roles_granted",
            wraps=project_admin_roles_granted,
        ) as check:
            self.assert_challenged(self._share("tom", OwnerRole.name))
            self.assertTrue(check.called)
            check.reset_mock()
            with gating(GATE_PUBLISH_DATA):
                response = self._share("alice", OwnerRole.name)

        self.assertEqual(response.status_code, 204)
        check.assert_not_called()
        self.assertTrue(OwnerRole.user_has_role(self.alice, self.project))


@override_settings(
    STEP_UP={"MODE": "federated", "ACTIONS": [GATE_SHARE_PROJECT_ADMIN]},
    OPENID_CONNECT_AUTH_SERVERS=FEDERATED_SERVER,
)
class TestFederatedChallengeHeader(StepUpGateTestCase):
    """A federated challenge names its audience and dialect in the header.
    The authorization URL stays in the body."""

    audience = GATE_SHARE_PROJECT_ADMIN

    def test_a_gated_request_gets_the_oidc_challenge_header(self):
        """A gated share answers 401 with an ``oidc`` challenge header and the URL in
        the body."""
        self._project_create()
        alice = self._user("alice")
        view = ProjectViewSet.as_view({"put": "share"})
        request = self.factory.put(
            "/", data={"username": "alice", "role": OwnerRole.name}, **self.extra
        )

        response = view(request, pk=self.project.pk)

        self.assertEqual(response.status_code, 401, response.data)
        self.assertEqual(
            response["WWW-Authenticate"],
            f'StepUp error="step_up_required", audience="{self.audience}", '
            'dialect="oidc"',
        )
        self.assertIn("authorizationUrl", response.data)
        self.assertFalse(OwnerRole.user_has_role(alice, self.project))


@gating(
    GATE_INVITE_PROJECT_ADMIN,
    PROJECT_INVITATION_URL={"*": "https://example.com/register"},
)
@patch(
    "onadata.libs.serializers.project_invitation_serializer"
    ".send_project_invitation_email_async.delay"
)
class TestInviteProjectAdminGate(StepUpGateTestCase):
    """An invitation confers its role when accepted, so inviting someone as
    an owner or manager needs the same proof as sharing with them."""

    audience = GATE_INVITE_PROJECT_ADMIN

    def setUp(self):
        super().setUp()
        self._project_create()

    def _invite(self, method, payload, headers=None):
        view = ProjectViewSet.as_view({method: "invitations"})
        request = getattr(self.factory, method)(
            "/",
            data=json.dumps(payload),
            content_type="application/json",
            **{**self.extra, **(headers or {})},
        )
        return view(request, pk=self.project.pk)

    def _create(self, role, headers=None, email="jane@example.com"):
        return self._invite("post", {"email": email, "role": role}, headers)

    def _pending(self, role):
        return self.project.invitations.create(
            email="jane@example.com",
            role=role,
            status=ProjectInvitation.Status.PENDING,
        )

    def _update(self, invitation, role, headers=None, email=None):
        payload = {
            "invitation_id": invitation.pk,
            "email": email or invitation.email,
            "role": role,
        }
        return self._invite("put", payload, headers)

    def test_inviting_a_manager_is_challenged(self, _send):
        """Without a grant, a manager invitation answers 401 and none is stored."""
        response = self._create(ManagerRole.name)

        self.assert_challenged(response)
        self.assertFalse(self.project.invitations.exists())

    def test_a_grant_lets_the_invitation_through(self, _send):
        """A grant stores the owner invitation and is spent."""
        grant = self._grant()

        response = self._create(OwnerRole.name, self._with_grant(grant))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.project.invitations.get().role, OwnerRole.name)
        self.assert_spent(grant)

    def test_inviting_a_non_admin_is_not_challenged(self, _send):
        """An editor invitation needs no grant, but an owner invitation does."""
        self.assert_challenged(self._create(OwnerRole.name))

        response = self._create(EditorRole.name)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.project.invitations.get().role, EditorRole.name)

    def test_raising_an_invitation_to_owner_is_challenged(self, _send):
        """Without a grant, raising an editor invitation to owner answers 401 and the
        role stays."""
        invitation = self._pending(EditorRole.name)

        response = self._update(invitation, OwnerRole.name)

        self.assert_challenged(response)
        invitation.refresh_from_db()
        self.assertEqual(invitation.role, EditorRole.name)

    def test_redirecting_an_admin_invitation_is_challenged(self, _send):
        """Without a grant, a new email on a manager invitation answers 401 and the
        email stays."""
        invitation = self._pending(ManagerRole.name)

        response = self._update(
            invitation, ManagerRole.name, email="mallory@example.com"
        )

        self.assert_challenged(response)
        invitation.refresh_from_db()
        self.assertEqual(invitation.email, "jane@example.com")

    def test_keeping_an_invitations_admin_role_is_not_challenged(self, _send):
        """An update that keeps the manager role and email of an invitation needs no
        grant."""
        invitation = self._pending(ManagerRole.name)
        self.assert_challenged(self._update(invitation, OwnerRole.name))

        response = self._update(invitation, ManagerRole.name)

        self.assertEqual(response.status_code, 200)
        invitation.refresh_from_db()
        self.assertEqual(invitation.role, ManagerRole.name)

    def test_lowering_an_invitation_is_not_challenged(self, _send):
        """Lowering an owner invitation to editor needs no grant."""
        invitation = self._pending(OwnerRole.name)
        self.assert_challenged(self._create(OwnerRole.name, email="kim@example.com"))

        response = self._update(invitation, EditorRole.name)

        self.assertEqual(response.status_code, 200)
        invitation.refresh_from_db()
        self.assertEqual(invitation.role, EditorRole.name)

    def test_an_update_reads_the_status_on_the_locked_row(self, _send):
        """A revocation can commit after the view loads the invitation. The
        status check and the save use the row as it is once locked."""
        invitation = self._pending(ManagerRole.name)
        stale = ProjectInvitation.objects.get(pk=invitation.pk)
        ProjectInvitation.objects.filter(pk=invitation.pk).update(
            status=ProjectInvitation.Status.REVOKED
        )
        self.assertEqual(stale.status, ProjectInvitation.Status.PENDING)

        with patch(f"{PROJECT_VIEWSET}.get_object_or_404", return_value=stale):
            response = self._update(stale, ManagerRole.name)

        self.assertEqual(response.status_code, 400, response.data)
        invitation.refresh_from_db()
        self.assertEqual(invitation.status, ProjectInvitation.Status.REVOKED)

    def _assert_the_project_is_locked_before_the_gate(self, send):
        """``send()`` locks the project row before the gate reads the forms
        of the project. A form move locks the same row, so the gate sees the
        form, or the move sees the invitation."""
        with queries_and_calls(f"{PROJECT_VIEWSET}.grants_admin_role") as (
            queries,
            checks,
        ):
            self.assert_challenged(send())

        self.assertEqual(len(checks), 1)
        lock = next(
            (
                index
                for index, query in enumerate(queries.captured_queries)
                if 'FROM "logger_project"' in query["sql"]
                and "FOR UPDATE" in query["sql"]
            ),
            None,
        )
        self.assertIsNotNone(lock, "The project row is not locked.")
        self.assertLess(lock, checks[0])

    def test_a_create_locks_the_project_before_the_gate(self, _send):
        """An invitation create and a form move into the project run one
        after the other."""
        self._assert_the_project_is_locked_before_the_gate(
            lambda: self._create(OwnerRole.name)
        )

    def test_an_update_locks_the_project_before_the_gate(self, _send):
        """An invitation update and a form move into the project run one
        after the other."""
        invitation = self._pending(EditorRole.name)

        self._assert_the_project_is_locked_before_the_gate(
            lambda: self._update(invitation, OwnerRole.name)
        )

    def test_an_invalid_invitation_keeps_the_grant(self, _send):
        """Validation comes first, so a mistyped email does not spend it."""
        self.assert_challenged(self._create(OwnerRole.name))
        grant = self._grant()

        response = self._create(
            OwnerRole.name, self._with_grant(grant), email="not-an-email"
        )

        self.assertEqual(response.status_code, 400)
        self.assertTrue(spend_grant(self.user.pk, self.audience, grant))
        self.assertFalse(self.project.invitations.exists())

    def _assert_refused_before_the_gate(self, send, message):
        """``send(headers)`` gets the same 400 without a grant, where the
        gate would answer 401, and with one, which it leaves unspent."""
        response = send({})
        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(response.data, [message])
        grant = self._grant()

        response = send(self._with_grant(grant))

        self.assertEqual(response.status_code, 400, response.data)
        self.assertEqual(response.data, [message])
        self.assertTrue(spend_grant(self.user.pk, self.audience, grant))

    def test_a_duplicate_invitation_keeps_the_grant(self, send):
        """A second invitation to the same email answers 400 and does not spend the
        grant."""
        invitation = self._pending(EditorRole.name)
        self.assert_challenged(self._create(OwnerRole.name, email="kim@example.com"))

        self._assert_refused_before_the_gate(
            lambda headers: self._create(OwnerRole.name, headers),
            "Invitation already exists.",
        )

        invitation.refresh_from_db()
        self.assertEqual(invitation.role, EditorRole.name)
        self.assertEqual(self.project.invitations.count(), 1)
        send.assert_not_called()

    def test_inviting_an_existing_user_keeps_the_grant(self, send):
        """An invitation to the email of a user answers 400 and does not spend the
        grant."""
        alice = self._user("alice")
        self.assert_challenged(self._create(OwnerRole.name))

        self._assert_refused_before_the_gate(
            lambda headers: self._create(OwnerRole.name, headers, email=alice.email),
            "User already exists",
        )

        self.assertFalse(self.project.invitations.exists())
        send.assert_not_called()

    def test_redirecting_to_an_existing_user_keeps_the_grant(self, send):
        """An update to the email of a user answers 400 and does not spend the grant."""
        alice = self._user("alice")
        invitation = self._pending(ManagerRole.name)
        self.assert_challenged(
            self._update(invitation, ManagerRole.name, email="kim@example.com")
        )

        with self.captureOnCommitCallbacks(execute=True):
            self._assert_refused_before_the_gate(
                lambda headers: self._update(
                    invitation, ManagerRole.name, headers, email=alice.email
                ),
                "User already exists",
            )

        invitation.refresh_from_db()
        self.assertEqual(invitation.email, "jane@example.com")
        send.assert_not_called()

    def test_updating_an_accepted_invitation_keeps_the_grant(self, send):
        """An update to an accepted invitation answers 400 and does not spend the
        grant."""
        invitation = self.project.invitations.create(
            email="jane@example.com",
            role=EditorRole.name,
            status=ProjectInvitation.Status.ACCEPTED,
        )
        self.assert_challenged(self._create(OwnerRole.name, email="kim@example.com"))

        with self.captureOnCommitCallbacks(execute=True):
            self._assert_refused_before_the_gate(
                lambda headers: self._update(invitation, OwnerRole.name, headers),
                "Only pending invitations can be updated",
            )

        invitation.refresh_from_db()
        self.assertEqual(invitation.role, EditorRole.name)
        send.assert_not_called()

    def test_the_admin_check_runs_only_where_gated(self, _send):
        """The admin role check runs only when the deployment gates admin
        invitations."""
        with patch(
            f"{PROJECT_VIEWSET}.grants_admin_role", wraps=grants_admin_role
        ) as check:
            self.assert_challenged(self._create(OwnerRole.name))
            self.assertTrue(check.called)
            check.reset_mock()
            with gating(GATE_PUBLISH_DATA):
                response = self._create(OwnerRole.name)

        self.assertEqual(response.status_code, 200)
        check.assert_not_called()
        self.assertEqual(self.project.invitations.get().role, OwnerRole.name)


@gating(GATE_SHARE_FORM_ADMIN)
class TestShareFormAdminGate(StepUpGateTestCase):
    """An owner or manager of a form can share it on and delete it, so a
    stolen session must not be able to appoint one."""

    audience = GATE_SHARE_FORM_ADMIN

    def setUp(self):
        super().setUp()
        self._publish_xls_form_to_project()
        self.alice = self._user("alice")
        self.tom = self._user("tom")

    def _share(self, username, role, headers=None):
        view = XFormViewSet.as_view({"post": "share"})
        request = self.factory.post(
            "/",
            data={"username": username, "role": role},
            **{**self.extra, **(headers or {})},
        )
        return view(request, pk=self.xform.pk)

    def test_sharing_as_owner_is_challenged(self):
        """Without a grant, an owner share answers 401 and the user gets no owner
        role."""
        response = self._share("alice", OwnerRole.name)

        self.assert_challenged(response)
        self.assertFalse(OwnerRole.user_has_role(self.alice, self.xform))

    def test_sharing_as_manager_is_challenged(self):
        """Without a grant, a manager share answers 401 and the user gets no manager
        role."""
        response = self._share("alice", ManagerRole.name)

        self.assert_challenged(response)
        self.assertFalse(ManagerRole.user_has_role(self.alice, self.xform))

    def test_a_grant_lets_the_share_through(self):
        """A grant makes the user an owner of the form and is spent."""
        grant = self._grant()

        response = self._share("alice", OwnerRole.name, self._with_grant(grant))

        self.assertEqual(response.status_code, 204)
        self.assertTrue(OwnerRole.user_has_role(self.alice, self.xform))
        self.assert_spent(grant)

    def test_one_new_admin_among_several_users_is_challenged(self):
        """A share is gated when one of its users is a new manager, even if another is
        not."""
        ShareXForm(self.xform, "alice", ManagerRole.name).save()
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.xform))

        response = self._share("alice,tom", ManagerRole.name)

        self.assert_challenged(response)
        self.assertFalse(ManagerRole.user_has_role(self.tom, self.xform))

    def test_a_non_admin_role_is_not_challenged(self):
        """An editor share needs no grant, but an owner share does."""
        self.assert_challenged(self._share("tom", OwnerRole.name))

        response = self._share("alice", EditorRole.name)

        self.assertEqual(response.status_code, 204)
        self.assertTrue(EditorRole.user_has_role(self.alice, self.xform))

    def test_a_role_every_target_already_holds_is_not_challenged(self):
        """An owner share to a user who is already an owner needs no grant."""
        ShareXForm(self.xform, "alice", OwnerRole.name).save()
        self.assertTrue(OwnerRole.user_has_role(self.alice, self.xform))
        self.assert_challenged(self._share("tom", OwnerRole.name))

        response = self._share("alice", OwnerRole.name)

        self.assertEqual(response.status_code, 204)
        self.assertTrue(OwnerRole.user_has_role(self.alice, self.xform))

    def test_the_share_locks_the_project_shares_before_its_check(self):
        """A downgrade holds the same lock, so it cannot commit between the
        check and the share. Depends on ``lock_project_shares_for_gates`` at
        the start of the gated section in ``XFormViewSet.share``."""
        ShareXForm(self.xform, "alice", OwnerRole.name).save()
        self.assert_challenged(self._share("tom", OwnerRole.name))

        with queries_and_calls(f"{XFORM_VIEWSET}.holds_roles") as (queries, checks):
            response = self._share("alice", OwnerRole.name)

        self.assertEqual(response.status_code, 204)
        self.assertEqual(len(checks), 1)
        lock = project_shares_lock(queries, self.xform.project_id)
        self.assertIsNotNone(lock)
        self.assertLess(lock, checks[0])

    def test_a_downgrade_takes_the_project_shares_lock(self):
        """A check that waits for it then sees the lower role. Depends on
        ``lock_project_shares_for_gates`` in ``XFormViewSet.share``, which
        runs whatever the role."""
        ShareXForm(self.xform, "alice", ManagerRole.name).save()
        self.assert_challenged(self._share("tom", OwnerRole.name))

        with CaptureQueriesContext(connection) as queries:
            response = self._share("alice", ReadOnlyRole.name)

        self.assertEqual(response.status_code, 204)
        self.assertFalse(ManagerRole.user_has_role(self.alice, self.xform))
        self.assertTrue(ReadOnlyRole.user_has_role(self.alice, self.xform))
        self.assertIsNotNone(project_shares_lock(queries, self.xform.project_id))

    def test_an_invalid_share_keeps_the_grant(self):
        """Validation comes first, so an unknown username does not spend it."""
        self.assert_challenged(self._share("alice", OwnerRole.name))
        grant = self._grant()

        response = self._share("nobody", OwnerRole.name, self._with_grant(grant))

        self.assertEqual(response.status_code, 400)
        self.assertTrue(spend_grant(self.user.pk, self.audience, grant))

    def test_the_admin_check_runs_only_where_gated(self):
        """The admin role check runs only when the deployment gates form admin
        shares."""
        with patch(
            f"{XFORM_VIEWSET}.admin_roles_granted", wraps=admin_roles_granted
        ) as check:
            self.assert_challenged(self._share("tom", OwnerRole.name))
            self.assertTrue(check.called)
            check.reset_mock()
            with gating(GATE_PUBLISH_DATA):
                response = self._share("alice", OwnerRole.name)

        self.assertEqual(response.status_code, 204)
        check.assert_not_called()
        self.assertTrue(OwnerRole.user_has_role(self.alice, self.xform))


@gating(GATE_PUBLISH_DATA)
class TestPublishProjectDataGate(StepUpGateTestCase):
    """A public project's forms and data are readable by anyone, so a stolen
    session must not be able to publish them."""

    audience = GATE_PUBLISH_DATA

    def setUp(self):
        super().setUp()
        self._publish_xls_form_to_project()
        self.assertFalse(self.project.shared)
        self.assertFalse(self.xform.shared_data)

    def _patch(self, data, headers=None):
        view = ProjectViewSet.as_view({"patch": "partial_update"})
        request = self.factory.patch(
            "/", data=data, **{**self.extra, **(headers or {})}
        )
        return view(request, pk=self.project.pk)

    def _make_public(self):
        Project.objects.filter(pk=self.project.pk).update(shared=True)
        XForm.objects.filter(pk=self.xform.pk).update(shared=True, shared_data=True)

    def _reload(self):
        self.project.refresh_from_db()
        self.xform.refresh_from_db()

    def test_making_a_project_public_is_challenged(self):
        """Without a grant, making the project public answers 401 and its form stays
        private."""
        response = self._patch({"public": True})

        self.assert_challenged(response)
        self._reload()
        self.assertFalse(self.project.shared)
        self.assertFalse(self.xform.shared_data)

    def test_a_full_update_making_a_project_public_is_challenged(self):
        """A full PUT that makes the project public is gated as a PATCH is."""
        view = ProjectViewSet.as_view({"put": "update"})
        data = {
            "name": "demo",
            "owner": f"http://testserver/api/v1/users/{self.user.username}",
            "public": True,
        }
        request = self.factory.put("/", data=data, **self.extra)

        response = view(request, pk=self.project.pk)

        self.assert_challenged(response)
        self._reload()
        self.assertFalse(self.project.shared)

    def test_a_grant_lets_the_project_go_public(self):
        """A grant makes the project and the data of its form public, and is spent."""
        grant = self._grant()

        response = self._patch({"public": True}, self._with_grant(grant))

        self.assertEqual(response.status_code, 200)
        self._reload()
        self.assertTrue(self.project.shared)
        self.assertTrue(self.xform.shared_data)
        self.assert_spent(grant)

    def test_editing_a_public_project_with_a_private_form_is_challenged(self):
        """Every save of a public project makes its private forms public."""
        Project.objects.filter(pk=self.project.pk).update(shared=True)

        response = self._patch({"name": "renamed"})

        self.assert_challenged(response)
        self._reload()
        self.assertEqual(self.project.name, "demo")
        self.assertFalse(self.xform.shared_data)

    def test_editing_a_public_project_with_public_forms_is_not_challenged(self):
        """An edit of a public project needs no grant once all its forms are public."""
        Project.objects.filter(pk=self.project.pk).update(shared=True)
        self.assert_challenged(self._patch({"name": "renamed"}))
        XForm.objects.filter(pk=self.xform.pk).update(shared=True, shared_data=True)

        response = self._patch({"name": "renamed"})

        self.assertEqual(response.status_code, 200)
        self._reload()
        self.assertEqual(self.project.name, "renamed")

    def test_making_a_project_private_is_not_challenged(self):
        """Making a public project private needs no grant and makes its form private
        too."""
        self.assert_challenged(self._patch({"public": True}))
        self._make_public()

        response = self._patch({"public": False})

        self.assertEqual(response.status_code, 200)
        self._reload()
        self.assertFalse(self.project.shared)
        self.assertFalse(self.xform.shared_data)

    def test_the_gate_reads_the_locked_row_not_the_loaded_copy(self):
        """A change can commit after the view loads the project. The gate
        and the save use the row as it is once locked."""
        stale = Project.objects.get(pk=self.project.pk)
        Project.objects.filter(pk=self.project.pk).update(shared=True)
        self.assertFalse(stale.shared)

        with (
            patch.object(ProjectViewSet, "get_object", return_value=stale),
            CaptureQueriesContext(connection) as queries,
        ):
            response = self._patch({"name": "renamed"})

        self.assert_challenged(response)
        self.assertIn(
            ("logger_project", self.project.pk), project_and_form_locks(queries)
        )
        self._reload()
        self.assertEqual(self.project.name, "demo")
        self.assertTrue(self.project.shared)

    @override_settings(STEP_UP={"MODE": "local", "ACTIONS": []})
    def test_an_update_takes_no_lock_where_nothing_is_gated(self):
        """Without a gate there is no decision to hold the row for."""
        with CaptureQueriesContext(connection) as queries:
            response = self._patch({"name": "renamed"})

        self.assertEqual(response.status_code, 200)
        self.assertFalse(
            any("FOR UPDATE" in query["sql"] for query in queries.captured_queries)
        )
        self._reload()
        self.assertEqual(self.project.name, "renamed")

    @override_settings(STEP_UP={"MODE": "local", "ACTIONS": ["transfer-project"]})
    def test_the_publish_check_does_not_run_where_publishing_is_not_gated(self):
        """Its query runs only where a deployment gates the action."""
        Project.objects.filter(pk=self.project.pk).update(shared=True)

        with patch(f"{PROJECT_VIEWSET}._publishes_data") as publishes:
            response = self._patch({"name": "renamed"})

        self.assertEqual(response.status_code, 200)
        publishes.assert_not_called()

    def test_an_invalid_update_keeps_the_grant(self):
        """Validation comes first, so a blank name does not spend it."""
        self.assert_challenged(self._patch({"public": True}))
        grant = self._grant()

        response = self._patch({"public": True, "name": ""}, self._with_grant(grant))

        self.assertEqual(response.status_code, 400)
        self.assertTrue(spend_grant(self.user.pk, self.audience, grant))
        self._reload()
        self.assertFalse(self.project.shared)


class TestPublishDataCheckReadsThePrimary(TestBase):
    """The update makes the forms public on the primary, so the check that
    gates it reads the primary too. A TransactionTestCase, as
    ``lagging_replica`` needs."""

    def setUp(self):
        super().setUp()
        self._publish_transportation_form()
        Project.objects.filter(pk=self.xform.project_id).update(shared=True)
        XForm.objects.filter(pk=self.xform.pk).update(shared=True, shared_data=True)
        self.project = Project.objects.get(pk=self.xform.project_id)

    def test_a_form_made_private_on_the_primary_counts(self):
        """The replica still shows the form public. Saving the public project
        makes it public again, so the check must see it private."""
        with lagging_replica():
            XForm.objects.filter(pk=self.xform.pk).update(shared=False)
            self.assertFalse(
                XForm.objects.filter(pk=self.xform.pk, shared=False).exists()
            )
            publishes = _publishes_data(self.project, {})

        self.assertTrue(publishes)


@gating(GATE_PUBLISH_DATA)
class TestPublishFormDataGate(StepUpGateTestCase):
    """A public form's data is readable by anyone, so a stolen session must
    not be able to publish it."""

    audience = GATE_PUBLISH_DATA

    def setUp(self):
        super().setUp()
        self._publish_xls_form_to_project()
        self.assertFalse(self.xform.shared)
        self.assertFalse(self.xform.shared_data)

    def _patch(self, data, headers=None):
        view = XFormViewSet.as_view({"patch": "partial_update"})
        request = self.factory.patch(
            "/", data=data, **{**self.extra, **(headers or {})}
        )
        return view(request, pk=self.xform.pk)

    @override_settings(STEP_UP={"MODE": "local", "ACTIONS": ["transfer-project"]})
    def test_the_publish_check_does_not_run_where_publishing_is_not_gated(self):
        """Each form check runs only where a deployment gates its action."""
        with patch(f"{XFORM_VIEWSET}._publishes_data") as publishes:
            response = self._patch({"description": "renamed"})

        self.assertEqual(response.status_code, 200)
        publishes.assert_not_called()

    def test_making_form_data_public_is_challenged(self):
        """Without a grant, ``public_data`` answers 401 and the data stays private."""
        response = self._patch({"public_data": True})

        self.assert_challenged(response)
        self.xform.refresh_from_db()
        self.assertFalse(self.xform.shared_data)

    def test_making_a_form_public_is_challenged(self):
        """Without a grant, ``public`` answers 401 and the form stays private."""
        response = self._patch({"public": True})

        self.assert_challenged(response)
        self.xform.refresh_from_db()
        self.assertFalse(self.xform.shared)

    def test_a_grant_lets_the_form_data_go_public(self):
        """A grant makes the data of the form public and is spent."""
        grant = self._grant()

        response = self._patch({"public_data": True}, self._with_grant(grant))

        self.assertEqual(response.status_code, 200)
        self.xform.refresh_from_db()
        self.assertTrue(self.xform.shared_data)
        self.assert_spent(grant)

    def test_making_form_data_private_is_not_challenged(self):
        """Making a public form and its data private needs no grant."""
        self.assert_challenged(self._patch({"public_data": True}))
        XForm.objects.filter(pk=self.xform.pk).update(shared=True, shared_data=True)

        response = self._patch({"public": False, "public_data": False})

        self.assertEqual(response.status_code, 200)
        self.xform.refresh_from_db()
        self.assertFalse(self.xform.shared)
        self.assertFalse(self.xform.shared_data)

    def test_an_invalid_update_keeps_the_grant(self):
        """Validation comes first, so a malformed public key does not spend it."""
        self.assert_challenged(self._patch({"public_data": True}))
        grant = self._grant()

        response = self._patch(
            {"public_data": True, "public_key": "not-a-key"},
            self._with_grant(grant),
        )

        self.assertEqual(response.status_code, 400)
        self.assertTrue(spend_grant(self.user.pk, self.audience, grant))
        self.xform.refresh_from_db()
        self.assertFalse(self.xform.shared_data)


@gating(GATE_SHARE_FORM_ADMIN)
class TestShareFormThroughMetaPermsGate(StepUpGateTestCase):
    """A form's meta permissions can turn an editor share into an owner one,
    so the gate counts the role the share ends up granting."""

    audience = GATE_SHARE_FORM_ADMIN

    def setUp(self):
        super().setUp()
        self._publish_xls_form_to_project()
        self.alice = self._user("alice")
        self._set_meta_perms(EDITOR_BECOMES_OWNER)

    def _share(self, username, role, headers=None):
        view = XFormViewSet.as_view({"post": "share"})
        request = self.factory.post(
            "/",
            data={"username": username, "role": role},
            **{**self.extra, **(headers or {})},
        )
        return view(request, pk=self.xform.pk)

    def test_an_editor_share_made_owner_is_challenged(self):
        """The 401 names the audience and the user gets no role."""
        response = self._share("alice", EditorRole.name)

        self.assert_challenged(response)
        self.assertFalse(OwnerRole.user_has_role(self.alice, self.xform))
        self.assertFalse(EditorRole.user_has_role(self.alice, self.xform))

    def test_a_grant_lets_the_editor_share_through_as_owner(self):
        """With a grant the meta permissions make the editor an owner."""
        grant = self._grant()

        response = self._share("alice", EditorRole.name, self._with_grant(grant))

        self.assertEqual(response.status_code, 204)
        self.assertTrue(OwnerRole.user_has_role(self.alice, self.xform))
        self.assert_spent(grant)

    def test_an_editor_share_kept_below_admin_is_not_challenged(self):
        """Meta permissions without an admin slot leave an editor an editor."""
        self.assert_challenged(self._share("alice", EditorRole.name))
        self._set_meta_perms(EDITOR_STAYS_BELOW_ADMIN)

        response = self._share("alice", EditorRole.name)

        self.assertEqual(response.status_code, 204)
        self.assertTrue(EditorMinorRole.user_has_role(self.alice, self.xform))
        self.assertFalse(ManagerRole.user_has_role(self.alice, self.xform))


@gating(GATE_SHARE_PROJECT_ADMIN)
class TestShareProjectThroughMetaPermsGate(StepUpGateTestCase):
    """A project share applies each form's meta permissions, so an editor
    share on a project holding a form that makes editors managers appoints
    a manager of that form."""

    audience = GATE_SHARE_PROJECT_ADMIN

    def setUp(self):
        super().setUp()
        self._publish_xls_form_to_project()
        self.alice = self._user("alice")
        self._set_meta_perms(EDITOR_BECOMES_MANAGER)

    def _share(self, role, headers=None):
        view = ProjectViewSet.as_view({"put": "share"})
        request = self.factory.put(
            "/",
            data={"username": "alice", "role": role},
            **{**self.extra, **(headers or {})},
        )
        return view(request, pk=self.project.pk)

    def test_an_editor_share_made_manager_of_a_form_is_challenged(self):
        """The 401 names the audience and the user gets no role."""
        response = self._share(EditorRole.name)

        self.assert_challenged(response)
        self.assertFalse(EditorRole.user_has_role(self.alice, self.project))
        self.assertFalse(ManagerRole.user_has_role(self.alice, self.xform))

    def test_a_grant_lets_the_editor_share_through(self):
        """With a grant the user is an editor of the project and a manager
        of its form."""
        grant = self._grant()

        response = self._share(EditorRole.name, self._with_grant(grant))

        self.assertEqual(response.status_code, 204)
        self.assertTrue(EditorRole.user_has_role(self.alice, self.project))
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.xform))
        self.assert_spent(grant)

    def test_an_editor_share_kept_below_admin_is_not_challenged(self):
        """Meta permissions without an admin slot leave an editor an editor."""
        self.assert_challenged(self._share(EditorRole.name))
        self._set_meta_perms(EDITOR_STAYS_BELOW_ADMIN)

        response = self._share(EditorRole.name)

        self.assertEqual(response.status_code, 204)
        self.assertTrue(EditorRole.user_has_role(self.alice, self.project))
        self.assertFalse(ManagerRole.user_has_role(self.alice, self.xform))

    def _queue_an_editor_share_kept_below_admin(self):
        """Share as editor while no form makes editors admins. Patching the
        task holds the share back, and the call it got is returned."""
        self.assert_challenged(self._share(EditorRole.name))
        self._set_meta_perms(EDITOR_STAYS_BELOW_ADMIN)
        with patch(SHARE_TASK) as task:
            self.assertEqual(self._share(EditorRole.name).status_code, 204)
        self.assertFalse(EditorRole.user_has_role(self.alice, self.project))
        return task.apply_async.call_args.kwargs

    @staticmethod
    def _run(queued):
        share_project_async(*queued["args"], **(queued["kwargs"] or {}))

    def test_a_queued_share_does_not_apply_meta_perms_set_after_the_check(self):
        """Meta permissions that make editors managers can be set before the
        queued share runs. The share then writes nothing."""
        queued = self._queue_an_editor_share_kept_below_admin()
        self._set_meta_perms(EDITOR_BECOMES_MANAGER)

        self._run(queued)

        self.assertFalse(ManagerRole.user_has_role(self.alice, self.xform))
        self.assertFalse(EditorRole.user_has_role(self.alice, self.project))

    def test_a_queued_share_still_applies_where_nothing_promotes_it(self):
        """The repeat check passes a share that grants no admin role."""
        queued = self._queue_an_editor_share_kept_below_admin()

        self._run(queued)

        self.assertTrue(EditorRole.user_has_role(self.alice, self.project))
        self.assertFalse(ManagerRole.user_has_role(self.alice, self.xform))


@gating(
    GATE_INVITE_PROJECT_ADMIN,
    PROJECT_INVITATION_URL={"*": "https://example.com/register"},
)
@patch(
    "onadata.libs.serializers.project_invitation_serializer"
    ".send_project_invitation_email_async.delay"
)
class TestInviteThroughMetaPermsGate(StepUpGateTestCase):
    """Accepting an invitation shares the project, meta permissions
    included, so an editor invitation to a project whose form makes editors
    owners needs the same proof as an owner one."""

    audience = GATE_INVITE_PROJECT_ADMIN

    def setUp(self):
        super().setUp()
        self._publish_xls_form_to_project()
        self._set_meta_perms(EDITOR_BECOMES_OWNER)

    def _invite(self, role, headers=None):
        view = ProjectViewSet.as_view({"post": "invitations"})
        request = self.factory.post(
            "/",
            data=json.dumps({"email": "jane@example.com", "role": role}),
            content_type="application/json",
            **{**self.extra, **(headers or {})},
        )
        return view(request, pk=self.project.pk)

    def test_an_editor_invitation_made_owner_is_challenged(self, _send):
        """The 401 names the audience and no invitation is made."""
        response = self._invite(EditorRole.name)

        self.assert_challenged(response)
        self.assertFalse(self.project.invitations.exists())

    def test_a_grant_lets_the_invitation_through(self, _send):
        """With a grant the editor invitation is made."""
        grant = self._grant()

        response = self._invite(EditorRole.name, self._with_grant(grant))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.project.invitations.get().role, EditorRole.name)
        self.assert_spent(grant)

    def test_an_editor_invitation_kept_below_admin_is_not_challenged(self, _send):
        """Meta permissions without an admin slot leave an editor an editor."""
        self.assert_challenged(self._invite(EditorRole.name))
        self._set_meta_perms(EDITOR_STAYS_BELOW_ADMIN)

        response = self._invite(EditorRole.name)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(self.project.invitations.get().role, EditorRole.name)


@gating(GATE_PUBLISH_DATA)
class TestShareWithTheAnonymousUser(StepUpGateTestCase):
    """Signed-out requests act as the anonymous user. A share with it makes
    the data readable without signing in, so neither share route accepts it.
    """

    audience = GATE_PUBLISH_DATA

    def setUp(self):
        super().setUp()
        self._publish_xls_form_to_project()
        self.anonymous = get_user_model().objects.get_or_create(
            username=settings.ANONYMOUS_DEFAULT_USERNAME
        )[0]
        self.alice = self._user("alice")

    def _share_form(self, username):
        view = XFormViewSet.as_view({"post": "share"})
        request = self.factory.post(
            "/", data={"username": username, "role": ReadOnlyRole.name}, **self.extra
        )
        return view(request, pk=self.xform.pk)

    def _share_project(self, username):
        view = ProjectViewSet.as_view({"put": "share"})
        request = self.factory.put(
            "/", data={"username": username, "role": ReadOnlyRole.name}, **self.extra
        )
        return view(request, pk=self.project.pk)

    def test_a_form_share_with_the_anonymous_user_is_refused(self):
        """A read-only share is not an admin share, so no gate stops it."""
        self.assertEqual(self._share_form("alice").status_code, 204)
        self.assertTrue(ReadOnlyRole.user_has_role(self.alice, self.xform))

        response = self._share_form(self.anonymous.username)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data, {0: {"username": ["Cannot share with the anonymous user."]}}
        )
        self.assertFalse(ReadOnlyRole.user_has_role(self.anonymous, self.xform))

    def test_a_project_share_with_the_anonymous_user_is_refused(self):
        """The share would reach every form in the project."""
        self.assertEqual(self._share_project("alice").status_code, 204)

        response = self._share_project(self.anonymous.username)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(
            response.data, {"username": ["Cannot share with the anonymous user."]}
        )
        self.assertFalse(ReadOnlyRole.user_has_role(self.anonymous, self.project))
        self.assertFalse(ReadOnlyRole.user_has_role(self.anonymous, self.xform))

# -*- coding: utf-8 -*-
"""
Tests for an organisation requiring two-factor for protected actions on what
it owns: the setting, the gate on changing it, and its enforcement.

Every test refusing a user with no factor runs under ``skip_gate``, so the
organisation setting is the only reason for the refusal. Each also shows the
same request going through once the setting is cleared.
"""

from django.core.cache import cache
from django.db import connection
from django.test import override_settings
from django.test.utils import CaptureQueriesContext

from django_otp.plugins.otp_totp.models import TOTPDevice
from oidc.stepup_grants import spend_grant

from onadata.apps.api.models.organization_profile import OrganizationProfile
from onadata.apps.api.tests.viewsets.test_abstract_viewset import TestAbstractViewSet
from onadata.apps.api.viewsets.organization_profile_viewset import (
    OrganizationProfileViewSet,
)
from onadata.apps.api.viewsets.project_viewset import ProjectViewSet
from onadata.apps.api.viewsets.user_profile_viewset import UserProfileViewSet
from onadata.apps.api.viewsets.v2.organization_profile_viewset import (
    OrganizationProfileViewSet as OrganizationProfileViewSetV2,
)
from onadata.apps.api.viewsets.xform_viewset import XFormViewSet
from onadata.libs.permissions import ManagerRole
from onadata.libs.stepup.capabilities import account_capabilities
from onadata.libs.stepup.policy import (
    GATE_ORG_TWO_FACTOR_POLICY,
    ORG_SCOPED_ACTIONS,
    gated_actions,
)
from onadata.libs.test_utils.stepup import (
    StepUpGateTestCase,
    gating,
)


@override_settings(ENABLE_TWO_FACTOR=True)
class OrgTwoFactorTestCase(TestAbstractViewSet):
    """``self.user`` owns the ``denoinc`` organisation and has no factor.

    OnaData manages the second factor here, so the requirement applies."""

    def setUp(self):
        super().setUp()
        self._org_create()
        username = self.organization.user.username
        self.org_url = f"http://testserver/api/v1/users/{username}"

    def tearDown(self):
        super().tearDown()
        cache.clear()

    def _patch_org(self, data, headers=None, viewset=OrganizationProfileViewSet):
        view = viewset.as_view({"patch": "partial_update"})
        request = self.factory.patch(
            "/", data=data, format="json", **{**self.extra, **(headers or {})}
        )
        return view(request, user="denoinc")

    def _get_org(self, extra=None, viewset=OrganizationProfileViewSet):
        view = viewset.as_view({"get": "retrieve"})
        request = self.factory.get("/", **(self.extra if extra is None else extra))
        return view(request, user="denoinc")

    def _required(self):
        return OrganizationProfile.objects.get(
            pk=self.organization.pk
        ).two_factor_required_actions

    def _require(self, actions):
        OrganizationProfile.objects.filter(pk=self.organization.pk).update(
            two_factor_required_actions=actions
        )
        self.assertEqual(self._required(), actions)

    def assert_enrol_required(self, response):
        """Refused by an organisation's requirement, which the body names
        with the action it requires."""
        self.assertEqual(response.status_code, 403, response.data)
        self.assertEqual(
            set(response.data), {"error", "audience", "organization"}, response.data
        )
        self.assertEqual(response.data["error"], "enrol_required")
        self.assertIn(response.data["audience"], ORG_SCOPED_ACTIONS)
        self.assertTrue(
            OrganizationProfile.objects.filter(
                user__username=response.data["organization"]
            ).exists()
        )


@gating("publish-data", "share-project-admin", "change-password")
class TestTwoFactorRequiredActionsField(OrgTwoFactorTestCase):
    def test_an_owner_sets_the_actions_deduplicated_and_sorted(self):
        """An owner sets the actions deduplicated and sorted."""
        response = self._patch_org(
            {
                "two_factor_required_actions": [
                    "share-project-admin",
                    "publish-data",
                    "share-project-admin",
                ]
            }
        )

        self.assertEqual(response.status_code, 200, response.data)
        expected = ["publish-data", "share-project-admin"]
        self.assertEqual(response.data["two_factor_required_actions"], expected)
        self.assertEqual(self._required(), expected)

    def test_an_owner_sets_all(self):
        """An owner sets ``["all"]``."""
        response = self._patch_org({"two_factor_required_actions": ["all"]})

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self._required(), ["all"])

    def test_an_owner_clears_the_actions(self):
        """An owner clears the actions."""
        self._require(["all"])

        response = self._patch_org({"two_factor_required_actions": []})

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self._required(), [])

    def test_an_unknown_action_is_rejected(self):
        """An unknown action is rejected."""
        for actions in (["no-such-action"], ["publish-data", "change-password"]):
            response = self._patch_org({"two_factor_required_actions": actions})

            self.assertEqual(response.status_code, 400, actions)
            self.assertIn("two_factor_required_actions", response.data)
        self.assertEqual(self._required(), [])

    def test_a_list_longer_than_every_action_is_rejected_unechoed(self):
        """The length is checked before the entries, so no entry is echoed
        back."""
        self.assertEqual(
            self._patch_org(
                {"two_factor_required_actions": sorted(ORG_SCOPED_ACTIONS)}
            ).status_code,
            200,
        )
        self._require([])
        actions = [f"unknown-{index}" for index in range(len(ORG_SCOPED_ACTIONS) + 2)]

        response = self._patch_org({"two_factor_required_actions": actions})

        self.assertEqual(response.status_code, 400)
        errors = [str(error) for error in response.data["two_factor_required_actions"]]
        self.assertTrue(any("no more than" in error for error in errors), errors)
        self.assertNotIn("unknown-0", " ".join(errors))
        self.assertEqual(self._required(), [])

    def test_a_long_unknown_action_is_rejected_unechoed(self):
        """An entry longer than every action is refused before it is checked
        against the actions, so it is not echoed back."""
        longest = max(map(len, ORG_SCOPED_ACTIONS))
        action = "x" * (longest + 1)

        response = self._patch_org({"two_factor_required_actions": [action]})

        self.assertEqual(response.status_code, 400)
        errors = str(response.data["two_factor_required_actions"])
        self.assertIn(str(longest), errors)
        self.assertNotIn(action, errors)
        self.assertEqual(self._required(), [])

    def test_all_mixed_with_other_actions_is_rejected(self):
        """``"all"`` mixed with other actions is rejected."""
        response = self._patch_org(
            {"two_factor_required_actions": ["all", "publish-data"]}
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("two_factor_required_actions", response.data)
        self.assertEqual(self._required(), [])

    def test_anonymous_users_do_not_see_the_fields(self):
        """Anonymous users do not see the fields."""
        response = self._get_org()
        self.assertEqual(response.data["two_factor_required_actions"], [])
        self.assertIn("two_factor_action_choices", response.data)

        response = self._get_org(extra={})

        self.assertEqual(response.status_code, 200)
        self.assertNotIn("two_factor_required_actions", response.data)
        self.assertNotIn("two_factor_action_choices", response.data)

    def test_choices_are_the_gated_org_scoped_actions(self):
        """change-password is gated but concerns only the user's account."""
        response = self._get_org()

        self.assertEqual(
            response.data["two_factor_action_choices"],
            ["publish-data", "share-project-admin"],
        )

    @gating()
    def test_choices_are_empty_when_nothing_is_gated(self):
        """Choices are empty when nothing is gated."""
        # setUp cached the profile under the class's settings.
        cache.clear()

        response = self._get_org()

        self.assertEqual(response.data["two_factor_action_choices"], [])


REQUIRE_ALL = {"two_factor_required_actions": ["all"]}

NOT_MANAGED_HERE = {
    "local mode, two-factor off": {
        "STEP_UP": {"MODE": "local", "ACTIONS": ["publish-data"]},
        "ENABLE_TWO_FACTOR": False,
    },
    "federated mode": {
        "STEP_UP": {"MODE": "federated", "ACTIONS": ["publish-data"]},
        "ENABLE_TWO_FACTOR": True,
    },
}


class TestRequirementWhereOnaDataDoesNotManageTheFactor(OrgTwoFactorTestCase):
    """The requirement has no effect there, so an owner can only clear it.

    The base class makes OnaData manage the factor, and the tests in
    ``TestTwoFactorRequiredActionsField`` show a requirement saved then."""

    def _each_deployment(self, test):
        for name, overrides in NOT_MANAGED_HERE.items():
            with self.subTest(name), override_settings(**overrides):
                cache.clear()
                self.assertFalse(account_capabilities()["orgTwoFactorRequirement"])
                test()

    def test_the_choices_are_empty(self):
        """The choices are empty."""

        def test():
            response = self._get_org()

            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.data["two_factor_action_choices"], [])

        self._each_deployment(test)

    def test_a_requirement_is_rejected(self):
        """A requirement is rejected."""

        def test():
            response = self._patch_org(
                {"two_factor_required_actions": ["publish-data"]}
            )

            self.assertEqual(response.status_code, 400)
            self.assertIn("two_factor_required_actions", response.data)
            self.assertEqual(self._required(), [])

        self._each_deployment(test)

    def test_a_requirement_is_rejected_on_create(self):
        """A requirement is rejected on create."""

        def test():
            view = OrganizationProfileViewSet.as_view({"post": "create"})
            request = self.factory.post(
                "/",
                data={"org": "acme", "name": "Acme", "email": "", **REQUIRE_ALL},
                format="json",
                **self.extra,
            )

            response = view(request)

            self.assertEqual(response.status_code, 400)
            self.assertIn("two_factor_required_actions", response.data)
            self.assertFalse(
                OrganizationProfile.objects.filter(user__username="acme").exists()
            )

        self._each_deployment(test)

    def test_an_owner_clears_an_old_requirement(self):
        """An owner clears an old requirement."""

        def test():
            self._require(["all"])

            response = self._patch_org({"two_factor_required_actions": []})

            self.assertEqual(response.status_code, 200, response.data)
            self.assertEqual(self._required(), [])

        self._each_deployment(test)


POLICY_AND_PUBLISH = {
    "MODE": "local",
    "NO_FACTOR_POLICY": "skip_gate",
    "ACTIONS": [GATE_ORG_TWO_FACTOR_POLICY, "publish-data"],
}


@override_settings(STEP_UP=POLICY_AND_PUBLISH)
class TestAnOldRequirementWithTwoFactorOff(OrgTwoFactorTestCase):
    """With ``ENABLE_TWO_FACTOR`` off nobody can enrol, so a requirement
    stored earlier binds no one, even where changing it is gated."""

    def setUp(self):
        super().setUp()
        self._project_create({"owner": self.org_url})
        self._require(["all"])

    def _publish(self):
        view = ProjectViewSet.as_view({"patch": "partial_update"})
        request = self.factory.patch("/", data={"public": True}, **self.extra)
        return view(request, pk=self.project.pk)

    def test_a_publish_and_a_clear_go_through(self):
        """Both go through, though both are refused while OnaData manages
        the factor."""
        self.assert_enrol_required(self._publish())
        self.assert_enrol_required(self._patch_org({"two_factor_required_actions": []}))

        with override_settings(ENABLE_TWO_FACTOR=False):
            published = self._publish()
            cleared = self._patch_org({"two_factor_required_actions": []})

        self.assertEqual(published.status_code, 200, published.data)
        self.project.refresh_from_db()
        self.assertTrue(self.project.shared)
        self.assertEqual(cleared.status_code, 200, cleared.data)
        self.assertEqual(self._required(), [])


@gating(GATE_ORG_TWO_FACTOR_POLICY)
class TestAnUpdateLocksTheOrganisation(OrgTwoFactorTestCase):
    """The save writes the whole row, the policy too. Without a row lock, an
    edit that loads the profile before another request sets a policy, and
    saves after it, writes the old policy back. The update locks the row also
    where nothing is gated: a policy set then has effect once gating starts.

    An update of the organisation's profile through ``/profiles`` writes the
    same profile row and the user row. Both endpoints lock the profile row
    before they write the user row, so the two cannot deadlock.
    """

    def _statements(self, patch):
        with CaptureQueriesContext(connection) as queries:
            response = patch()

        self.assertEqual(response.status_code, 200, response.data)
        return [query["sql"] for query in queries.captured_queries]

    def _assert_locked_before(self, statements, locked_table, *written_tables):
        locks = [
            index
            for index, sql in enumerate(statements)
            if sql.startswith("SELECT")
            and "FOR UPDATE" in sql
            and f'"{locked_table}"' in sql
        ]
        self.assertTrue(locks, statements)
        for table in written_tables:
            writes = [
                index
                for index, sql in enumerate(statements)
                if sql.startswith(f'UPDATE "{table}"')
            ]
            self.assertTrue(writes, (table, statements))
            self.assertLess(locks[0], writes[0], table)

    def _assert_org_update_locks_first(self):
        statements = self._statements(lambda: self._patch_org({"name": "Renamed"}))
        self._assert_locked_before(
            statements,
            "api_organizationprofile",
            "auth_user",
            "api_organizationprofile",
        )

    def _patch_profile(self, data, username="denoinc"):
        view = UserProfileViewSet.as_view({"patch": "partial_update"})
        request = self.factory.patch("/", data=data, format="json", **self.extra)
        return view(request, user=username)

    def test_the_row_is_read_for_update_before_the_save(self):
        """The row is locked before the user row and the profile are saved."""
        self._assert_org_update_locks_first()

    @gating()
    def test_the_row_is_locked_where_nothing_is_gated(self):
        """Where nothing is gated, the row is locked before any save."""
        self.assertEqual(gated_actions(), frozenset())
        self._assert_org_update_locks_first()

    @gating()
    def test_a_profiles_update_locks_the_profile_first(self):
        """Where nothing is gated, ``/profiles`` locks the organisation's
        profile row before it saves the user row.
        """
        self.assertEqual(gated_actions(), frozenset())
        statements = self._statements(lambda: self._patch_profile({"city": "Nairobi"}))
        self._assert_locked_before(
            statements, "main_userprofile", "auth_user", "main_userprofile"
        )

    def test_a_person_profiles_update_locks_where_an_action_is_gated(self):
        """Where an action is gated, a person's profile update locks the row
        before it saves it.
        """
        self.assertTrue(gated_actions())
        statements = self._statements(
            lambda: self._patch_profile({"city": "Nairobi"}, self.user.username)
        )
        self._assert_locked_before(statements, "main_userprofile", "main_userprofile")

    @gating()
    def test_a_person_profiles_update_takes_no_lock_where_nothing_is_gated(self):
        """Where nothing is gated, a person's profile update locks no row.

        Their settings page saves the user row first, with no lock.
        """
        self.assertEqual(gated_actions(), frozenset())
        statements = self._statements(
            lambda: self._patch_profile({"city": "Nairobi"}, self.user.username)
        )
        self.assertTrue(
            [sql for sql in statements if sql.startswith('UPDATE "main_userprofile"')],
            statements,
        )
        self.assertFalse([sql for sql in statements if "FOR UPDATE" in sql], statements)


@gating(GATE_ORG_TWO_FACTOR_POLICY, "require-auth-toggle")
class TestTwoFactorPolicyGate(StepUpGateTestCase, OrgTwoFactorTestCase):
    """Changing the setting is itself a protected action. ``self.user`` has a
    factor here."""

    audience = GATE_ORG_TWO_FACTOR_POLICY

    def test_changing_the_actions_is_challenged(self):
        """Changing the actions is challenged."""
        response = self._patch_org({"two_factor_required_actions": ["all"]})

        self.assert_challenged(response)
        self.assertEqual(self._required(), [])

    def test_a_grant_lets_the_change_through(self):
        """A grant lets the change through."""
        grant = self._grant()

        response = self._patch_org(
            {"two_factor_required_actions": ["all"]}, self._with_grant(grant)
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self._required(), ["all"])
        self.assert_spent(grant)

    def test_writing_back_the_same_actions_is_not_challenged(self):
        """Writing back the same actions is not challenged."""
        self._require(["publish-data", "share-project-admin"])
        self.assert_challenged(
            self._patch_org({"two_factor_required_actions": ["publish-data"]})
        )

        response = self._patch_org(
            {
                "two_factor_required_actions": [
                    "share-project-admin",
                    "publish-data",
                ],
                "name": "Dennis Inc",
            }
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(self._required(), ["publish-data", "share-project-admin"])

    def test_changing_it_with_require_auth_is_refused_whole(self):
        """Changing it with ``require_auth`` is refused whole."""
        response = self._patch_org(
            {"two_factor_required_actions": ["all"], "require_auth": True}
        )

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data["error"], "one_gated_change_per_request")
        self.assertEqual(self._required(), [])

    def test_an_owner_with_no_factor_is_refused_once_the_org_requires_it(self):
        """An owner with no factor is refused once the org requires it."""
        TOTPDevice.objects.filter(user=self.user).delete()
        self.assertEqual(
            self._patch_org({"two_factor_required_actions": ["all"]}).status_code,
            200,
        )

        response = self._patch_org({"two_factor_required_actions": []})

        self.assert_enrol_required(response)
        self.assertEqual(self._required(), ["all"])

    def test_a_requirement_that_does_not_list_itself_still_guards_itself(self):
        """A requirement that does not list itself still guards itself."""
        TOTPDevice.objects.filter(user=self.user).delete()
        self._require(["publish-data"])
        self.assertEqual(self._required(), ["publish-data"])

        response = self._patch_org({"two_factor_required_actions": []})

        self.assertEqual(response.status_code, 403, response.data)
        self.assertEqual(
            response.data,
            {
                "error": "enrol_required",
                "audience": GATE_ORG_TWO_FACTOR_POLICY,
                "organization": "denoinc",
            },
        )
        self.assertEqual(self._required(), ["publish-data"])


@gating(GATE_ORG_TWO_FACTOR_POLICY, "publish-data", "change-password")
class TestTwoFactorSettingOnV2(StepUpGateTestCase, OrgTwoFactorTestCase):
    """The v2 endpoint exposes and gates the setting as v1 does, and a change
    through it reaches both versions' caches."""

    audience = GATE_ORG_TWO_FACTOR_POLICY

    def _patch_v2(self, data, headers=None):
        return self._patch_org(data, headers, viewset=OrganizationProfileViewSetV2)

    def _get_both(self):
        return (
            self._get_org(viewset=OrganizationProfileViewSet),
            self._get_org(viewset=OrganizationProfileViewSetV2),
        )

    def test_reads_the_fields(self):
        """Reads the fields."""
        self._require(["publish-data"])

        response = self._get_org(viewset=OrganizationProfileViewSetV2)

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.data["two_factor_required_actions"], ["publish-data"])
        self.assertEqual(
            response.data["two_factor_action_choices"],
            [GATE_ORG_TWO_FACTOR_POLICY, "publish-data"],
        )
        anonymous = self._get_org(extra={}, viewset=OrganizationProfileViewSetV2)
        self.assertNotIn("two_factor_required_actions", anonymous.data)
        self.assertNotIn("two_factor_action_choices", anonymous.data)

    def test_a_grant_lets_the_change_through_and_refreshes_both_caches(self):
        """A grant lets the change through and refreshes both caches."""
        for cached in self._get_both():
            self.assertEqual(cached.data["two_factor_required_actions"], [])
        grant = self._grant()

        response = self._patch_v2(
            {"two_factor_required_actions": ["publish-data", "publish-data"]},
            self._with_grant(grant),
        )

        self.assertEqual(response.status_code, 200, response.data)
        self.assertEqual(response.data["two_factor_required_actions"], ["publish-data"])
        self.assertEqual(self._required(), ["publish-data"])
        self.assert_spent(grant)
        for fresh in self._get_both():
            self.assertEqual(
                fresh.data["two_factor_required_actions"], ["publish-data"]
            )

    def test_an_invalid_value_is_rejected_and_keeps_the_grant(self):
        """An invalid value is rejected and keeps the grant."""
        grant = self._grant()

        response = self._patch_v2(
            {"two_factor_required_actions": ["all", "publish-data"]},
            self._with_grant(grant),
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("two_factor_required_actions", response.data)
        self.assertEqual(self._required(), [])
        self.assertTrue(spend_grant(self.user.pk, self.audience, grant))


@gating(GATE_ORG_TWO_FACTOR_POLICY, "publish-data")
class TestTwoFactorRequiredActionsOnCreate(StepUpGateTestCase, OrgTwoFactorTestCase):
    """The creator sets a requirement without a grant, as with require_auth.
    ``self.user`` has a factor here, so a gate would challenge."""

    audience = GATE_ORG_TWO_FACTOR_POLICY

    def _create(self, data, viewset=OrganizationProfileViewSet):
        view = viewset.as_view({"post": "create"})
        request = self.factory.post(
            "/",
            data={"org": "acme", "name": "Acme", "email": "", **data},
            format="json",
            **self.extra,
        )
        return view(request)

    def _acme(self):
        return OrganizationProfile.objects.filter(user__username="acme").first()

    def test_creating_applies_the_requested_actions_without_a_grant(self):
        """Creating applies the requested actions without a grant."""
        for viewset, org in (
            (OrganizationProfileViewSet, "acme"),
            (OrganizationProfileViewSetV2, "acme2"),
        ):
            response = self._create(
                {"org": org, "two_factor_required_actions": ["all"]}, viewset
            )

            self.assertEqual(response.status_code, 201, response.data)
            self.assertEqual(response.data["two_factor_required_actions"], ["all"])
            self.assertEqual(
                OrganizationProfile.objects.get(
                    user__username=org
                ).two_factor_required_actions,
                ["all"],
            )

    def test_creating_stores_the_actions_deduplicated_and_sorted(self):
        """Creating stores the actions deduplicated and sorted."""
        response = self._create(
            {
                "two_factor_required_actions": [
                    "publish-data",
                    GATE_ORG_TWO_FACTOR_POLICY,
                    "publish-data",
                ]
            }
        )

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(
            self._acme().two_factor_required_actions,
            [GATE_ORG_TWO_FACTOR_POLICY, "publish-data"],
        )

    def test_creating_without_the_field_requires_nothing(self):
        """Creating without the field requires nothing."""
        response = self._create({})

        self.assertEqual(response.status_code, 201, response.data)
        self.assertEqual(self._acme().two_factor_required_actions, [])

    def test_creating_with_an_invalid_value_creates_nothing(self):
        """Creating with an invalid value creates nothing."""
        response = self._create({"two_factor_required_actions": ["all", "x"]})

        self.assertEqual(response.status_code, 400)
        self.assertIn("two_factor_required_actions", response.data)
        self.assertIsNone(self._acme())


ENFORCED = (
    "share-project-admin",
    "publish-data",
    "transfer-project",
    "regenerate-api-key",
)


@gating(*ENFORCED)
class TestOrgTwoFactorEnforcement(OrgTwoFactorTestCase):
    def setUp(self):
        super().setUp()
        self._project_create({"owner": self.org_url})
        self.assertEqual(self.project.organization, self.organization.user)
        self.alice = self._create_user("alice", "alice", create_profile=True)

    def _share(self, role=ManagerRole.name, headers=None):
        view = ProjectViewSet.as_view({"put": "share"})
        request = self.factory.put(
            "/",
            data={"username": "alice", "role": role},
            **{**self.extra, **(headers or {})},
        )
        return view(request, pk=self.project.pk)

    def _patch_project(self, project, data):
        view = ProjectViewSet.as_view({"patch": "partial_update"})
        request = self.factory.patch("/", data=data, **self.extra)
        return view(request, pk=project.pk)

    def _alice_manages(self):
        return ManagerRole.user_has_role(self.alice, self.project)

    def test_a_listed_action_is_refused_to_a_user_with_no_factor(self):
        """A listed action is refused to a user with no factor."""
        self._require(["share-project-admin"])

        response = self._share()

        self.assert_enrol_required(response)
        self.assertFalse(self._alice_manages())
        self._require([])
        self.assertEqual(self._share().status_code, 204)
        self.assertTrue(self._alice_manages())

    def test_an_action_the_org_does_not_list_is_allowed(self):
        """An action the org does not list is allowed."""
        self._require(["share-project-admin"])
        self.assert_enrol_required(self._share())
        self.assertFalse(self.project.shared)

        response = self._patch_project(self.project, {"public": True})

        self.assertEqual(response.status_code, 200, response.data)
        self.project.refresh_from_db()
        self.assertTrue(self.project.shared)

    def test_a_transfer_into_a_requiring_org_is_refused(self):
        """A transfer into a requiring org is refused."""
        self._project_create({"name": "personal"})
        personal = self.project
        self.assertEqual(personal.organization, self.user)
        self._require(["transfer-project"])

        response = self._patch_project(personal, {"owner": self.org_url})

        self.assert_enrol_required(response)
        personal.refresh_from_db()
        self.assertEqual(personal.organization, self.user)
        self._require([])
        response = self._patch_project(personal, {"owner": self.org_url})
        self.assertEqual(response.status_code, 200, response.data)
        personal.refresh_from_db()
        self.assertEqual(personal.organization, self.organization.user)

    def test_a_transfer_out_of_a_requiring_org_is_refused(self):
        """A transfer out of a requiring org is refused."""
        self._require(["transfer-project"])
        user_url = f"http://testserver/api/v1/users/{self.user.username}"

        response = self._patch_project(self.project, {"owner": user_url})

        self.assert_enrol_required(response)
        self.project.refresh_from_db()
        self.assertEqual(self.project.organization, self.organization.user)
        self._require([])
        response = self._patch_project(self.project, {"owner": user_url})
        self.assertEqual(response.status_code, 200, response.data)

    def _org_requiring_nothing(self):
        """A second organisation that ``self.user`` owns. ``self.organization``
        stays ``denoinc``."""
        home = self.organization
        self._org_create({"org": "otherinc"})
        other, self.organization = self.organization, home
        self.assertEqual(other.two_factor_required_actions, [])
        return other

    def test_a_transfer_out_of_an_org_requiring_anything_is_refused(self):
        """Once the project left ``denoinc``, only the account it moved to
        would decide whether it can be published."""
        other = self._org_requiring_nothing()
        other_url = f"http://testserver/api/v1/users/{other.user.username}"
        self._require(["publish-data"])

        response = self._patch_project(self.project, {"owner": other_url})

        self.assert_enrol_required(response)
        self.assert_enrol_required(self._patch_project(self.project, {"public": True}))
        self.project.refresh_from_db()
        self.assertEqual(self.project.organization, self.organization.user)
        self.assertFalse(self.project.shared)
        self._require([])
        response = self._patch_project(self.project, {"owner": other_url})
        self.assertEqual(response.status_code, 200, response.data)
        self.project.refresh_from_db()
        self.assertEqual(self.project.organization, other.user)

    def test_a_transfer_out_is_challenged_for_a_user_with_a_factor(self):
        """A user with a factor needs a grant, whatever the org requires."""
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)
        other = self._org_requiring_nothing()
        other_url = f"http://testserver/api/v1/users/{other.user.username}"
        self._require(["publish-data"])

        response = self._patch_project(self.project, {"owner": other_url})

        self.assertEqual(response.status_code, 401, response.data)
        self.assertEqual(response.data["audience"], "transfer-project")
        self.project.refresh_from_db()
        self.assertEqual(self.project.organization, self.organization.user)

    def test_moving_a_form_out_of_an_org_requiring_anything_is_refused(self):
        """A form moved to another organisation's project leaves the
        requirement too."""
        self._publish_xls_form_to_project()
        org_project = self.project
        self.assertEqual(self.xform.user, self.organization.user)
        other = self._org_requiring_nothing()
        self._project_create(
            {
                "name": "other project",
                "owner": f"http://testserver/api/v1/users/{other.user.username}",
            }
        )
        other_project = self.project
        self.assertEqual(other_project.organization, other.user)
        self._require(["publish-data"])
        view = XFormViewSet.as_view({"patch": "partial_update"})

        def move():
            request = self.factory.patch(
                "/",
                data={
                    "project": f"http://testserver/api/v1/projects/{other_project.pk}"
                },
                **self.extra,
            )
            return view(request, pk=self.xform.pk)

        self.assert_enrol_required(move())
        self.xform.refresh_from_db()
        self.assertEqual(self.xform.project, org_project)
        self._require([])
        self.assertEqual(move().status_code, 200)
        self.xform.refresh_from_db()
        self.assertEqual(self.xform.project, other_project)

    def test_publishing_an_org_form_is_refused(self):
        """Publishing an org form is refused."""
        self._publish_xls_form_to_project()
        self.assertEqual(self.xform.user, self.organization.user)
        self._require(["publish-data"])
        view = XFormViewSet.as_view({"patch": "partial_update"})

        def make_public():
            request = self.factory.patch("/", data={"public": True}, **self.extra)
            return view(request, pk=self.xform.pk)

        self.assert_enrol_required(make_public())
        self.xform.refresh_from_db()
        self.assertFalse(self.xform.shared)
        self._require([])
        self.assertEqual(make_public().status_code, 200)
        self.xform.refresh_from_db()
        self.assertTrue(self.xform.shared)

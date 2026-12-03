# -*- coding: utf-8 -*-
"""Tests for onadata.libs.stepup.organizations."""

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import TransactionTestCase, override_settings
from django.test.utils import CaptureQueriesContext

from onadata.apps.api.models.organization_profile import OrganizationProfile
from onadata.libs.stepup.organizations import organization_requirement
from onadata.libs.test_utils.lagging_replica import lagging_replica
from onadata.libs.tests.stepup.test_drf import _GateHarness

DENOINC_PUBLISH = ("denoinc", "publish-data")


@override_settings(ENABLE_TWO_FACTOR=True)
class OrgHarness(_GateHarness):
    """``denoinc`` is an organisation and ``tom`` a person. OnaData manages
    the second factor, so a requirement applies."""

    def setUp(self):
        super().setUp()
        self.org_user = get_user_model().objects.create(username="denoinc")
        self.organization = OrganizationProfile.objects.create(
            user=self.org_user, name="Dennis", creator=self.user
        )
        self.person = get_user_model().objects.create(username="tom")

    def _require(self, actions):
        OrganizationProfile.objects.filter(pk=self.organization.pk).update(
            two_factor_required_actions=actions
        )


class TestOrganizationRequirement(OrgHarness):
    def test_returns_the_organisation_that_requires_the_action(self):
        """Returns the organisation that requires the action."""
        self.assertIsNone(organization_requirement((self.org_user,), "publish-data"))
        self._require(["publish-data"])

        self.assertEqual(
            organization_requirement((self.org_user,), "publish-data"), DENOINC_PUBLISH
        )

    def test_any_of_several_actions_counts(self):
        """Any of several actions counts."""
        self._require(["rotate-org-key"])
        self.assertIsNone(organization_requirement((self.org_user,), "publish-data"))

        self.assertEqual(
            organization_requirement(
                (self.org_user,), ("publish-data", "rotate-org-key")
            ),
            ("denoinc", "rotate-org-key"),
        )

    def test_accepts_primary_keys(self):
        """Accepts primary keys."""
        self._require(["publish-data"])

        self.assertEqual(
            organization_requirement((self.org_user.pk,), "publish-data"),
            DENOINC_PUBLISH,
        )

    def test_refuses_an_owner_that_is_not_a_user_or_its_key(self):
        """An organisation's profile id is not its user id."""
        self._require(["publish-data"])

        for owner in (self.organization, str(self.org_user.pk), True):
            with self.subTest(owner=owner), self.assertRaises(TypeError):
                organization_requirement((owner,), "publish-data")

    def test_looks_up_every_owner_in_one_query(self):
        """Looks up every owner in one query."""
        self._require(["publish-data"])
        owners = (self.person, self.org_user, self.user.pk, None)

        with self.assertNumQueries(1):
            found = organization_requirement(owners, "publish-data")

        self.assertEqual(found, DENOINC_PUBLISH)

    def test_reads_the_organisations_in_user_order(self):
        """Several organisations can require the action. The database order
        is not stable, so the query sets the one the 403 names."""
        self._require(["publish-data"])

        with CaptureQueriesContext(connection) as captured:
            found = organization_requirement((self.org_user,), "publish-data")

        self.assertEqual(found, DENOINC_PUBLISH)
        sql = captured.captured_queries[-1]["sql"]
        # Django orders by position when the column is in the SELECT list.
        self.assertRegex(sql, r'^SELECT "main_userprofile"\."user_id"( AS "user_id")?,')
        self.assertRegex(sql, r'ORDER BY (1|"\w+"\."user_id") ASC')

    def test_no_query_for_an_account_action_or_no_owners(self):
        """No query for an account action or no owners."""
        self._require(["all"])

        with self.assertNumQueries(0):
            self.assertIsNone(
                organization_requirement((self.org_user,), "change-email")
            )
            self.assertIsNone(organization_requirement((), "publish-data"))

    def test_owners_are_read_lazily(self):
        """A generator of owners is not consumed for an account action."""
        consumed = []

        def owners():
            consumed.append(True)
            yield self.org_user

        organization_requirement(owners(), "change-email")

        self.assertEqual(consumed, [])
        self.assertIsNone(organization_requirement(owners(), "publish-data"))
        self.assertEqual(consumed, [True])


class TestRequirementWhereOnaDataDoesNotManageTheFactor(OrgHarness):
    """Nobody can enrol a factor there, so a stored requirement has no
    effect."""

    def test_a_stored_requirement_is_ignored_with_two_factor_off(self):
        """With ``ENABLE_TWO_FACTOR`` off, no organisation is read."""
        self._require(["all"])
        self.assertEqual(
            organization_requirement((self.org_user,), "publish-data"), DENOINC_PUBLISH
        )

        with override_settings(ENABLE_TWO_FACTOR=False), self.assertNumQueries(0):
            found = organization_requirement((self.org_user,), "publish-data")

        self.assertIsNone(found)

    def test_a_stored_requirement_is_ignored_in_federated_mode(self):
        """The identity provider owns the factor there."""
        self._require(["all"])
        self.assertEqual(
            organization_requirement((self.org_user,), "publish-data"), DENOINC_PUBLISH
        )

        with override_settings(STEP_UP={"MODE": "federated"}):
            found = organization_requirement((self.org_user,), "publish-data")

        self.assertIsNone(found)


class TestOrganizationRequirementPerAction(OrgHarness):
    """Owners given per action count only for that action."""

    def setUp(self):
        super().setUp()
        self.other_user = get_user_model().objects.create(username="otherinc")
        OrganizationProfile.objects.create(
            user=self.other_user,
            name="Other",
            creator=self.user,
            two_factor_required_actions=["rotate-org-key"],
        )

    def _owners(self):
        return {
            "rotate-org-key": (self.org_user,),
            "publish-data": (self.org_user, self.other_user),
        }

    def test_an_org_counts_only_for_the_actions_that_touch_it(self):
        """An org counts only for the actions that touch it."""
        actions = ("rotate-org-key", "publish-data")
        self.assertEqual(
            organization_requirement((self.org_user, self.other_user), actions),
            ("otherinc", "rotate-org-key"),
        )

        self.assertIsNone(organization_requirement(self._owners(), actions))

    def test_an_org_refuses_an_action_that_touches_it(self):
        """An org refuses an action that touches it."""
        self._require(["rotate-org-key"])

        found = organization_requirement(
            self._owners(), ("rotate-org-key", "publish-data")
        )

        self.assertEqual(found, ("denoinc", "rotate-org-key"))

    def test_an_action_missing_from_the_mapping_has_no_owners(self):
        """An action missing from the mapping has no owners."""
        self._require(["change-webhook"])
        self.assertEqual(
            organization_requirement((self.org_user,), "change-webhook"),
            ("denoinc", "change-webhook"),
        )

        self.assertIsNone(organization_requirement(self._owners(), "change-webhook"))

    def test_only_the_owners_of_the_actions_asked_for_are_read(self):
        """Only the owners of the actions asked for are read."""
        consumed = []

        def owners():
            consumed.append(True)
            yield self.other_user

        found = organization_requirement(
            {"grant-org-admin": (self.org_user,), "share-team-admin": owners()},
            "grant-org-admin",
        )

        self.assertIsNone(found)
        self.assertEqual(consumed, [])


@override_settings(ENABLE_TWO_FACTOR=True)
class TestRequirementReadsThePrimary(TransactionTestCase):
    """A replica that lags the primary can miss a requirement that the
    organisation has set. This needs a TransactionTestCase, as
    ``lagging_replica`` does."""

    def test_a_requirement_the_replica_does_not_have_yet_counts(self):
        """A requirement the replica does not have yet counts."""
        creator = get_user_model().objects.create(username="ana")
        org_user = get_user_model().objects.create(username="denoinc")
        organization = OrganizationProfile.objects.create(
            user=org_user, name="Dennis", creator=creator
        )

        with lagging_replica():
            OrganizationProfile.objects.filter(pk=organization.pk).update(
                two_factor_required_actions=["publish-data"]
            )
            stale = OrganizationProfile.objects.get(pk=organization.pk)
            self.assertEqual(stale.two_factor_required_actions, [])

            found = organization_requirement((org_user,), "publish-data")

        self.assertEqual(found, DENOINC_PUBLISH)

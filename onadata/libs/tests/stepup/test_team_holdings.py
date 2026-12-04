# -*- coding: utf-8 -*-
"""Tests for which projects and forms a team owns or manages, and so which
organisations govern joining it."""

from django.db import DEFAULT_DB_ALIAS, connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from guardian.shortcuts import get_perms
from multidb.pinning import use_master

from onadata.apps.api.models import Team
from onadata.apps.api.tests.viewsets.test_merged_xform_viewset import MD
from onadata.apps.logger.models import Project, XForm
from onadata.apps.logger.models.xform import XFormGroupObjectPermission
from onadata.apps.main.models import MetaData
from onadata.apps.main.tests.test_base import TestBase
from onadata.libs.permissions import EditorRole, ManagerRole, OwnerRole, get_role
from onadata.libs.stepup.owners import form_owners, team_holding_owners
from onadata.libs.stepup.sharing import team_admin_objects, team_reaches_admin_role
from onadata.libs.test_utils.lagging_replica import lagging_replica
from onadata.libs.test_utils.stepup import (
    EDITOR_BECOMES_MANAGER,
    EDITOR_STAYS_BELOW_ADMIN,
)
from onadata.libs.tests.stepup.test_owners import MergedDatasetTestCase
from onadata.libs.utils.common_tags import XFORM_META_PERMS

NOTHING = (set(), set())


class TestTeamAdminHoldings(TestBase):
    """``self.xform`` belongs to ``self.user`` and sits in ``self.project``,
    which ``denoinc`` owns. The team starts with no role on either."""

    def setUp(self):
        super().setUp()
        self.organization = self._create_organization("denoinc", "Dennis", self.user)
        # Creating a team grants its organisation's created_by permissions on it.
        self.organization.created_by = self.user
        self.organization.save(update_fields=["created_by"])
        self.team = Team.objects.create(
            name="denoinc#dreamteam",
            organization=self.organization.user,
            created_by=self.user,
        )
        self.project = Project.objects.create(
            name="org project",
            organization=self.organization.user,
            created_by=self.user,
        )
        self._publish_transportation_form()
        XForm.objects.filter(pk=self.xform.pk).update(project=self.project)
        self.xform.refresh_from_db()
        self.assertNotEqual(self.xform.user, self.organization.user)
        self.assertEqual(self.xform.project.organization, self.organization.user)
        self.assertIsNone(self._team_role_on(self.project))
        self.assertIsNone(self._team_role_on(self.xform))

    def _team_role_on(self, obj):
        return get_role(get_perms(self.team, obj), obj)

    def _holdings(self):
        projects, xforms = team_admin_objects([self.team])
        return (
            set(projects.values_list("pk", flat=True)),
            set(xforms.values_list("pk", flat=True)),
        )

    def _set_meta_perms(self, value):
        MetaData.xform_meta_permission(self.xform, data_value=value)
        self.assertEqual(MetaData.xform_meta_permission(self.xform).data_value, value)

    def _soft_delete(self, model, obj):
        model.objects.filter(pk=obj.pk).update(deleted_at=timezone.now())
        obj.refresh_from_db()
        self.assertIsNotNone(obj.deleted_at)

    def test_a_deleted_project_is_not_counted(self):
        """A deleted project is not counted."""
        ManagerRole.add(self.team, self.project)
        self.assertEqual(self._team_role_on(self.project), ManagerRole.name)
        self.assertEqual(self._holdings(), ({self.project.pk}, set()))

        self._soft_delete(Project, self.project)

        self.assertEqual(self._team_role_on(self.project), ManagerRole.name)
        self.assertEqual(self._holdings(), NOTHING)

    def test_a_deleted_form_is_not_counted(self):
        """A deleted form is not counted."""
        ManagerRole.add(self.team, self.xform)
        self.assertEqual(self._team_role_on(self.xform), ManagerRole.name)
        self.assertEqual(self._holdings(), (set(), {self.xform.pk}))

        self._soft_delete(XForm, self.xform)

        self.assertEqual(self._team_role_on(self.xform), ManagerRole.name)
        self.assertEqual(self._holdings(), NOTHING)

    def test_an_admin_role_held_directly_on_a_form_is_counted(self):
        """An admin role held directly on a form is counted."""
        for role in (ManagerRole, OwnerRole):
            with self.subTest(role=role.name):
                role.add(self.team, self.xform)
                self.assertEqual(self._team_role_on(self.xform), role.name)
                self.assertIsNone(self._team_role_on(self.project))

                self.assertEqual(self._holdings(), (set(), {self.xform.pk}))
                self.assertEqual(
                    set(team_holding_owners([self.team])),
                    {self.xform.user_id, self.organization.user_id},
                )

    def test_a_lesser_role_meta_perms_raise_to_manager_is_counted(self):
        """A lesser role that meta permissions raise to manager is counted."""
        self._set_meta_perms(EDITOR_BECOMES_MANAGER)
        EditorRole.add(self.team, self.xform)
        self.assertEqual(self._team_role_on(self.xform), EditorRole.name)

        self.assertEqual(self._holdings(), (set(), {self.xform.pk}))
        self.assertEqual(
            set(team_holding_owners([self.team])),
            {self.xform.user_id, self.organization.user_id},
        )

    def test_a_deleted_form_meta_perms_raise_to_manager_is_not_counted(self):
        """A deleted form whose meta permissions raise a role to manager is
        not counted."""
        self._set_meta_perms(EDITOR_BECOMES_MANAGER)
        EditorRole.add(self.team, self.xform)
        self.assertEqual(self._holdings(), (set(), {self.xform.pk}))

        self._soft_delete(XForm, self.xform)

        self.assertEqual(self._team_role_on(self.xform), EditorRole.name)
        self.assertEqual(self._holdings(), NOTHING)
        self.assertEqual(list(team_holding_owners([self.team])), [])

    def test_a_lesser_role_no_meta_perms_raise_is_not_counted(self):
        """A lesser role that no meta permissions raise is not counted."""
        EditorRole.add(self.team, self.xform)
        self.assertEqual(self._team_role_on(self.xform), EditorRole.name)
        meta_perms = list(
            self.xform.metadata_set.filter(data_type=XFORM_META_PERMS).values_list(
                "data_value", flat=True
            )
        )
        admin_roles = (ManagerRole.name, OwnerRole.name)
        self.assertFalse(
            [value for value in meta_perms if any(r in value for r in admin_roles)]
        )
        self.assertEqual(self._holdings(), NOTHING)

        self._set_meta_perms(EDITOR_STAYS_BELOW_ADMIN)

        self.assertEqual(self._team_role_on(self.xform), EditorRole.name)
        self.assertEqual(self._holdings(), NOTHING)
        self.assertEqual(list(team_holding_owners([self.team])), [])

    def test_a_team_managing_a_project_reaches_admin_in_one_query(self):
        """A team managing a project reaches admin in one query."""
        ManagerRole.add(self.team, self.project)
        self.assertEqual(self._team_role_on(self.project), ManagerRole.name)

        with self.assertNumQueries(1):
            self.assertTrue(team_reaches_admin_role(self.team))

    def _raise_to_manager(self, xform):
        MetaData.xform_meta_permission(xform, data_value=EDITOR_BECOMES_MANAGER)
        EditorRole.add(self.team, xform)
        self.assertEqual(self._team_role_on(xform), EditorRole.name)

    def _query_counts(self):
        calls = {
            "holdings": self._holdings,
            "owners": lambda: list(team_holding_owners([self.team])),
            "reaches": lambda: team_reaches_admin_role(self.team),
        }
        counts = {}
        for name, call in calls.items():
            with CaptureQueriesContext(connection) as captured:
                call()
            counts[name] = len(captured)
        return counts

    def test_the_query_count_does_not_grow_with_the_forms_held(self):
        """Every form is raised to manager by its meta permissions, so
        ``team_reaches_admin_role`` reads every query it can make."""
        self._raise_to_manager(self.xform)
        # Also warms the content type cache the counts would otherwise include.
        self.assertEqual(self._holdings(), (set(), {self.xform.pk}))
        one_form = self._query_counts()

        xforms = [self.xform]
        for id_string in ("a", "b", "c"):
            published = self._publish_markdown(
                MD, self.user, project=self.project, id_string=id_string
            )
            xform = XForm.objects.get(pk=published.pk)
            self._raise_to_manager(xform)
            xforms.append(xform)

        self.assertEqual(self._holdings(), (set(), {xform.pk for xform in xforms}))
        self.assertEqual(self._query_counts(), one_form)

    def _meta_perms(self):
        return list(
            self.xform.metadata_set.filter(data_type=XFORM_META_PERMS).values_list(
                "data_value", flat=True
            )
        )

    def test_reads_the_primary(self):
        """The replica lags, so it misses both the team's editor role and the
        meta permissions that raise it to manager. ``TestBase`` is a
        TransactionTestCase, as ``lagging_replica`` needs."""
        with lagging_replica():
            MetaData.xform_meta_permission(
                self.xform, data_value=EDITOR_BECOMES_MANAGER
            )
            EditorRole.add(self.team, self.xform)
            self.assertFalse(
                XFormGroupObjectPermission.objects.filter(group=self.team).exists()
            )
            self.assertNotIn(EDITOR_BECOMES_MANAGER, self._meta_perms())
            with use_master:
                self.assertEqual(self._team_role_on(self.xform), EditorRole.name)
                self.assertEqual(self._meta_perms(), [EDITOR_BECOMES_MANAGER])

            projects, xforms = team_admin_objects([self.team], using=DEFAULT_DB_ALIAS)
            holdings = (
                set(projects.values_list("pk", flat=True)),
                set(xforms.values_list("pk", flat=True)),
            )

        self.assertEqual(holdings, (set(), {self.xform.pk}))


class TestTeamHoldingMergedSources(MergedDatasetTestCase):
    """``dreamteam`` belongs to ``denoinc``, which owns only the project of a
    source form of ``self.merged``."""

    def setUp(self):
        super().setUp()
        # Creating a team grants its organisation's created_by permissions on it.
        # The team signal reads the profile that ``self.org_user`` caches.
        profile = self.org_user.profile
        profile.created_by = self.user
        profile.save(update_fields=["created_by"])
        self.team = Team.objects.create(
            name="dreamteam", organization=self.org_user, created_by=self.user
        )
        self.merged_form = XForm.objects.get(pk=self.merged.pk)
        self.assertEqual(self.merged.project.organization, self.user)
        self.assertEqual(self.merged.user, self.user)

    def _manage(self, merged):
        xform = XForm.objects.get(pk=merged.pk)
        ManagerRole.add(self.team, xform)
        self.assertEqual(get_role(get_perms(self.team, xform), xform), ManagerRole.name)

    def test_a_merged_dataset_the_team_manages_counts_its_sources(self):
        """Its submissions are those of its source forms."""
        self._manage(self.merged)

        self.assertEqual(
            set(team_holding_owners([self.team])), {self.user.pk, self.org_user.pk}
        )

    def test_a_deleted_source_does_not_count(self):
        """The merged dataset serves no submissions of a deleted source, so
        the organisation owning only its project does not count. A webhook
        still reaches that source, so ``form_owners`` counts it."""
        self._manage(self.merged)
        XForm.objects.filter(pk=self.sources[1].pk).update(deleted_at=timezone.now())

        self.assertEqual(set(team_holding_owners([self.team])), {self.user.pk})
        self.assertIn(self.org_user.pk, set(form_owners(self.merged)))

    def test_the_query_count_does_not_grow_with_the_merged_datasets(self):
        """The sources of every merged dataset are read together."""
        self._manage(self.merged)
        # Also warms the content type cache the counts would otherwise include.
        list(team_holding_owners([self.team]))
        with CaptureQueriesContext(connection) as one:
            list(team_holding_owners([self.team]))
        self._manage(self._merge())
        self._manage(self._merge())

        with CaptureQueriesContext(connection) as three:
            owners = set(team_holding_owners([self.team]))

        self.assertIn(self.org_user.pk, owners)
        self.assertEqual(len(three.captured_queries), len(one.captured_queries))

    def test_reads_the_primary(self):
        """The replica lags, so it misses the team's new role. ``TestBase`` is
        a TransactionTestCase, as ``lagging_replica`` needs."""
        with lagging_replica():
            ManagerRole.add(self.team, self.merged_form)
            self.assertFalse(
                XFormGroupObjectPermission.objects.filter(group=self.team).exists()
            )

            owners = set(team_holding_owners([self.team]))

        self.assertEqual(owners, {self.user.pk, self.org_user.pk})

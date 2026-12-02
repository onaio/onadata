# -*- coding: utf-8 -*-
"""Tests for onadata.libs.stepup.owners."""

from django.db import connection
from django.test.utils import CaptureQueriesContext

from onadata.apps.logger.models import DataView, XForm
from onadata.apps.main.tests.test_base import TestBase
from onadata.libs.permissions import ManagerRole
from onadata.libs.stepup.owners import new_role_owners, private_dataview_owners
from onadata.libs.test_utils.lagging_replica import lagging_replica


class TestOwnersReadThePrimary(TestBase):
    """A replica that lags the primary can miss a row the owners depend on.
    ``TestBase`` is a TransactionTestCase, as ``lagging_replica`` needs."""

    def test_a_dataview_the_replica_does_not_have_yet_counts(self):
        """The dataview's form owner and project owner are found."""
        self._publish_transportation_form()
        project = self.xform.project
        self.assertFalse(self.xform.shared_data)

        with lagging_replica():
            DataView.objects.create(
                name="filtered", xform=self.xform, project=project, columns=["name"]
            )
            self.assertFalse(DataView.objects.filter(project=project).exists())

            owners = set(private_dataview_owners(project))

        self.assertEqual(owners, {self.xform.user_id, project.organization_id})


class TestNewRoleOwners(TestBase):
    """``alice`` and ``carol`` manage ``self.xform`` and its project by a
    direct grant. ``dave`` holds nothing."""

    def setUp(self):
        super().setUp()
        self._publish_transportation_form()
        self.alice = self._create_user("alice", "alice")
        self.carol = self._create_user("carol", "carol")
        self.dave = self._create_user("dave", "dave")
        for user in (self.alice, self.carol):
            for obj in (self.xform.project, self.xform):
                ManagerRole.add(user, obj)

    def _granted(self):
        xform = XForm.objects.select_related("project").get(pk=self.xform.pk)
        return [(xform.project, ManagerRole), (xform, ManagerRole)]

    def test_counts_the_owners_of_a_role_one_user_lacks(self):
        """A role every user holds already hands out nothing."""
        self.assertEqual(
            list(new_role_owners(self._granted(), (self.alice, self.carol))), []
        )

        owners = list(new_role_owners(self._granted(), (self.alice, self.dave)))

        project = self.xform.project
        self.assertEqual(
            owners,
            [project.organization_id, self.xform.user_id, project.organization_id],
        )

    def test_the_queries_do_not_grow_with_the_users(self):
        """The direct grants of every user are read together."""
        with CaptureQueriesContext(connection) as one:
            list(new_role_owners(self._granted(), (self.alice,)))
        with CaptureQueriesContext(connection) as three:
            owners = list(
                new_role_owners(self._granted(), (self.alice, self.carol, self.dave))
            )

        self.assertTrue(owners)
        self.assertEqual(len(three.captured_queries), len(one.captured_queries))

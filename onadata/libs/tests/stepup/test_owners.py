# -*- coding: utf-8 -*-
"""Tests for onadata.libs.stepup.owners."""

from onadata.apps.logger.models import DataView
from onadata.apps.main.tests.test_base import TestBase
from onadata.libs.stepup.owners import private_dataview_owners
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

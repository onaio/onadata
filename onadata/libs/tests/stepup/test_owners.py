# -*- coding: utf-8 -*-
"""Tests for onadata.libs.stepup.owners."""

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from onadata.apps.api.tests.viewsets.test_merged_xform_viewset import MD
from onadata.apps.logger.models import DataView, Instance, Project, XForm
from onadata.apps.main.tests.test_base import TestBase
from onadata.libs.permissions import ManagerRole, OwnerRole
from onadata.libs.stepup.owners import (
    content_owners,
    form_user_ids,
    granted_owners,
    new_role_owners,
    private_dataview_owners,
)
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


class TestContentOwners(TestBase):
    """``self.xform`` belongs to ``self.user`` and sits in a project that
    ``denoinc`` owns."""

    def setUp(self):
        super().setUp()
        self.org_user = self._create_organization("denoinc", "Dennis", self.user).user
        self.project = Project.objects.create(
            name="org project", organization=self.org_user, created_by=self.user
        )
        self._publish_transportation_form()
        XForm.objects.filter(pk=self.xform.pk).update(project=self.project)
        self.xform.refresh_from_db()
        self.assertEqual(self.xform.user, self.user)
        self.form_owners = [self.user.pk, self.org_user.pk]

    def test_a_form_or_submission_counts_the_form_and_its_project(self):
        """Both the form's owner and its project's owner count."""
        self.assertEqual(list(content_owners(self.xform)), self.form_owners)
        self.assertEqual(
            list(content_owners(Instance(xform=self.xform))), self.form_owners
        )

    def test_a_project_counts_its_owner(self):
        """Only the project's account counts."""
        self.assertEqual(list(content_owners(self.project)), [self.org_user.pk])

    def test_anything_else_counts_nobody(self):
        """An account is not content."""
        self.assertEqual(list(content_owners(self.user)), [])

    def test_granted_owners_count_each_object(self):
        """The role does not change who owns the object."""
        granted = [(self.project, ManagerRole), (self.xform, OwnerRole)]

        self.assertEqual(
            list(granted_owners(granted)), [self.org_user.pk, *self.form_owners]
        )

    def test_form_user_ids_lists_each_owner_once(self):
        """Two forms with one owner give one id."""
        self._publish_markdown(MD, self.user, project=self.project, id_string="b")
        forms = XForm.objects.filter(project=self.project)
        self.assertEqual(forms.count(), 2)

        self.assertEqual(list(form_user_ids(forms)), [self.user.pk])


class TestPrivateDataviewOwners(TestBase):
    """A dataview in ``self.project`` reads ``self.xform``, whose data is
    private."""

    def setUp(self):
        super().setUp()
        self._publish_transportation_form()
        self.project = self.xform.project
        self.dataview = DataView.objects.create(
            name="filtered", xform=self.xform, project=self.project, columns=["name"]
        )
        self.assertFalse(self.xform.shared_data)

    def _owners(self):
        return set(private_dataview_owners(self.project))

    def test_counts_the_form_and_project_owners(self):
        """The form's owner and its project's owner count."""
        self.assertEqual(
            self._owners(), {self.xform.user_id, self.project.organization_id}
        )

    def test_a_form_whose_data_is_public_counts_nobody(self):
        """Its rows are public already."""
        XForm.objects.filter(pk=self.xform.pk).update(shared_data=True)

        self.assertEqual(self._owners(), set())

    def test_a_deleted_dataview_or_form_counts_nobody(self):
        """Neither can show rows."""
        self.assertTrue(self._owners())
        for model, obj in ((DataView, self.dataview), (XForm, self.xform)):
            with self.subTest(model=model.__name__):
                model.objects.filter(pk=obj.pk).update(deleted_at=timezone.now())

                self.assertEqual(self._owners(), set())

                model.objects.filter(pk=obj.pk).update(deleted_at=None)

# -*- coding: utf-8 -*-
"""Tests for onadata.libs.stepup.owners."""

from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from onadata.apps.api.models import Team
from onadata.apps.api.tests.viewsets.test_merged_xform_viewset import MD
from onadata.apps.logger.models import (
    DataView,
    EntityList,
    Instance,
    MergedXForm,
    Project,
    XForm,
)
from onadata.apps.logger.models.xform import XFormUserObjectPermission
from onadata.apps.main.tests.test_base import TestBase
from onadata.libs.permissions import EditorRole, ManagerRole, OwnerRole
from onadata.libs.serializers.merged_xform_serializer import MergedXFormSerializer
from onadata.libs.stepup.owners import (
    content_owners,
    form_owners,
    form_user_ids,
    granted_owners,
    linked_dataset_owners,
    new_role_owners,
    private_dataview_owners,
    private_merged_source_owners,
    source_form_owners,
    team_owners,
)
from onadata.libs.test_utils.lagging_replica import lagging_replica
from onadata.libs.utils.user_auth import get_user_default_project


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

    def test_reads_the_grants_from_the_primary(self):
        """``dave`` has just been made a manager, which the replica does not
        see yet. ``TestBase`` is a TransactionTestCase, as ``lagging_replica``
        needs."""
        granted = self._granted()
        self.assertTrue(list(new_role_owners(granted, (self.dave,))))

        with lagging_replica():
            for obj in (self.xform.project, self.xform):
                ManagerRole.add(self.dave, obj)
            self.assertFalse(
                XFormUserObjectPermission.objects.filter(user=self.dave).exists()
            )

            owners = list(new_role_owners(granted, (self.alice, self.dave)))

        self.assertEqual(owners, [])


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


class TestLinkedDatasetOwners(TestBase):
    """``self.xform`` is linked by primary key, directly or through a data
    view in ``self.project``."""

    def setUp(self):
        super().setUp()
        self._publish_transportation_form()
        self.project = self.xform.project
        self.dataview = DataView.objects.create(
            name="linked", xform=self.xform, project=self.project, columns=["name"]
        )
        self.owners = {self.xform.user_id, self.project.organization_id}

    def test_a_linked_form_counts_its_owners(self):
        """The form's owner and its project's owner count."""
        self.assertEqual(
            set(linked_dataset_owners("xform", str(self.xform.pk))), self.owners
        )

    def test_a_linked_data_view_counts_its_form_and_project(self):
        """A data view counts its project's owner and its form's owners."""
        self.assertEqual(
            set(linked_dataset_owners("dataview", str(self.dataview.pk))),
            self.owners,
        )

    def test_a_linked_entity_list_counts_its_project(self):
        """An entity list counts its project's owner, not a form that shares
        its primary key."""
        entity_list = EntityList.objects.create(name="trees", project=self.project)
        self.assertEqual(
            set(linked_dataset_owners("entity_list", str(entity_list.pk))),
            {self.project.organization_id},
        )

    def test_a_key_with_a_sign_counts_its_owners(self):
        """The media download reads the key with ``int()``, which takes a
        sign."""
        for tag, pk in (("xform", self.xform.pk), ("dataview", self.dataview.pk)):
            with self.subTest(tag=tag):
                self.assertEqual(
                    set(linked_dataset_owners(tag, f"+{pk}")),
                    self.owners,
                )

    def test_a_link_to_nothing_counts_nobody(self):
        """A key that is not a number, or names no row, counts nobody."""
        missing = max(self.xform.pk, self.dataview.pk) + 1
        self.assertFalse(XForm.objects.filter(pk=missing).exists())
        self.assertFalse(DataView.objects.filter(pk=missing).exists())
        for pk in ("abc", "", str(missing)):
            with self.subTest(pk=pk):
                for tag in ("xform", "dataview", "entity_list"):
                    self.assertEqual(list(linked_dataset_owners(tag, pk)), [])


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


class MergedDatasetTestCase(TestBase):
    """A private merged dataset in ``self.project`` reads two private forms
    of ``self.user``, one of them in a project that ``denoinc`` owns."""

    def setUp(self):
        super().setUp()
        self.org_user = self._create_organization("denoinc", "Dennis", self.user).user
        org_project = Project.objects.create(
            name="org project", organization=self.org_user, created_by=self.user
        )
        self.project = get_user_default_project(self.user)
        self.sources = [
            self._publish_markdown(MD, self.user, project=self.project, id_string=name)
            for name in "ab"
        ]
        XForm.objects.filter(pk=self.sources[1].pk).update(project=org_project)
        self.merged = self._merge()
        self.assertFalse(self.merged.shared)
        for xform in self.sources:
            xform.refresh_from_db()
            self.assertFalse(xform.shared_data)

    def _merge(self):
        request = self.factory.post("/")
        request.user = self.user
        data = {
            "xforms": [
                f"http://testserver/api/v1/forms/{xform.pk}" for xform in self.sources
            ],
            "name": "Merged Dataset",
            "project": f"http://testserver/api/v1/projects/{self.project.pk}",
        }
        serializer = MergedXFormSerializer(data=data, context={"request": request})
        self.assertTrue(serializer.is_valid(), serializer.errors)
        return MergedXForm.objects.get(pk=serializer.save().pk)


class TestFormOwnersOfAMergedDataset(MergedDatasetTestCase):
    """A merged dataset serves its source forms' submissions."""

    def test_counts_each_source_form_and_its_project(self):
        """``denoinc`` owns only the project of a source form."""
        self.assertEqual(self.project.organization, self.user)
        self.assertEqual(self.merged.user, self.user)

        owners = set(form_owners(self.merged))

        self.assertEqual(owners, {self.user.pk, self.org_user.pk})

    def test_counts_the_sources_of_a_merged_dataset_read_as_a_form(self):
        """Gates read a merged dataset through the form queryset."""
        xform = XForm.objects.get(pk=self.merged.pk)
        self.assertNotIsInstance(xform, MergedXForm)

        self.assertIn(self.org_user.pk, set(form_owners(xform)))

    def test_a_deleted_source_still_counts(self):
        """A webhook on the merged dataset is copied to every source form."""
        XForm.objects.filter(pk=self.sources[1].pk).update(deleted_at=timezone.now())

        self.assertIn(self.org_user.pk, set(form_owners(self.merged)))

    def test_a_form_that_is_not_merged_reads_no_sources(self):
        """Only its own owner and its project's count, with no query."""
        xform = XForm.objects.select_related("project").get(pk=self.sources[1].pk)

        with self.assertNumQueries(0):
            owners = list(form_owners(xform))

        self.assertEqual(owners, [self.user.pk, self.org_user.pk])


class TestPrivateMergedSourceOwners(MergedDatasetTestCase):
    """The private sources of a private merged dataset in ``self.project``
    count."""

    def _owners(self):
        return set(private_merged_source_owners(self.project))

    def test_counts_each_source_form_and_project_owner(self):
        """Both sources' owners and their projects' owners count."""
        self.assertEqual(
            self._owners(),
            {self.user.pk, self.project.organization_id, self.org_user.pk},
        )

    def test_a_source_whose_data_is_public_counts_nobody(self):
        """Its submissions are public already."""
        XForm.objects.filter(pk=self.sources[1].pk).update(shared_data=True)

        self.assertEqual(self._owners(), {self.user.pk})

    def test_a_public_merged_dataset_counts_nobody(self):
        """Saving the project public changes nothing for it."""
        MergedXForm.objects.filter(pk=self.merged.pk).update(shared=True)

        self.assertEqual(self._owners(), set())

    def test_a_deleted_merged_dataset_or_source_counts_nobody(self):
        """Neither serves submissions."""
        self.assertTrue(self._owners())
        for model, obj in ((MergedXForm, self.merged), (XForm, self.sources[1])):
            with self.subTest(model=model.__name__):
                model.objects.filter(pk=obj.pk).update(deleted_at=timezone.now())

                self.assertNotIn(self.org_user.pk, self._owners())

                model.objects.filter(pk=obj.pk).update(deleted_at=None)

    def test_reads_the_primary(self):
        """A replica that still sees the merged dataset as public would
        miss its sources. ``TestBase`` is a TransactionTestCase, as
        ``lagging_replica`` needs."""
        MergedXForm.objects.filter(pk=self.merged.pk).update(shared=True)

        with lagging_replica():
            MergedXForm.objects.filter(pk=self.merged.pk).update(shared=False)
            self.assertTrue(MergedXForm.objects.get(pk=self.merged.pk).shared)

            owners = self._owners()

        self.assertIn(self.org_user.pk, owners)


class TestDataviewOverAMergedDataset(MergedDatasetTestCase):
    """A dataview in ``self.view_project`` reads ``self.merged``, which is in
    another project. The dataview reads the rows of the active source forms."""

    def setUp(self):
        super().setUp()
        self.view_project = Project.objects.create(
            name="view project", organization=self.user, created_by=self.user
        )
        self.assertNotEqual(self.view_project, self.merged.project)
        self.dataview = DataView.objects.create(
            name="filtered",
            xform=self.merged,
            project=self.view_project,
            columns=["fruit"],
        )

    def test_publishing_counts_the_project_owner_of_a_private_source(self):
        """``denoinc`` owns only the project of a source form."""
        owners = set(private_dataview_owners(self.view_project))

        self.assertIn(self.org_user.pk, owners)

    def test_publishing_skips_a_public_or_deleted_source(self):
        """Its rows are public already, or no dataview reads them."""
        self.assertIn(self.org_user.pk, set(private_dataview_owners(self.view_project)))
        for field, value in (("shared_data", True), ("deleted_at", timezone.now())):
            with self.subTest(field=field):
                source = XForm.objects.filter(pk=self.sources[1].pk)
                source.update(**{field: value})

                owners = set(private_dataview_owners(self.view_project))

                self.assertNotIn(self.org_user.pk, owners)
                source.update(shared_data=False, deleted_at=None)


class TestSourceFormOwners(MergedDatasetTestCase):
    """The forms that a dataview or merged dataset in a project reads go with
    it on a transfer."""

    def test_counts_the_sources_of_a_merged_dataset_in_the_project(self):
        """A public source counts too: the transfer does not publish it."""
        XForm.objects.filter(pk=self.sources[1].pk).update(shared_data=True)

        self.assertIn(self.org_user.pk, set(source_form_owners(self.project)))

    def test_counts_the_form_a_dataview_reads(self):
        """The form of a dataview can be in another project."""
        view_project = Project.objects.create(
            name="view project", organization=self.user, created_by=self.user
        )
        self.assertEqual(set(source_form_owners(view_project)), set())
        DataView.objects.create(
            name="filtered",
            xform=self.sources[1],
            project=view_project,
            columns=["fruit"],
        )

        self.assertEqual(
            set(source_form_owners(view_project)), {self.user.pk, self.org_user.pk}
        )

    def test_a_deleted_merged_dataset_or_source_counts_nobody(self):
        """Neither serves submissions."""
        self.assertIn(self.org_user.pk, set(source_form_owners(self.project)))
        for model, obj in ((MergedXForm, self.merged), (XForm, self.sources[1])):
            with self.subTest(model=model.__name__):
                model.objects.filter(pk=obj.pk).update(deleted_at=timezone.now())

                self.assertNotIn(
                    self.org_user.pk, set(source_form_owners(self.project))
                )

                model.objects.filter(pk=obj.pk).update(deleted_at=None)

    def test_reads_the_primary(self):
        """A replica that lags misses a dataview that already exists.
        ``TestBase`` is a TransactionTestCase, as ``lagging_replica`` needs."""
        view_project = Project.objects.create(
            name="view project", organization=self.user, created_by=self.user
        )

        with lagging_replica():
            DataView.objects.create(
                name="filtered",
                xform=self.sources[1],
                project=view_project,
                columns=["fruit"],
            )
            self.assertFalse(DataView.objects.filter(project=view_project).exists())

            owners = set(source_form_owners(view_project))

        self.assertIn(self.org_user.pk, owners)


class TestTeamOwners(TestBase):
    """``dreamteam`` belongs to ``denoinc``. ``otherinc`` owns
    ``self.project``, on which the team starts with no role."""

    def setUp(self):
        super().setUp()
        organization = self._create_organization("denoinc", "Dennis", self.user)
        # Creating a team grants its organisation's created_by permissions on it.
        organization.created_by = self.user
        organization.save(update_fields=["created_by"])
        self.org_user = organization.user
        self.other_user = self._create_organization("otherinc", "Other", self.user).user
        self.team = Team.objects.create(
            name="dreamteam", organization=self.org_user, created_by=self.user
        )
        self.project = Project.objects.create(
            name="other project", organization=self.other_user, created_by=self.user
        )

    def test_counts_the_team_org_and_the_owner_of_what_it_manages(self):
        """A team that manages a project hands that role on."""
        self.assertEqual(list(team_owners(self.team)), [self.org_user.pk])
        ManagerRole.add(self.team, self.project)

        self.assertEqual(
            list(team_owners(self.team)), [self.org_user.pk, self.other_user.pk]
        )

    def test_a_lesser_role_counts_only_the_team_org(self):
        """An editor role hands on nothing the gates protect."""
        EditorRole.add(self.team, self.project)

        self.assertEqual(list(team_owners(self.team)), [self.org_user.pk])

"""Tests for the soft delete managers"""

from django.utils import timezone

from onadata.apps.logger.models import Project, XForm
from onadata.apps.main.tests.test_base import TestBase


class SoftDeleteManagerTestCase(TestBase):
    """Tests for the soft delete managers"""

    def setUp(self):
        super().setUp()
        self._create_user_and_login()
        self.md = """
        | survey |
        |        | type | name | label |
        |        | text | name | Name  |
        """

    def _publish_deleted_form(self, project_name):
        project = Project.objects.create(
            name=project_name, organization=self.user, created_by=self.user
        )
        xform = self._publish_markdown(
            self.md, self.user, project=project, id_string=project_name
        )
        XForm.objects.filter(pk=xform.pk).update(deleted_at=timezone.now())

        return project, xform

    def test_objects_leave_out_deleted(self):
        """The default manager leaves out soft deleted rows"""
        project, xform = self._publish_deleted_form("first")

        self.assertFalse(XForm.objects.filter(pk=xform.pk).exists())
        self.assertFalse(project.xform_set.exists())

    def test_all_objects_through_relation_keeps_relation_filter(self):
        """The unfiltered manager returns deleted rows of the relation only"""
        project, xform = self._publish_deleted_form("first")
        self._publish_deleted_form("second")

        self.assertEqual(list(project.xform_set(manager="all_objects").all()), [xform])
        self.assertEqual(XForm.all_objects.filter(deleted_at__isnull=False).count(), 2)

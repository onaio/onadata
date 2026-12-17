"""Tests for restore_form management command"""

from io import StringIO

from django.core.management import call_command

from onadata.apps.logger.models import XForm
from onadata.apps.main.tests.test_base import TestBase


class RestoreFormTestCase(TestBase):
    """Tests for restore_form management command"""

    def test_restore(self):
        """A soft deleted form is restored"""
        self._publish_transportation_form()
        self.xform.soft_delete(self.user)

        call_command("restore_form", self.xform.pk, stdout=StringIO())

        self.assertTrue(XForm.objects.filter(pk=self.xform.pk).exists())

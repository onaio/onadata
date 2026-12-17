"""Tests for the logger admin"""

import importlib

from django.contrib.admin.sites import AdminSite
from django.test import RequestFactory, modify_settings

from onadata.apps.logger.models import XForm
from onadata.apps.main.tests.test_base import TestBase


@modify_settings(INSTALLED_APPS={"append": "django.contrib.admin"})
class XFormAdminTestCase(TestBase):
    """Tests for XFormAdmin"""

    def test_changelist_includes_deleted_forms(self):
        """Deleted forms are listed so they can be restored"""
        logger_admin = importlib.import_module("onadata.apps.logger.admin")
        self._publish_transportation_form()
        self.xform.soft_delete(self.user)
        other_user = self._create_user("alice", "alice")
        request = RequestFactory().get("/")
        request.user = self.user
        xform_admin = logger_admin.XFormAdmin(XForm, AdminSite())

        self.assertEqual(list(xform_admin.get_queryset(request)), [self.xform])

        request.user = other_user
        self.assertEqual(list(xform_admin.get_queryset(request)), [])

"""Tests for refresh_entity_list_exports management command"""

import re
from io import StringIO

from django.core.management import call_command
from django.db import connection
from django.test.utils import CaptureQueriesContext

from onadata.apps.logger.models import Entity, EntityList
from onadata.apps.main.models import MetaData
from onadata.apps.main.tests.test_base import TestBase
from onadata.apps.viewer.models import GenericExport
from onadata.libs.serializers.xform_serializer import XFormManifestSerializer
from onadata.libs.utils.export_tools import generate_entity_list_export


class RefreshEntityListExportsTestCase(TestBase):
    """Tests for refresh_entity_list_exports management command"""

    def setUp(self):
        super().setUp()

        self._publish_registration_form(self.user)
        self.follow_up_form = self._publish_follow_up_form(self.user)
        self.entity_list = EntityList.objects.get(name="trees")
        Entity.objects.create(
            entity_list=self.entity_list,
            json={"species": "purpleheart", "label": "300cm purpleheart"},
        )
        self.entity_list.refresh_from_db()

    def test_exports_outdated(self):
        """Stored exports of every EntityList become outdated"""
        other_list = EntityList.objects.create(name="huts", project=self.project)
        Entity.objects.create(entity_list=other_list, json={"label": "Hut"})
        other_list.refresh_from_db()
        entity_lists = [self.entity_list, other_list]

        for entity_list in entity_lists:
            generate_entity_list_export(entity_list)
            self.assertFalse(GenericExport.exports_outdated(entity_list, "csv"))

        out = StringIO()
        call_command("refresh_entity_list_exports", stdout=out)

        for entity_list in entity_lists:
            entity_list.refresh_from_db()
            self.assertTrue(GenericExport.exports_outdated(entity_list, "csv"))

        self.assertIn("Marked 2 entity lists as updated", out.getvalue())

    def test_manifest_hash_changes(self):
        """The hash of an EntityList in a form manifest changes"""
        metadata = MetaData.objects.get(
            object_id=self.follow_up_form.pk,
            data_type="media",
            data_value__startswith="entity_list",
        )
        old_hash = XFormManifestSerializer().get_hash(metadata)

        call_command("refresh_entity_list_exports", stdout=StringIO())

        self.assertNotEqual(XFormManifestSerializer().get_hash(metadata), old_hash)

    def test_soft_deleted_included(self):
        """Stored exports of a soft-deleted EntityList become outdated"""
        self.entity_list.soft_delete(self.user)
        generate_entity_list_export(self.entity_list)
        self.assertFalse(GenericExport.exports_outdated(self.entity_list, "csv"))

        call_command("refresh_entity_list_exports", stdout=StringIO())

        self.entity_list.refresh_from_db()
        self.assertTrue(GenericExport.exports_outdated(self.entity_list, "csv"))

    def test_updates_in_pk_order(self):
        """EntityLists are updated one at a time in the order submissions use"""
        other_list = EntityList.objects.create(name="huts", project=self.project)
        # Move the first list's row to the end of the table
        EntityList.objects.filter(pk=self.entity_list.pk).update(num_entities=5)

        with CaptureQueriesContext(connection) as queries:
            call_command("refresh_entity_list_exports", stdout=StringIO())

        updated_pks = [
            [int(pk) for pk in re.findall(r'"id" = (\d+)', query["sql"])]
            for query in queries
            if query["sql"].startswith("UPDATE")
        ]
        self.assertEqual(updated_pks, [[self.entity_list.pk], [other_list.pk]])

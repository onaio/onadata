"""Tests for module onadata.libs.utils.entity_utils"""

import threading
import time
import uuid
from datetime import datetime, timedelta
from datetime import timezone as dtz
from io import StringIO
from types import SimpleNamespace
from unittest.mock import call, patch

from django.core.cache import cache
from django.db import connection, transaction
from django.db.models.signals import post_save
from django.test import override_settings
from django.test.utils import CaptureQueriesContext
from django.utils import timezone

from multidb.pinning import this_thread_is_pinned, unpin_this_thread, use_master
from rest_framework.exceptions import ValidationError

from onadata.apps.logger.models import (
    Entity,
    EntityHistory,
    EntityList,
    Instance,
    Project,
    RegistrationForm,
)
from onadata.apps.logger.models.instance import create_or_update_entity
from onadata.apps.logger.xform_instance_parser import InstanceFormatError
from onadata.apps.main.tests.test_base import TestBase
from onadata.libs.exceptions import CSVImportError, EntityVersionConflictError
from onadata.libs.serializers.entity_serializer import EntitySerializer
from onadata.libs.test_utils.lagging_replica import lagging_replica
from onadata.libs.utils.entities_utils import (
    MAX_ENTITY_LOCKS,
    _advisory_lock_key,
    adjust_elist_num_entities,
    commit_cached_elist_num_entities,
    create_or_update_entity_from_instance,
    import_entities_from_csv,
    lock_entity_ids,
)


class CreateUpdateEntityTestCase(TestBase):
    """Tests for create_or_update_entity_from_instance"""

    @classmethod
    def setUpClass(cls):
        # Disable signals
        post_save.disconnect(sender=Instance, dispatch_uid="create_or_update_entity")

    @classmethod
    def tearDownClass(cls):
        # Re-enable signals
        post_save.connect(
            sender=Instance,
            dispatch_uid="create_or_update_entity",
            receiver=create_or_update_entity,
        )

    def setUp(self):
        super().setUp()

        self.project = Project.objects.create(
            name="Entities", created_by=self.user, organization=self.user
        )
        self.xform = self._publish_registration_form(self.user)
        self.xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_registration" version="2022110901">'
            "<formhub><uuid>d156a2dce4c34751af57f21ef5c4e6cc</uuid></formhub>"
            "<location>-1.286905 36.772845 0 0</location>"
            "<species>purpleheart</species>"
            "<circumference>300</circumference>"
            "<intake_notes />"
            "<meta>"
            "<instanceID>uuid:9d3f042e-cfec-4d2a-8b5b-212e3b04802b</instanceID>"
            "<instanceName>300cm purpleheart</instanceName>"
            '<entity create="1" dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48">'
            "<label>300cm purpleheart</label>"
            "</entity>"
            "</meta>"
            "</data>"
        )
        self.instance = Instance.objects.create(
            xml=self.xml, user=self.user, xform=self.xform
        )

    def test_single_submission_uses_shared_lock(self):
        """An ordinary submission takes a shared list lock, then a UUID lock."""
        with CaptureQueriesContext(connection) as queries:
            create_or_update_entity_from_instance(self.instance)
        locks = [q["sql"] for q in queries if "pg_advisory_xact_lock" in q["sql"]]
        self.assertEqual(len(locks), 2)
        self.assertIn("pg_advisory_xact_lock_shared(", locks[0])
        self.assertIn("pg_advisory_xact_lock(", locks[1])

    def test_disabled_create_skips_invalid_id(self):
        """A disabled create on an ordinary submission needs no list lock."""
        xml = self.xml.replace('create="1"', 'create="false"').replace(
            'id="dbee4c32-a922-451c-9df7-42f40bf78f48"', 'id="N/A"'
        )
        Instance.objects.filter(pk=self.instance.pk).update(xml=xml)
        with CaptureQueriesContext(connection) as queries:
            create_or_update_entity_from_instance(self.instance)
        self.assertFalse(any("pg_advisory_xact_lock" in q["sql"] for q in queries))
        self.assertFalse(Entity.objects.exists())

    def test_entity_created(self):
        """Entity is created from a Instance"""
        self.assertEqual(Entity.objects.count(), 0)

        create_or_update_entity_from_instance(self.instance)

        self.assertEqual(Entity.objects.count(), 1)

        entity = Entity.objects.first()
        entity_list = EntityList.objects.get(name="trees", project=self.project)

        self.assertEqual(entity.entity_list, entity_list)

        expected_json = {
            "species": "purpleheart",
            "geometry": "-1.286905 36.772845 0 0",
            "circumference_cm": 300,
            "label": "300cm purpleheart",
        }

        self.assertDictEqual(entity.json, expected_json)
        self.assertEqual(str(entity.uuid), "dbee4c32-a922-451c-9df7-42f40bf78f48")
        self.assertEqual(entity.version, 1)
        self.assertEqual(entity.history.count(), 1)

        entity_history = entity.history.first()
        registration_form = RegistrationForm.objects.get(xform=self.xform)

        self.assertEqual(entity_history.version, 1)

        self.assertEqual(entity_history.registration_form, registration_form)
        self.assertEqual(entity_history.instance, self.instance)
        self.assertEqual(entity_history.xml, self.instance.xml)
        self.assertDictEqual(entity_history.json, expected_json)
        self.assertEqual(entity_history.form_version, self.xform.version)
        self.assertEqual(entity_history.created_by, self.instance.user)
        self.assertEqual(
            entity_history.mutation_type, EntityHistory.MutationType.CREATE
        )

    def test_entity_created_with_cdata_property(self):
        """Entity property stored as CDATA is created"""
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_registration" version="2022110901">'
            "<formhub><uuid>d156a2dce4c34751af57f21ef5c4e6cc</uuid></formhub>"
            "<location>-1.286905 36.772845 0 0</location>"
            "<species><![CDATA[purpleheart]]></species>"
            "<circumference>300</circumference>"
            "<intake_notes />"
            "<meta>"
            "<instanceID>uuid:aa3f042e-cfec-4d2a-8b5b-212e3b04802b</instanceID>"
            "<instanceName>300cm purpleheart</instanceName>"
            '<entity create="1" dataset="trees" id="cc3e4c32-a922-451c-9df7-42f40bf78f48">'
            "<label>300cm purpleheart</label>"
            "</entity>"
            "</meta>"
            "</data>"
        )
        instance = Instance.objects.create(xml=xml, user=self.user, xform=self.xform)

        create_or_update_entity_from_instance(instance)

        entity = Entity.objects.get(uuid="cc3e4c32-a922-451c-9df7-42f40bf78f48")
        self.assertEqual(entity.json["species"], "purpleheart")

    def test_entity_updated(self):
        """Entity is updated from a Instance"""
        # Create existing entity
        entity_list = EntityList.objects.get(name="trees", project=self.project)
        entity = Entity.objects.create(
            entity_list=entity_list,
            json={
                "species": "purpleheart",
                "geometry": "-1.286905 36.772845 0 0",
                "circumference_cm": 300,
                "label": "300cm purpleheart",
            },
            uuid="dbee4c32-a922-451c-9df7-42f40bf78f48",
        )

        # Publish update form and submit update
        update_xform = self._publish_entity_update_form(self.user)
        update_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_update" version="2024050801">'
            "<formhub><uuid>a9caf13e366b44a68f173bbb6746e3d4</uuid></formhub>"
            "<tree>dbee4c32-a922-451c-9df7-42f40bf78f48</tree>"
            "<circumference>30</circumference>"
            "<today>2024-05-28</today>"
            "<meta>"
            "<instanceID>uuid:45d27780-48fd-4035-8655-9332649385bd</instanceID>"
            "<instanceName>30cm dbee4c32-a922-451c-9df7-42f40bf78f48</instanceName>"
            '<entity dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48"'
            ' update="1" baseVersion=""/>'
            "</meta>"
            "</data>"
        )
        update_instance = Instance.objects.create(
            xml=update_xml, user=self.user, xform=update_xform
        )

        create_or_update_entity_from_instance(update_instance)

        # No new Entity created
        self.assertEqual(Entity.objects.count(), 1)

        entity.refresh_from_db()
        expected_json = {
            "species": "purpleheart",
            "geometry": "-1.286905 36.772845 0 0",
            "circumference_cm": 30,
            "latest_visit": "2024-05-28",
            "label": "300cm purpleheart",
        }

        self.assertDictEqual(entity.json, expected_json)
        self.assertEqual(entity.version, 2)

        entity_history = entity.history.first()
        registration_form = RegistrationForm.objects.get(xform=update_xform)

        self.assertEqual(entity_history.version, 2)
        self.assertEqual(entity_history.registration_form, registration_form)
        self.assertEqual(entity_history.instance, update_instance)
        self.assertEqual(entity_history.xml, update_xml)
        self.assertDictEqual(entity_history.json, expected_json)
        self.assertEqual(entity_history.form_version, update_xform.version)
        self.assertEqual(entity_history.created_by, update_instance.user)
        self.assertEqual(
            entity_history.mutation_type, EntityHistory.MutationType.UPDATE
        )

    def test_soft_deleted_entity_not_updated(self):
        """An update submission does not change a soft-deleted Entity"""
        entity_list = EntityList.objects.get(name="trees", project=self.project)
        entity_json = {
            "species": "purpleheart",
            "circumference_cm": 300,
            "label": "300cm purpleheart",
        }
        entity = Entity.objects.create(
            entity_list=entity_list,
            json=entity_json,
            uuid="dbee4c32-a922-451c-9df7-42f40bf78f48",
        )
        entity.soft_delete(self.user)
        update_xform = self._publish_entity_update_form(self.user)
        update_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_update" version="2024050801">'
            "<formhub><uuid>a9caf13e366b44a68f173bbb6746e3d4</uuid></formhub>"
            "<tree>dbee4c32-a922-451c-9df7-42f40bf78f48</tree>"
            "<circumference>30</circumference>"
            "<today>2024-05-28</today>"
            "<meta>"
            "<instanceID>uuid:45d27780-48fd-4035-8655-9332649385bd</instanceID>"
            '<entity dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48"'
            ' update="1" baseVersion=""/>'
            "</meta>"
            "</data>"
        )
        update_instance = Instance.objects.create(
            xml=update_xml, user=self.user, xform=update_xform
        )

        create_or_update_entity_from_instance(update_instance)

        entity.refresh_from_db()
        self.assertIsNotNone(entity.deleted_at)
        self.assertDictEqual(entity.json, entity_json)
        self.assertEqual(entity.version, 1)
        self.assertEqual(entity.history.count(), 0)

    def _submit_entity_update(self, fields_xml, entity_xml=None):
        """Submit an update to the existing tree Entity and apply it"""
        update_xform = self._publish_entity_update_form(self.user)
        entity_xml = entity_xml or (
            '<entity dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48"'
            ' update="1" baseVersion=""/>'
        )
        update_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_update" version="2024050801">'
            "<formhub><uuid>a9caf13e366b44a68f173bbb6746e3d4</uuid></formhub>"
            "<tree>dbee4c32-a922-451c-9df7-42f40bf78f48</tree>"
            f"{fields_xml}"
            "<meta>"
            "<instanceID>uuid:45d27780-48fd-4035-8655-9332649385bd</instanceID>"
            f"{entity_xml}"
            "</meta>"
            "</data>"
        )
        update_instance = Instance.objects.create(
            xml=update_xml, user=self.user, xform=update_xform
        )
        create_or_update_entity_from_instance(update_instance)

    def _create_tree_entity(self):
        entity_list = EntityList.objects.get(name="trees", project=self.project)

        return Entity.objects.create(
            entity_list=entity_list,
            json={
                "species": "purpleheart",
                "circumference_cm": 300,
                "latest_visit": "2024-05-01",
                "label": "300cm purpleheart",
            },
            uuid="dbee4c32-a922-451c-9df7-42f40bf78f48",
        )

    def test_entity_property_cleared_by_blank_field(self):
        """A blank field in an update submission clears its property"""
        entity = self._create_tree_entity()

        self._submit_entity_update("<circumference /><today>2024-05-28</today>")

        entity.refresh_from_db()
        expected_json = {
            "species": "purpleheart",
            "latest_visit": "2024-05-28",
            "label": "300cm purpleheart",
        }
        self.assertDictEqual(entity.json, expected_json)
        self.assertDictEqual(entity.history.first().json, expected_json)

    def test_entity_property_unchanged_if_field_absent(self):
        """A field absent from an update submission leaves its property unchanged"""
        entity = self._create_tree_entity()

        self._submit_entity_update("<today>2024-05-28</today>")

        entity.refresh_from_db()
        self.assertEqual(entity.json["circumference_cm"], 300)
        self.assertEqual(entity.json["latest_visit"], "2024-05-28")

    def test_entity_label_unchanged_if_blank(self):
        """A blank label in an update submission leaves the label unchanged"""
        entity = self._create_tree_entity()

        self._submit_entity_update(
            "<circumference>30</circumference><today>2024-05-28</today>",
            entity_xml=(
                '<entity dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48"'
                ' update="1" baseVersion=""><label /></entity>'
            ),
        )

        entity.refresh_from_db()
        self.assertEqual(entity.json["label"], "300cm purpleheart")
        self.assertEqual(entity.json["circumference_cm"], 30)

    def test_entity_label_unchanged_if_only_comment(self):
        """A label holding only a comment leaves the label unchanged"""
        entity = self._create_tree_entity()

        self._submit_entity_update(
            "<circumference>30</circumference><today>2024-05-28</today>",
            entity_xml=(
                '<entity dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48"'
                ' update="1" baseVersion=""><label><!----></label></entity>'
            ),
        )

        entity.refresh_from_db()
        self.assertEqual(entity.json["label"], "300cm purpleheart")
        self.assertEqual(entity.history.first().json["label"], "300cm purpleheart")

    def test_entity_updated_with_value_split_by_comment(self):
        """A field value split by a comment updates its property"""
        entity = self._create_tree_entity()

        self._submit_entity_update(
            "<circumference>4<!-- note -->2</circumference><today>2024-05-28</today>"
        )

        entity.refresh_from_db()
        self.assertEqual(entity.json["circumference_cm"], 42)
        self.assertEqual(entity.history.first().json["circumference_cm"], 42)

    def test_entity_updated_with_space_between_cdata_sections(self):
        """A space separating CDATA sections is saved in the property and label"""
        entity = self._create_tree_entity()
        value = "<![CDATA[red]]> <![CDATA[oak]]>"

        self._submit_entity_update(
            f"<today>{value}</today>",
            entity_xml=(
                '<entity dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48"'
                f' update="1" baseVersion=""><label>{value}</label></entity>'
            ),
        )

        entity.refresh_from_db()
        history_json = entity.history.first().json
        self.assertEqual(entity.json["latest_visit"], "red oak")
        self.assertEqual(entity.json["label"], "red oak")
        self.assertEqual(history_json["latest_visit"], "red oak")
        self.assertEqual(history_json["label"], "red oak")

    def _assert_whitespace_blank(self, value):
        entity = self._create_tree_entity()

        self._submit_entity_update(
            f"<circumference>30</circumference><today>{value}</today>",
            entity_xml=(
                '<entity dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48"'
                f' update="1" baseVersion=""><label>{value}</label></entity>'
            ),
        )

        entity.refresh_from_db()
        expected_json = {
            "species": "purpleheart",
            "circumference_cm": 30,
            "label": "300cm purpleheart",
        }
        self.assertDictEqual(entity.json, expected_json)
        self.assertDictEqual(entity.history.first().json, expected_json)

    def test_encoded_space_blank(self):
        """An encoded space clears a property and leaves the label unchanged"""
        self._assert_whitespace_blank("&#32;")

    def test_cdata_space_blank(self):
        """A CDATA space clears a property and leaves the label unchanged"""
        self._assert_whitespace_blank("<![CDATA[ ]]>")

    def test_entity_created_without_blank_properties(self):
        """A blank field in a create submission sets no property"""
        xml = self.xml.replace("<species>purpleheart</species>", "<species />")
        self.instance.xml = xml
        self.instance.save()

        create_or_update_entity_from_instance(self.instance)

        entity = Entity.objects.get(uuid="dbee4c32-a922-451c-9df7-42f40bf78f48")
        self.assertNotIn("species", entity.json)

    def test_entity_updated_with_cdata_property(self):
        """Entity property stored as CDATA is updated"""
        entity_list = EntityList.objects.get(name="trees", project=self.project)
        entity = Entity.objects.create(
            entity_list=entity_list,
            json={
                "species": "purpleheart",
                "geometry": "-1.286905 36.772845 0 0",
                "circumference_cm": 300,
                "label": "300cm purpleheart",
            },
            uuid="dbee4c32-a922-451c-9df7-42f40bf78f48",
        )
        update_xform = self._publish_entity_update_form(self.user)
        update_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_update" version="2024050801">'
            "<formhub><uuid>a9caf13e366b44a68f173bbb6746e3d4</uuid></formhub>"
            "<tree>dbee4c32-a922-451c-9df7-42f40bf78f48</tree>"
            "<circumference><![CDATA[30]]></circumference>"
            "<today>2024-05-28</today>"
            "<meta>"
            "<instanceID>uuid:45d27780-48fd-4035-8655-9332649385bd</instanceID>"
            "<instanceName>30cm dbee4c32-a922-451c-9df7-42f40bf78f48</instanceName>"
            '<entity dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48"'
            ' update="1" baseVersion=""/>'
            "</meta>"
            "</data>"
        )
        update_instance = Instance.objects.create(
            xml=update_xml, user=self.user, xform=update_xform
        )

        create_or_update_entity_from_instance(update_instance)

        entity.refresh_from_db()
        self.assertEqual(entity.json["circumference_cm"], 30)

    def test_entity_created_if_create_attribute_is_true(self):
        """Entity is created if create attribute value is 'true'"""
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_registration" version="2022110901">'
            "<formhub><uuid>d156a2dce4c34751af57f21ef5c4e6cc</uuid></formhub>"
            "<location>-1.286905 36.772845 0 0</location>"
            "<species>purpleheart</species>"
            "<circumference>300</circumference>"
            "<intake_notes />"
            "<meta>"
            "<instanceID>uuid:aa3f042e-cfec-4d2a-8b5b-212e3b04802b</instanceID>"
            "<instanceName>300cm purpleheart</instanceName>"
            '<entity create="true" dataset="trees" id="cc3e4c32-a922-451c-9df7-42f40bf78f48">'
            "<label>300cm purpleheart</label>"
            "</entity>"
            "</meta>"
            "</data>"
        )
        instance = Instance.objects.create(xml=xml, user=self.user, xform=self.xform)

        self.assertEqual(Entity.objects.count(), 0)

        create_or_update_entity_from_instance(instance)

        self.assertEqual(Entity.objects.count(), 1)

    def test_entity_updated_if_update_attribute_is_true(self):
        """Entity is updated if update attribute value is 'true'"""
        entity_list = EntityList.objects.get(name="trees", project=self.project)
        entity = Entity.objects.create(
            entity_list=entity_list,
            json={
                "species": "purpleheart",
                "geometry": "-1.286905 36.772845 0 0",
                "circumference_cm": 300,
                "label": "300cm purpleheart",
            },
            uuid="dbee4c32-a922-451c-9df7-42f40bf78f48",
        )
        update_xform = self._publish_entity_update_form(self.user)
        update_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_update" version="2024050801">'
            "<formhub><uuid>a9caf13e366b44a68f173bbb6746e3d4</uuid></formhub>"
            "<tree>dbee4c32-a922-451c-9df7-42f40bf78f48</tree>"
            "<circumference>30</circumference>"
            "<today>2024-05-28</today>"
            "<meta>"
            "<instanceID>uuid:45d27780-48fd-4035-8655-9332649385bd</instanceID>"
            "<instanceName>30cm dbee4c32-a922-451c-9df7-42f40bf78f48</instanceName>"
            '<entity dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48"'
            ' update="true" baseVersion=""/>'
            "</meta>"
            "</data>"
        )
        update_instance = Instance.objects.create(
            xml=update_xml, user=self.user, xform=update_xform
        )

        create_or_update_entity_from_instance(update_instance)

        entity.refresh_from_db()
        self.assertEqual(entity.json["circumference_cm"], 30)
        self.assertEqual(entity.json["latest_visit"], "2024-05-28")
        self.assertEqual(entity.json["species"], "purpleheart")

    def test_entity_not_created_if_id_missing(self):
        """Entity is not created if entity id attribute is missing"""
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_registration" version="2022110901">'
            "<formhub><uuid>d156a2dce4c34751af57f21ef5c4e6cc</uuid></formhub>"
            "<location>-1.286905 36.772845 0 0</location>"
            "<species>purpleheart</species>"
            "<circumference>300</circumference>"
            "<intake_notes />"
            "<meta>"
            "<instanceID>uuid:aa3f042e-cfec-4d2a-8b5b-212e3b04802b</instanceID>"
            "<instanceName>300cm purpleheart</instanceName>"
            '<entity create="1" dataset="trees">'
            "<label>300cm purpleheart</label>"
            "</entity>"
            "</meta>"
            "</data>"
        )
        instance = Instance.objects.create(xml=xml, user=self.user, xform=self.xform)

        create_or_update_entity_from_instance(instance)

        self.assertEqual(Entity.objects.count(), 0)

    def test_entity_not_updated_if_id_missing(self):
        """Entity is not updated if entity id attribute is missing"""
        entity_list = EntityList.objects.get(name="trees", project=self.project)
        entity = Entity.objects.create(
            entity_list=entity_list,
            json={
                "species": "purpleheart",
                "geometry": "-1.286905 36.772845 0 0",
                "circumference_cm": 300,
                "label": "300cm purpleheart",
            },
            uuid="dbee4c32-a922-451c-9df7-42f40bf78f48",
        )
        original_json = entity.json.copy()
        update_xform = self._publish_entity_update_form(self.user)
        update_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_update" version="2024050801">'
            "<formhub><uuid>a9caf13e366b44a68f173bbb6746e3d4</uuid></formhub>"
            "<tree>dbee4c32-a922-451c-9df7-42f40bf78f48</tree>"
            "<circumference>30</circumference>"
            "<today>2024-05-28</today>"
            "<meta>"
            "<instanceID>uuid:45d27780-48fd-4035-8655-9332649385bd</instanceID>"
            "<instanceName>30cm dbee4c32-a922-451c-9df7-42f40bf78f48</instanceName>"
            '<entity dataset="trees" update="1" baseVersion=""/>'
            "</meta>"
            "</data>"
        )
        update_instance = Instance.objects.create(
            xml=update_xml, user=self.user, xform=update_xform
        )

        create_or_update_entity_from_instance(update_instance)

        entity.refresh_from_db()
        self.assertDictEqual(entity.json, original_json)

    def test_entity_not_created_if_create_attribute_missing(self):
        """Entity is not created if create attribute is missing"""
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_registration" version="2022110901">'
            "<formhub><uuid>d156a2dce4c34751af57f21ef5c4e6cc</uuid></formhub>"
            "<location>-1.286905 36.772845 0 0</location>"
            "<species>purpleheart</species>"
            "<circumference>300</circumference>"
            "<intake_notes />"
            "<meta>"
            "<instanceID>uuid:aa3f042e-cfec-4d2a-8b5b-212e3b04802b</instanceID>"
            "<instanceName>300cm purpleheart</instanceName>"
            '<entity dataset="trees" id="cc3e4c32-a922-451c-9df7-42f40bf78f48">'
            "<label>300cm purpleheart</label>"
            "</entity>"
            "</meta>"
            "</data>"
        )
        instance = Instance.objects.create(xml=xml, user=self.user, xform=self.xform)

        create_or_update_entity_from_instance(instance)

        self.assertEqual(Entity.objects.count(), 0)

    def test_entity_not_updated_if_update_attribute_missing(self):
        """Entity is not updated if update attribute is missing"""
        entity_list = EntityList.objects.get(name="trees", project=self.project)
        entity = Entity.objects.create(
            entity_list=entity_list,
            json={
                "species": "purpleheart",
                "geometry": "-1.286905 36.772845 0 0",
                "circumference_cm": 300,
                "label": "300cm purpleheart",
            },
            uuid="dbee4c32-a922-451c-9df7-42f40bf78f48",
        )
        original_json = entity.json.copy()
        update_xform = self._publish_entity_update_form(self.user)
        update_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_update" version="2024050801">'
            "<formhub><uuid>a9caf13e366b44a68f173bbb6746e3d4</uuid></formhub>"
            "<tree>dbee4c32-a922-451c-9df7-42f40bf78f48</tree>"
            "<circumference>30</circumference>"
            "<today>2024-05-28</today>"
            "<meta>"
            "<instanceID>uuid:45d27780-48fd-4035-8655-9332649385bd</instanceID>"
            "<instanceName>30cm dbee4c32-a922-451c-9df7-42f40bf78f48</instanceName>"
            '<entity dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48"'
            ' baseVersion=""/>'
            "</meta>"
            "</data>"
        )
        update_instance = Instance.objects.create(
            xml=update_xml, user=self.user, xform=update_xform
        )

        create_or_update_entity_from_instance(update_instance)

        entity.refresh_from_db()
        self.assertDictEqual(entity.json, original_json)

    def test_entity_created_if_duplicate_other_project(self):
        """Entity is created even if duplicate uuid exists in another project"""
        # Simulate an existing Entity same uuid, different project
        project = Project.objects.create(
            name="Project B", created_by=self.user, organization=self.user
        )
        self._publish_registration_form(self.user, project)
        entity_list = EntityList.objects.get(name="trees", project=project)
        Entity.objects.create(
            entity_list=entity_list,
            json={
                "species": "purpleheart",
                "geometry": "-1.286905 36.772845 0 0",
                "circumference_cm": 30,
                "label": "300cm purpleheart",
            },
            uuid="dbee4c32-a922-451c-9df7-42f40bf78f48",
        )

        self.assertEqual(Entity.objects.count(), 1)

        create_or_update_entity_from_instance(self.instance)

        self.assertEqual(Entity.objects.count(), 2)

    def test_entity_creation_rejected_if_duplicate_same_project(self):
        """Entity is rejected if duplicate uuid exists in the same project"""
        # Simulate an existing Entity same uuid, same project
        entity_list = EntityList.objects.get(name="trees", project=self.project)
        Entity.objects.create(
            entity_list=entity_list,
            json={
                "species": "purpleheart",
                "geometry": "-1.286905 36.772845 0 0",
                "circumference_cm": 30,
                "label": "300cm purpleheart",
            },
            uuid="dbee4c32-a922-451c-9df7-42f40bf78f48",
        )

        self.assertEqual(Entity.objects.count(), 1)

        create_or_update_entity_from_instance(self.instance)

        self.assertEqual(Entity.objects.count(), 1)

    def test_entity_updated_if_duplicate_other_project(self):
        """Entity is updated even if duplicate uuid exists in another project"""
        entity_list = EntityList.objects.get(name="trees", project=self.project)
        entity = Entity.objects.create(
            entity_list=entity_list,
            json={
                "species": "purpleheart",
                "geometry": "-1.286905 36.772845 0 0",
                "circumference_cm": 300,
                "label": "300cm purpleheart",
            },
            uuid="dbee4c32-a922-451c-9df7-42f40bf78f48",
        )
        # Create duplicate entity in a different project
        other_project = Project.objects.create(
            name="Project B", created_by=self.user, organization=self.user
        )
        self._publish_registration_form(self.user, other_project)
        other_entity_list = EntityList.objects.get(name="trees", project=other_project)
        other_entity = Entity.objects.create(
            entity_list=other_entity_list,
            json={
                "species": "mora",
                "geometry": "-1.0 36.0 0 0",
                "circumference_cm": 100,
                "label": "100cm mora",
            },
            uuid="dbee4c32-a922-451c-9df7-42f40bf78f48",
        )

        self.assertEqual(Entity.objects.count(), 2)

        # Publish update form in current project and submit update
        update_xform = self._publish_entity_update_form(self.user)
        update_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_update" version="2024050801">'
            "<formhub><uuid>a9caf13e366b44a68f173bbb6746e3d4</uuid></formhub>"
            "<tree>dbee4c32-a922-451c-9df7-42f40bf78f48</tree>"
            "<circumference>30</circumference>"
            "<today>2024-05-28</today>"
            "<meta>"
            "<instanceID>uuid:45d27780-48fd-4035-8655-9332649385bd</instanceID>"
            "<instanceName>30cm dbee4c32-a922-451c-9df7-42f40bf78f48</instanceName>"
            '<entity dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48"'
            ' update="1" baseVersion=""/>'
            "</meta>"
            "</data>"
        )
        update_instance = Instance.objects.create(
            xml=update_xml, user=self.user, xform=update_xform
        )

        create_or_update_entity_from_instance(update_instance)

        # No new Entity created
        self.assertEqual(Entity.objects.count(), 2)

        # Entity in current project is updated
        entity.refresh_from_db()
        self.assertEqual(entity.json["circumference_cm"], 30)
        self.assertEqual(entity.json["latest_visit"], "2024-05-28")
        # Original properties preserved
        self.assertEqual(entity.json["species"], "purpleheart")
        self.assertEqual(entity.json["geometry"], "-1.286905 36.772845 0 0")

        # Entity in other project is NOT updated
        other_entity.refresh_from_db()
        self.assertEqual(other_entity.json["circumference_cm"], 100)
        self.assertNotIn("latest_visit", other_entity.json)

        # EntityHistory created with correct mutation type
        entity_history = entity.history.first()
        registration_form = RegistrationForm.objects.get(xform=update_xform)
        self.assertEqual(entity_history.registration_form, registration_form)
        self.assertEqual(entity_history.instance, update_instance)
        self.assertEqual(
            entity_history.mutation_type, EntityHistory.MutationType.UPDATE
        )

    def test_entities_created_from_repeat(self):
        """A repeat creates multiple Entities in the same EntityList"""
        # Publish registration form
        md = """
        | survey   |
        |          | type         | name         | label        | save_to      |
        |          | begin_repeat | tree         | Tree         |              |
        |          | barcode      | tree_id      | Tree ID      |              |
        |          | text         | year_planted | Year planted | year_planted |
        |          | end_repeat   |              |              |              |
        | settings |              |              |              |              |
        |          | form_title   | form_id      | version      |              |
        |          | Trees        | trees        | 202607241122 |              |
        | entities |              |              |              |              |
        |          | list_name    | label        |              |              |
        |          | trees_repeat | ${tree_id}   |              |              |
        """
        xform = self._publish_markdown(md, self.user)
        entity_list = EntityList.objects.get(name="trees_repeat")
        xml = (
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_repeats" version="202607241122">'
            "<formhub><uuid>080c4868778a4c9fa20e71f6dc3ef285</uuid></formhub>"
            "<tree>"
            "<tree_id>1</tree_id>"
            "<year_planted>2014</year_planted>"
            "<meta>"
            '<entity dataset="trees_repeat" create="1" '
            'id="e02dc9a9-0451-419d-934d-6d5621e4c5d6">'
            "<label>1</label>"
            "</entity>"
            "</meta>"
            "</tree>"
            "<tree>"
            "<tree_id>2</tree_id>"
            "<year_planted>2014</year_planted>"
            "<meta>"
            '<entity dataset="trees_repeat" create="1" '
            'id="c14614e1-0bec-491c-b287-d2a4f7353ab9">'
            "<label>2</label>"
            "</entity>"
            "</meta>"
            "</tree>"
            "<meta>"
            "<instanceID>uuid:86d21baf-75a2-4907-be8d-84dbacae2ebd</instanceID>"
            "</meta>"
            "</data>"
        )
        instance = Instance.objects.create(xml=xml, user=self.user, xform=xform)

        self.assertEqual(Entity.objects.filter(entity_list=entity_list).count(), 0)

        create_or_update_entity_from_instance(instance)

        self.assertEqual(Entity.objects.filter(entity_list=entity_list).count(), 2)

        registration_form = RegistrationForm.objects.get(xform=xform)

        # Each repeat instance creates an Entity from its own data
        first_entity = Entity.objects.get(uuid="e02dc9a9-0451-419d-934d-6d5621e4c5d6")
        first_json = {"year_planted": "2014", "label": "1"}
        self.assertEqual(first_entity.entity_list, entity_list)
        self.assertDictEqual(first_entity.json, first_json)
        self.assertEqual(first_entity.history.count(), 1)

        first_history = first_entity.history.first()

        self.assertEqual(first_history.registration_form, registration_form)
        self.assertEqual(first_history.instance, instance)
        self.assertEqual(first_history.xml, instance.xml)
        self.assertDictEqual(first_history.json, first_json)
        self.assertEqual(first_history.form_version, xform.version)
        self.assertEqual(first_history.created_by, instance.user)
        self.assertEqual(first_history.mutation_type, EntityHistory.MutationType.CREATE)

        second_entity = Entity.objects.get(uuid="c14614e1-0bec-491c-b287-d2a4f7353ab9")
        second_json = {"year_planted": "2014", "label": "2"}
        self.assertEqual(second_entity.entity_list, entity_list)
        self.assertDictEqual(second_entity.json, second_json)
        self.assertEqual(second_entity.history.count(), 1)

        second_history = second_entity.history.first()

        self.assertEqual(second_history.registration_form, registration_form)
        self.assertEqual(second_history.instance, instance)
        self.assertEqual(second_history.xml, instance.xml)
        self.assertDictEqual(second_history.json, second_json)
        self.assertEqual(second_history.form_version, xform.version)
        self.assertEqual(second_history.created_by, instance.user)
        self.assertEqual(
            second_history.mutation_type, EntityHistory.MutationType.CREATE
        )

    def test_entities_updated_from_repeat(self):
        """A repeat updates multiple Entities in the same EntityList"""
        md = """
        | survey   |
        |          | type         | name         | label        | save_to      |
        |          | begin_repeat | tree         | Tree         |              |
        |          | barcode      | tree_id      | Tree ID      |              |
        |          | text         | year_planted | Year planted | year_planted |
        |          | end_repeat   |              |              |              |
        | settings |              |              |              |              |
        |          | form_title   | form_id      | version      |              |
        |          | Trees        | trees        | 202607241130 |              |
        | entities |              |              |              |              |
        |          | list_name    | label        |              |              |
        |          | trees_repeat | ${tree_id}   |              |              |
        """
        xform = self._publish_markdown(md, self.user)
        entity_list = EntityList.objects.get(name="trees_repeat")
        # Existing Entities to be updated
        first_entity = Entity.objects.create(
            entity_list=entity_list,
            json={"year_planted": "2014", "label": "1"},
            uuid="e02dc9a9-0451-419d-934d-6d5621e4c5d6",
        )
        second_entity = Entity.objects.create(
            entity_list=entity_list,
            json={"year_planted": "2014", "label": "2"},
            uuid="c14614e1-0bec-491c-b287-d2a4f7353ab9",
        )
        xml = (
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_repeats" version="202607241130">'
            "<formhub><uuid>080c4868778a4c9fa20e71f6dc3ef285</uuid></formhub>"
            "<tree>"
            "<tree_id>1</tree_id>"
            "<year_planted>2015</year_planted>"
            "<meta>"
            '<entity dataset="trees_repeat" update="1" '
            'id="e02dc9a9-0451-419d-934d-6d5621e4c5d6" baseVersion="1"/>'
            "</meta>"
            "</tree>"
            "<tree>"
            "<tree_id>2</tree_id>"
            "<year_planted>2016</year_planted>"
            "<meta>"
            '<entity dataset="trees_repeat" update="1" '
            'id="c14614e1-0bec-491c-b287-d2a4f7353ab9" baseVersion="1"/>'
            "</meta>"
            "</tree>"
            "<meta>"
            "<instanceID>uuid:86d21baf-75a2-4907-be8d-84dbacae2ebd</instanceID>"
            "</meta>"
            "</data>"
        )
        instance = Instance.objects.create(xml=xml, user=self.user, xform=xform)

        create_or_update_entity_from_instance(instance)

        # No new Entities created
        self.assertEqual(Entity.objects.filter(entity_list=entity_list).count(), 2)

        registration_form = RegistrationForm.objects.get(xform=xform)

        # Each repeat instance updates its own Entity, leaving the label unchanged
        first_entity.refresh_from_db()
        first_json = {"year_planted": "2015", "label": "1"}
        self.assertDictEqual(first_entity.json, first_json)
        self.assertEqual(first_entity.history.count(), 1)

        first_history = first_entity.history.first()

        self.assertEqual(first_history.registration_form, registration_form)
        self.assertEqual(first_history.instance, instance)
        self.assertEqual(first_history.xml, instance.xml)
        self.assertDictEqual(first_history.json, first_json)
        self.assertEqual(first_history.form_version, xform.version)
        self.assertEqual(first_history.created_by, instance.user)
        self.assertEqual(first_history.mutation_type, EntityHistory.MutationType.UPDATE)

        second_entity.refresh_from_db()
        second_json = {"year_planted": "2016", "label": "2"}
        self.assertDictEqual(second_entity.json, second_json)
        self.assertEqual(second_entity.history.count(), 1)

        second_history = second_entity.history.first()

        self.assertEqual(second_history.registration_form, registration_form)
        self.assertEqual(second_history.instance, instance)
        self.assertEqual(second_history.xml, instance.xml)
        self.assertDictEqual(second_history.json, second_json)
        self.assertEqual(second_history.form_version, xform.version)
        self.assertEqual(second_history.created_by, instance.user)
        self.assertEqual(
            second_history.mutation_type, EntityHistory.MutationType.UPDATE
        )

    def test_same_entity_updated_twice_from_repeat(self):
        """Each repeat instance updates the Entity when they share the Entity"""
        md = """
        | survey   |
        |          | type         | name         | label        | save_to      |
        |          | begin_repeat | tree         | Tree         |              |
        |          | barcode      | tree_id      | Tree ID      |              |
        |          | text         | year_planted | Year planted | year_planted |
        |          | end_repeat   |              |              |              |
        | settings |              |              |              |              |
        |          | form_title   | form_id      | version      |              |
        |          | Trees        | trees        | 202607241130 |              |
        | entities |              |              |              |              |
        |          | list_name    | label        |              |              |
        |          | trees_repeat | ${tree_id}   |              |              |
        """
        xform = self._publish_markdown(md, self.user)
        entity_list = EntityList.objects.get(name="trees_repeat")
        entity = Entity.objects.create(
            entity_list=entity_list,
            json={"year_planted": "2014", "label": "1"},
            uuid="e02dc9a9-0451-419d-934d-6d5621e4c5d6",
        )
        xml = (
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees" version="202607241130">'
            "<formhub><uuid>080c4868778a4c9fa20e71f6dc3ef285</uuid></formhub>"
            "<tree>"
            "<tree_id>1</tree_id>"
            "<year_planted>2015</year_planted>"
            "<meta>"
            '<entity dataset="trees_repeat" update="1" '
            'id="e02dc9a9-0451-419d-934d-6d5621e4c5d6" baseVersion="1"/>'
            "</meta>"
            "</tree>"
            "<tree>"
            "<tree_id>1</tree_id>"
            "<year_planted>2016</year_planted>"
            "<meta>"
            '<entity dataset="trees_repeat" update="1" '
            'id="e02dc9a9-0451-419d-934d-6d5621e4c5d6" baseVersion="1"/>'
            "</meta>"
            "</tree>"
            "<meta>"
            "<instanceID>uuid:86d21baf-75a2-4907-be8d-84dbacae2ebd</instanceID>"
            "</meta>"
            "</data>"
        )
        instance = Instance.objects.create(xml=xml, user=self.user, xform=xform)

        create_or_update_entity_from_instance(instance)

        entity.refresh_from_db()
        self.assertDictEqual(entity.json, {"year_planted": "2016", "label": "1"})
        self.assertEqual(entity.version, 3)
        self.assertEqual(
            list(entity.history.order_by("pk").values_list("version", flat=True)),
            [2, 3],
        )

    def _run_while_first_is_uncommitted(self, first, second):
        """Run `second` before `first` has committed its change"""
        applied = threading.Event()
        release = threading.Event()
        errors = []

        def run_first():
            try:
                with transaction.atomic():
                    first()
                    applied.set()
                    release.wait(timeout=10)
            except Exception as exc:  # pylint: disable=broad-exception-caught
                errors.append(exc)
                applied.set()
            finally:
                connection.close()

        def run_second():
            try:
                second()
            except Exception as exc:  # pylint: disable=broad-exception-caught
                errors.append(exc)
            finally:
                connection.close()

        first_thread = threading.Thread(target=run_first)
        second_thread = threading.Thread(target=run_second)
        first_thread.start()
        self.assertTrue(applied.wait(timeout=10))
        second_thread.start()
        try:
            self._wait_until_another_backend_waits()
        finally:
            release.set()
            first_thread.join(timeout=10)
            second_thread.join(timeout=10)

        self.assertFalse(first_thread.is_alive())
        self.assertFalse(second_thread.is_alive())
        self.assertEqual(errors, [])

    def _wait_until_another_backend_waits(self, timeout=10):
        """Wait until another connection to the test database waits for a lock"""
        deadline = time.monotonic() + timeout

        while time.monotonic() < deadline:
            if self._another_backend_waits():
                return

            time.sleep(0.01)

        self.fail("No other connection waited for a lock")

    @staticmethod
    def _another_backend_waits():
        """Return whether another connection to the test database waits for a lock"""
        with connection.cursor() as cursor:
            cursor.execute(
                "SELECT count(*) FROM pg_locks l"
                " JOIN pg_stat_activity a ON a.pid = l.pid"
                " WHERE NOT l.granted AND l.pid <> pg_backend_pid()"
                " AND a.datname = current_database()"
            )

            return cursor.fetchone()[0] > 0

    def _run_second_after_first_entity_save(self, first, second):
        """Start `second` once `first` has saved an Entity

        `first` then waits until `second` waits for a lock before going on.
        """
        reached = threading.Event()
        errors = []

        def pause(sender, instance, **kwargs):
            if threading.current_thread().name != "first" or reached.is_set():
                return

            reached.set()
            self._wait_until_another_backend_waits()

        def run(func):
            try:
                func()
            except Exception as exc:  # pylint: disable=broad-exception-caught
                errors.append(exc)
            finally:
                connection.close()

        post_save.connect(pause, sender=Entity, weak=False)
        first_thread = threading.Thread(target=run, args=(first,), name="first")
        second_thread = threading.Thread(target=run, args=(second,), name="second")

        try:
            first_thread.start()
            self.assertTrue(reached.wait(timeout=10))
            second_thread.start()
        finally:
            first_thread.join(timeout=30)
            second_thread.join(timeout=30)
            post_save.disconnect(pause, sender=Entity)

        self.assertFalse(first_thread.is_alive())
        self.assertFalse(second_thread.is_alive())
        self.assertEqual(errors, [])

    def _run_pausing_after_first_entity_save(self, first, second):
        """Run `first` and `second` at once, each pausing after its first Entity save

        Each waits until the other has saved an Entity or is waiting for a lock.
        """
        reached = {"first": threading.Event(), "second": threading.Event()}
        errors = []

        def pause(sender, instance, **kwargs):
            name = threading.current_thread().name

            if name not in reached or reached[name].is_set():
                return

            reached[name].set()
            other = reached["second" if name == "first" else "first"]
            deadline = time.monotonic() + 10

            while time.monotonic() < deadline:
                if other.is_set() or self._another_backend_waits():
                    return

                time.sleep(0.01)

            self.fail("The other writer neither saved an Entity nor waited for a lock")

        def run(func):
            try:
                func()
            except Exception as exc:  # pylint: disable=broad-exception-caught
                errors.append(exc)
            finally:
                connection.close()

        post_save.connect(pause, sender=Entity, weak=False)
        threads = [
            threading.Thread(target=run, args=(first,), name="first"),
            threading.Thread(target=run, args=(second,), name="second"),
        ]

        try:
            for thread in threads:
                thread.start()

            for thread in threads:
                thread.join(timeout=30)
        finally:
            post_save.disconnect(pause, sender=Entity)

        for thread in threads:
            self.assertFalse(thread.is_alive())

        self.assertEqual(errors, [])

    def test_concurrent_creates_of_same_entity(self):
        """Two submissions creating the same Entity at once both succeed"""
        other_instance = Instance.objects.create(
            xml=self.xml.replace(
                "9d3f042e-cfec-4d2a-8b5b-212e3b04802b",
                "5e1c2a3b-4d5e-4f60-8a7b-9c0d1e2f3a4b",
            ),
            user=self.user,
            xform=self.xform,
        )

        self._run_while_first_is_uncommitted(
            lambda: create_or_update_entity_from_instance(self.instance),
            lambda: create_or_update_entity_from_instance(other_instance),
        )

        self.assertEqual(Entity.objects.count(), 1)
        entity = Entity.objects.get()
        self.assertEqual(entity.version, 1)
        self.assertEqual(entity.history.get().instance, self.instance)

    def test_concurrent_updates_keep_both_changes(self):
        """Concurrent updates to different properties keep both changes"""
        update_xform = self._publish_entity_update_form(self.user, self.project)
        self._simulate_existing_entity()
        update_instance = self._create_entity_update_instance(
            update_xform, 30, "2024-05-28", "45d27780-48fd-4035-8655-9332649385bd"
        )

        def api_update():
            entity = Entity.objects.get(pk=self.entity.pk)
            serializer = EntitySerializer(
                entity,
                data={"data": {"species": "mora"}},
                context={
                    "request": SimpleNamespace(user=self.user),
                    "entity_list": self.entity_list,
                },
            )
            serializer.is_valid(raise_exception=True)
            serializer.save()

        self._run_while_first_is_uncommitted(
            lambda: create_or_update_entity_from_instance(update_instance),
            api_update,
        )

        self.entity.refresh_from_db()
        self.assertEqual(self.entity.json["circumference_cm"], 30)
        self.assertEqual(self.entity.json["latest_visit"], "2024-05-28")
        self.assertEqual(self.entity.json["species"], "mora")
        self.assertEqual(self.entity.version, 3)
        self.assertEqual(
            list(self.entity.history.order_by("pk").values_list("version", flat=True)),
            [2, 3],
        )

    def test_submission_updates_entity_before_api_update_based_on_it(self):
        """An API update fails if a submission updates the Entity first"""
        update_xform = self._publish_entity_update_form(self.user, self.project)
        self._simulate_existing_entity()
        update_instance = self._create_entity_update_instance(
            update_xform, 30, "2024-05-28", "45d27780-48fd-4035-8655-9332649385bd"
        )

        def api_update():
            entity = Entity.objects.get(pk=self.entity.pk)
            self.assertEqual(entity.version, 1)
            serializer = EntitySerializer(
                entity,
                data={"data": {"species": "mora"}, "baseVersion": 1},
                context={
                    "request": SimpleNamespace(user=self.user),
                    "entity_list": self.entity_list,
                },
            )
            serializer.is_valid(raise_exception=True)

            with self.assertRaises(EntityVersionConflictError) as error:
                serializer.save()

            self.assertEqual(error.exception.entity.version, 2)

        self._run_while_first_is_uncommitted(
            lambda: create_or_update_entity_from_instance(update_instance),
            api_update,
        )

        self.entity.refresh_from_db()
        self.assertEqual(self.entity.json["circumference_cm"], 30)
        self.assertEqual(self.entity.json["species"], "purpleheart")
        self.assertEqual(self.entity.version, 2)

    def _create_registration_instance(self, entity_ids, flag='create="1" '):
        """Create an Instance whose meta names each of `entity_ids`"""
        return self._create_instance_with_entity_nodes(
            [("trees", entity_id) for entity_id in entity_ids], flag
        )

    def _create_instance_with_entity_nodes(self, nodes, flag='create="1" '):
        """Create an Instance whose meta names each (dataset, id) in `nodes`"""
        entities = "".join(
            f'<entity {flag}dataset="{dataset}" id="{entity_id}">'
            "<label>300cm purpleheart</label>"
            "</entity>"
            for dataset, entity_id in nodes
        )
        xml = self.xml.replace(
            '<entity create="1" dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48">'
            "<label>300cm purpleheart</label>"
            "</entity>",
            entities,
        ).replace(
            "9d3f042e-cfec-4d2a-8b5b-212e3b04802b",
            str(uuid.uuid4()),
        )

        return Instance.objects.create(xml=xml, user=self.user, xform=self.xform)

    def _count_advisory_locks_after_processing(self, instance):
        """Process `instance` and count the advisory locks it still holds"""
        with transaction.atomic():
            create_or_update_entity_from_instance(instance)

            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT count(*) FROM pg_locks"
                    " WHERE locktype = 'advisory' AND pid = pg_backend_pid()"
                )

                return cursor.fetchone()[0]

    def test_entity_nodes_without_mutation_not_locked(self):
        """Entity nodes that neither create nor update take no locks"""
        instance = self._create_registration_instance(
            [str(uuid.uuid4()) for _ in range(5)], flag=""
        )

        self.assertEqual(self._count_advisory_locks_after_processing(instance), 0)
        self.assertEqual(Entity.objects.count(), 0)

    def test_locks_bounded_for_many_entities(self):
        """A submission naming many Entities takes one lock per Entity List"""
        entity_ids = [str(uuid.uuid4()) for _ in range(150)]
        instance = self._create_registration_instance(entity_ids)

        self.assertEqual(self._count_advisory_locks_after_processing(instance), 1)
        self.assertEqual(Entity.objects.count(), 150)

    def test_entity_locks_taken_in_key_order(self):
        """A submission takes its Entity locks in ascending key order"""
        instance = self._create_registration_instance(
            [str(uuid.uuid4()) for _ in range(MAX_ENTITY_LOCKS)]
        )

        with CaptureQueriesContext(connection) as context:
            create_or_update_entity_from_instance(instance)

        prefix = "SELECT pg_advisory_xact_lock("
        lock_keys = [
            int(query["sql"][len(prefix) : -1])
            for query in context.captured_queries
            if query["sql"].startswith(prefix)
        ]
        self.assertEqual(len(lock_keys), MAX_ENTITY_LOCKS)
        self.assertEqual(lock_keys, sorted(lock_keys))

    def test_entity_list_locks_taken_in_key_order(self):
        """Entity List locks are taken in ascending key order"""
        ids = range(1, MAX_ENTITY_LOCKS + 1)
        keys = sorted(_advisory_lock_key(f"entity_list:{pk}") for pk in ids)
        for count, suffix in ((1, "_shared"), (2, "")):
            entity_ids = {(pk, str(uuid.uuid4())) for pk in ids for _ in range(count)}
            with transaction.atomic(), CaptureQueriesContext(connection) as context:
                lock_entity_ids(entity_ids)

            prefix = f"SELECT pg_advisory_xact_lock{suffix}("
            lock_keys = [
                int(query["sql"][len(prefix) : -1])
                for query in context
                if query["sql"].startswith(prefix)
            ]
            self.assertEqual(lock_keys, keys)

    def test_entity_lock_limit_boundary(self):
        """A submission at the limit locks each Entity, one over locks the list"""
        for count, expected_locks in (
            (MAX_ENTITY_LOCKS, MAX_ENTITY_LOCKS + 1),
            (MAX_ENTITY_LOCKS + 1, 1),
        ):
            with self.subTest(count=count):
                instance = self._create_registration_instance(
                    [str(uuid.uuid4()) for _ in range(count)]
                )

                self.assertEqual(
                    self._count_advisory_locks_after_processing(instance),
                    expected_locks,
                )

    def test_concurrent_creates_with_differently_spelled_id(self):
        """Creates of one Entity with its id spelled two ways keep one Entity"""
        other_instance = self._create_registration_instance(
            ["DBEE4C32-A922-451C-9DF7-42F40BF78F48"]
        )

        self._run_while_first_is_uncommitted(
            lambda: create_or_update_entity_from_instance(self.instance),
            lambda: create_or_update_entity_from_instance(other_instance),
        )

        self.assertEqual(Entity.objects.count(), 1)

    def test_concurrent_creates_from_small_and_large_submissions(self):
        """A small and a large submission creating the same Entity both succeed"""
        entity_id = "dbee4c32-a922-451c-9df7-42f40bf78f48"
        large_instance = self._create_registration_instance(
            [entity_id] + [str(uuid.uuid4()) for _ in range(150)]
        )

        self._run_while_first_is_uncommitted(
            lambda: create_or_update_entity_from_instance(large_instance),
            lambda: create_or_update_entity_from_instance(self.instance),
        )

        entity = Entity.objects.get(uuid=entity_id)
        self.assertEqual(entity.history.get().instance, large_instance)

    def test_concurrent_updates_across_lists_in_opposite_order(self):
        """Submissions updating two Entity Lists in opposite orders both apply"""
        trees = EntityList.objects.get(name="trees", project=self.project)
        shrubs = EntityList.objects.create(name="shrubs", project=self.project)
        RegistrationForm.objects.create(entity_list=shrubs, xform=self.xform)
        entities = [
            Entity.objects.create(entity_list=entity_list, json={"label": "old"})
            for entity_list in (trees, shrubs, shrubs, trees)
        ]
        first_instance = self._create_instance_with_entity_nodes(
            [("trees", entities[0].uuid), ("shrubs", entities[1].uuid)],
            flag='update="1" ',
        )
        second_instance = self._create_instance_with_entity_nodes(
            [("shrubs", entities[2].uuid), ("trees", entities[3].uuid)],
            flag='update="1" ',
        )

        self._run_pausing_after_first_entity_save(
            lambda: create_or_update_entity_from_instance(first_instance),
            lambda: create_or_update_entity_from_instance(second_instance),
        )

        for entity in entities:
            entity.refresh_from_db()
            self.assertEqual(entity.version, 2)

    def test_submission_and_api_update_of_its_second_entity(self):
        """A submission and an API update of its second Entity both apply"""
        trees = EntityList.objects.get(name="trees", project=self.project)
        first_entity, second_entity = [
            Entity.objects.create(entity_list=trees, json={"label": "old"})
            for _ in range(2)
        ]
        instance = self._create_instance_with_entity_nodes(
            [("trees", first_entity.uuid), ("trees", second_entity.uuid)],
            flag='update="1" ',
        )

        def api_update():
            serializer = EntitySerializer(
                Entity.objects.get(pk=second_entity.pk),
                data={"data": {"species": "mora"}},
                context={
                    "request": SimpleNamespace(user=self.user),
                    "entity_list": trees,
                },
            )
            serializer.is_valid(raise_exception=True)
            serializer.save()

        self._run_second_after_first_entity_save(
            lambda: create_or_update_entity_from_instance(instance),
            api_update,
        )

        first_entity.refresh_from_db()
        second_entity.refresh_from_db()
        self.assertEqual(first_entity.version, 2)
        self.assertEqual(second_entity.version, 3)
        self.assertEqual(second_entity.json["species"], "mora")

    def test_submission_and_api_create_of_its_second_entity(self):
        """An API create of a submission's second Entity waits for the submission"""
        first_id, second_id = [str(uuid.uuid4()) for _ in range(2)]
        trees = EntityList.objects.get(name="trees", project=self.project)
        instance = self._create_registration_instance([first_id, second_id])

        def api_create():
            serializer = EntitySerializer(
                data={
                    "uuid": second_id,
                    "label": "mora",
                    "data": {"species": "mora"},
                },
                context={
                    "request": SimpleNamespace(user=self.user),
                    "entity_list": trees,
                },
            )
            serializer.is_valid(raise_exception=True)

            with self.assertRaises(ValidationError) as error:
                serializer.save()

            self.assertEqual(
                str(error.exception.detail["uuid"][0]),
                "An Entity with that uuid already exists.",
            )

        self._run_second_after_first_entity_save(
            lambda: create_or_update_entity_from_instance(instance),
            api_create,
        )

        self.assertEqual(Entity.objects.count(), 2)
        self.assertEqual(
            Entity.objects.get(uuid=second_id).history.get().instance, instance
        )

    def test_entity_update_opens_no_savepoint(self):
        """Updating Entities from a submission opens no savepoint per Entity"""
        update_xform = self._publish_entity_update_form(self.user, self.project)
        self._simulate_existing_entity()
        update_instance = self._create_entity_update_instance(
            update_xform, 30, "2024-05-28", "45d27780-48fd-4035-8655-9332649385bd"
        )

        with CaptureQueriesContext(connection) as context:
            create_or_update_entity_from_instance(update_instance)

        self.entity.refresh_from_db()
        self.assertEqual(self.entity.version, 2)
        self.assertFalse(
            [
                query["sql"]
                for query in context.captured_queries
                if query["sql"].startswith("SAVEPOINT")
            ]
        )

    def test_instance_deleted_after_load(self):
        """An Instance deleted after it was loaded does not update the Entity"""
        xform = self._publish_entity_update_form(self.user, self.project)
        self._simulate_existing_entity()
        instance = self._create_entity_update_instance(
            xform, 30, "2024-05-28", "45d27780-48fd-4035-8655-9332649385bd"
        )
        Instance.objects.filter(pk=instance.pk).update(deleted_at=timezone.now())

        create_or_update_entity_from_instance(instance)

        self.entity.refresh_from_db()
        self.assertEqual(self.entity.json["circumference_cm"], 300)
        self.assertEqual(self.entity.history.count(), 0)

    def test_instance_edited_after_load(self):
        """An Instance edited after it was loaded updates the Entity from the edit"""
        xform = self._publish_entity_update_form(self.user, self.project)
        self._simulate_existing_entity()
        instance = self._create_entity_update_instance(
            xform, 30, "2024-05-28", "45d27780-48fd-4035-8655-9332649385bd"
        )
        edited_xml = instance.xml.replace(
            "<circumference>30</circumference>", "<circumference>32</circumference>"
        )
        Instance.objects.filter(pk=instance.pk).update(xml=edited_xml)

        create_or_update_entity_from_instance(instance)

        self.entity.refresh_from_db()
        self.assertEqual(self.entity.json["circumference_cm"], 32)
        self.assertEqual(self.entity.history.get().xml, edited_xml)

    def test_instance_processed_twice_with_lagging_replica(self):
        """The Entity is updated once when the replica hasn't replayed the update"""
        xform = self._publish_entity_update_form(self.user, self.project)
        self._simulate_existing_entity()
        instance = self._create_entity_update_instance(
            xform, 30, "2024-05-28", "45d27780-48fd-4035-8655-9332649385bd"
        )

        with lagging_replica():
            create_or_update_entity_from_instance(instance)
            create_or_update_entity_from_instance(instance)

        self.assertEqual(self.entity.history.count(), 1)

    def test_instance_permanently_deleted_after_load(self):
        """An Instance permanently deleted after it was loaded is skipped"""
        xform = self._publish_entity_update_form(self.user, self.project)
        self._simulate_existing_entity()
        instance = self._create_entity_update_instance(
            xform, 30, "2024-05-28", "45d27780-48fd-4035-8655-9332649385bd"
        )
        Instance.objects.filter(pk=instance.pk).delete()

        create_or_update_entity_from_instance(instance)

        self.entity.refresh_from_db()
        self.assertEqual(self.entity.json["circumference_cm"], 300)

    def test_entities_updated_from_repeat_with_empty_instance(self):
        """Each Entity is updated from its own repeat instance

        An empty repeat instance is dropped from the parsed submission, so each
        Entity is matched to its own data by reading the submission XML.
        """
        md = """
        | survey   |
        |          | type         | name         | label        | save_to      |
        |          | begin_repeat | tree         | Tree         |              |
        |          | barcode      | tree_id      | Tree ID      |              |
        |          | text         | year_planted | Year planted | year_planted |
        |          | end_repeat   |              |              |              |
        | settings |              |              |              |              |
        |          | form_title   | form_id      | version      |              |
        |          | Trees        | trees        | 202607241131 |              |
        | entities |              |              |              |              |
        |          | list_name    | label        |              |              |
        |          | trees_repeat | ${tree_id}   |              |              |
        """
        xform = self._publish_markdown(md, self.user)
        entity_list = EntityList.objects.get(name="trees_repeat")
        # Existing Entities to be updated
        first_entity = Entity.objects.create(
            entity_list=entity_list,
            json={"year_planted": "2014", "label": "1"},
            uuid="e02dc9a9-0451-419d-934d-6d5621e4c5d6",
        )
        second_entity = Entity.objects.create(
            entity_list=entity_list,
            json={"year_planted": "2014", "label": "2"},
            uuid="c14614e1-0bec-491c-b287-d2a4f7353ab9",
        )
        # The first repeat instance is blank and precedes a populated one
        xml = (
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees" version="202607241131">'
            "<formhub><uuid>080c4868778a4c9fa20e71f6dc3ef285</uuid></formhub>"
            "<tree>"
            "<tree_id/>"
            "<year_planted/>"
            "<meta>"
            '<entity dataset="trees_repeat" update="1" '
            'id="e02dc9a9-0451-419d-934d-6d5621e4c5d6" baseVersion="1"/>'
            "</meta>"
            "</tree>"
            "<tree>"
            "<tree_id>2</tree_id>"
            "<year_planted>2016</year_planted>"
            "<meta>"
            '<entity dataset="trees_repeat" update="1" '
            'id="c14614e1-0bec-491c-b287-d2a4f7353ab9" baseVersion="1"/>'
            "</meta>"
            "</tree>"
            "<meta>"
            "<instanceID>uuid:86d21baf-75a2-4907-be8d-84dbacae2ebd</instanceID>"
            "</meta>"
            "</data>"
        )
        instance = Instance.objects.create(xml=xml, user=self.user, xform=xform)

        create_or_update_entity_from_instance(instance)

        # The populated instance updates its own Entity
        second_entity.refresh_from_db()
        self.assertDictEqual(second_entity.json, {"year_planted": "2016", "label": "2"})
        # The blank instance clears its own Entity's property
        first_entity.refresh_from_db()
        self.assertDictEqual(first_entity.json, {"label": "1"})

    def test_entities_created_from_nested_repeat(self):
        """A nested repeat creates multiple Entities in the same EntityList"""
        md = """
        | survey   |
        |          | type         | name         | label        | save_to      |
        |          | begin_repeat | tree         | Tree         |              |
        |          | begin_repeat | inspection   | Inspection   |              |
        |          | barcode      | tree_id      | Tree ID      |              |
        |          | text         | year_planted | Year planted | year_planted |
        |          | end_repeat   |              |              |              |
        |          | end_repeat   |              |              |              |
        | settings |              |              |              |              |
        |          | form_title   | form_id      | version      |              |
        |          | Trees        | trees        | 202607241122 |              |
        | entities |              |              |              |              |
        |          | list_name    | label        |              |              |
        |          | trees_repeat | ${tree_id}   |              |              |
        """
        xform = self._publish_markdown(md, self.user)
        entity_list = EntityList.objects.get(name="trees_repeat")
        xml = (
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees" version="202607241122">'
            "<formhub><uuid>080c4868778a4c9fa20e71f6dc3ef285</uuid></formhub>"
            "<tree>"
            "<inspection>"
            "<tree_id>1</tree_id>"
            "<year_planted>2014</year_planted>"
            "<meta>"
            '<entity dataset="trees_repeat" create="1" '
            'id="e02dc9a9-0451-419d-934d-6d5621e4c5d6">'
            "<label>1</label>"
            "</entity>"
            "</meta>"
            "</inspection>"
            "<inspection>"
            "<tree_id>2</tree_id>"
            "<year_planted>2015</year_planted>"
            "<meta>"
            '<entity dataset="trees_repeat" create="1" '
            'id="c14614e1-0bec-491c-b287-d2a4f7353ab9">'
            "<label>2</label>"
            "</entity>"
            "</meta>"
            "</inspection>"
            "</tree>"
            "<meta>"
            "<instanceID>uuid:86d21baf-75a2-4907-be8d-84dbacae2ebd</instanceID>"
            "</meta>"
            "</data>"
        )
        instance = Instance.objects.create(xml=xml, user=self.user, xform=xform)

        self.assertEqual(Entity.objects.filter(entity_list=entity_list).count(), 0)

        create_or_update_entity_from_instance(instance)

        self.assertEqual(Entity.objects.filter(entity_list=entity_list).count(), 2)

        registration_form = RegistrationForm.objects.get(xform=xform)

        # An entity is created from each nested repeat instance's own data
        first_entity = Entity.objects.get(uuid="e02dc9a9-0451-419d-934d-6d5621e4c5d6")
        first_json = {"year_planted": "2014", "label": "1"}
        self.assertEqual(first_entity.entity_list, entity_list)
        self.assertDictEqual(first_entity.json, first_json)
        self.assertEqual(first_entity.history.count(), 1)

        first_history = first_entity.history.first()

        self.assertEqual(first_history.registration_form, registration_form)
        self.assertEqual(first_history.instance, instance)
        self.assertEqual(first_history.xml, instance.xml)
        self.assertDictEqual(first_history.json, first_json)
        self.assertEqual(first_history.form_version, xform.version)
        self.assertEqual(first_history.created_by, instance.user)
        self.assertEqual(first_history.mutation_type, EntityHistory.MutationType.CREATE)

        second_entity = Entity.objects.get(uuid="c14614e1-0bec-491c-b287-d2a4f7353ab9")
        second_json = {"year_planted": "2015", "label": "2"}
        self.assertEqual(second_entity.entity_list, entity_list)
        self.assertDictEqual(second_entity.json, second_json)
        self.assertEqual(second_entity.history.count(), 1)

        second_history = second_entity.history.first()

        self.assertEqual(second_history.registration_form, registration_form)
        self.assertEqual(second_history.instance, instance)
        self.assertEqual(second_history.xml, instance.xml)
        self.assertDictEqual(second_history.json, second_json)
        self.assertEqual(second_history.form_version, xform.version)
        self.assertEqual(second_history.created_by, instance.user)
        self.assertEqual(
            second_history.mutation_type, EntityHistory.MutationType.CREATE
        )

    def test_entities_updated_from_nested_repeat(self):
        """A nested repeat updates multiple Entities in the same EntityList"""
        md = """
        | survey   |
        |          | type         | name         | label        | save_to      |
        |          | begin_repeat | tree         | Tree         |              |
        |          | begin_repeat | inspection   | Inspection   |              |
        |          | barcode      | tree_id      | Tree ID      |              |
        |          | text         | year_planted | Year planted | year_planted |
        |          | end_repeat   |              |              |              |
        |          | end_repeat   |              |              |              |
        | settings |              |              |              |              |
        |          | form_title   | form_id      | version      |              |
        |          | Trees        | trees        | 202607241130 |              |
        | entities |              |              |              |              |
        |          | list_name    | label        |              |              |
        |          | trees_repeat | ${tree_id}   |              |              |
        """
        xform = self._publish_markdown(md, self.user)
        entity_list = EntityList.objects.get(name="trees_repeat")
        # Existing Entities to be updated
        first_entity = Entity.objects.create(
            entity_list=entity_list,
            json={"year_planted": "2014", "label": "1"},
            uuid="e02dc9a9-0451-419d-934d-6d5621e4c5d6",
        )
        second_entity = Entity.objects.create(
            entity_list=entity_list,
            json={"year_planted": "2014", "label": "2"},
            uuid="c14614e1-0bec-491c-b287-d2a4f7353ab9",
        )
        xml = (
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees" version="202607241130">'
            "<formhub><uuid>080c4868778a4c9fa20e71f6dc3ef285</uuid></formhub>"
            "<tree>"
            "<inspection>"
            "<tree_id>1</tree_id>"
            "<year_planted>2015</year_planted>"
            "<meta>"
            '<entity dataset="trees_repeat" update="1" '
            'id="e02dc9a9-0451-419d-934d-6d5621e4c5d6" baseVersion="1"/>'
            "</meta>"
            "</inspection>"
            "</tree>"
            "<tree>"
            "<inspection>"
            "<tree_id>2</tree_id>"
            "<year_planted>2016</year_planted>"
            "<meta>"
            '<entity dataset="trees_repeat" update="1" '
            'id="c14614e1-0bec-491c-b287-d2a4f7353ab9" baseVersion="1"/>'
            "</meta>"
            "</inspection>"
            "</tree>"
            "<meta>"
            "<instanceID>uuid:86d21baf-75a2-4907-be8d-84dbacae2ebd</instanceID>"
            "</meta>"
            "</data>"
        )
        instance = Instance.objects.create(xml=xml, user=self.user, xform=xform)

        create_or_update_entity_from_instance(instance)

        # No new Entities created
        self.assertEqual(Entity.objects.filter(entity_list=entity_list).count(), 2)

        registration_form = RegistrationForm.objects.get(xform=xform)

        # Each nested repeat instance updates its own Entity, leaving the label unchanged
        first_entity.refresh_from_db()
        first_json = {"year_planted": "2015", "label": "1"}
        self.assertDictEqual(first_entity.json, first_json)
        self.assertEqual(first_entity.history.count(), 1)

        first_history = first_entity.history.first()

        self.assertEqual(first_history.registration_form, registration_form)
        self.assertEqual(first_history.instance, instance)
        self.assertEqual(first_history.xml, instance.xml)
        self.assertDictEqual(first_history.json, first_json)
        self.assertEqual(first_history.form_version, xform.version)
        self.assertEqual(first_history.created_by, instance.user)
        self.assertEqual(first_history.mutation_type, EntityHistory.MutationType.UPDATE)

        second_entity.refresh_from_db()
        second_json = {"year_planted": "2016", "label": "2"}
        self.assertDictEqual(second_entity.json, second_json)
        self.assertEqual(second_entity.history.count(), 1)

        second_history = second_entity.history.first()

        self.assertEqual(second_history.registration_form, registration_form)
        self.assertEqual(second_history.instance, instance)
        self.assertEqual(second_history.xml, instance.xml)
        self.assertDictEqual(second_history.json, second_json)
        self.assertEqual(second_history.form_version, xform.version)
        self.assertEqual(second_history.created_by, instance.user)
        self.assertEqual(
            second_history.mutation_type, EntityHistory.MutationType.UPDATE
        )

    def test_entities_created_in_multi_lists(self):
        """A submission creates Entities in multiple EntityLists"""
        md = """
        | survey   |
        |          | type         | name                    | label            | calculation | save_to             |
        |          | text         | hhid                    | Household ID     |             | households#id       |
        |          | geopoint     | location                | Location         |             | households#geometry |
        |          | begin_repeat | household_member        | Household Member |             |                     |
        |          | text         | full_name               | Full name        |             |                     |
        |          | text         | phone_number            | Phone number     |             | members#phone       |
        |          | calculate    | member_hhid             |                  | ${hhid}     | members#hhid        |
        |          | end_repeat   |              |                  |             |                     |
        | settings |              |              |                  |             |                     |
        |          | form_title   | form_id                 | version          |             |                     |
        |          | Households   | households_registration | 2026072801       |             |                     |
        | entities |              |              |                  |             |                     |
        |          | list_name    | label        |                  |             |                     |
        |          | households   | ${hhid}      |                  |             |                     |
        |          | members      | ${full_name} |                  |             |                     |
        """
        xform = self._publish_markdown(md, self.user)
        households_entity_list = EntityList.objects.get(name="households")
        members_entity_list = EntityList.objects.get(name="members")
        xml = (
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="households_registration" '
            'version="2026072801">'
            "<formhub><uuid>c160aebf02644aee8f81bed71ce2e21c</uuid></formhub>"
            "<hhid>1</hhid>"
            "<location>-1.238173 36.66086 0 0</location>"
            "<household_member>"
            "<full_name>Maimuna Boza</full_name>"
            "<phone_number>0700000000</phone_number>"
            "<member_hhid>1</member_hhid>"
            "<meta>"
            '<entity dataset="members" create="1" '
            'id="fd31535f-1712-4805-b618-ca3cfec4d290">'
            "<label>Maimuna Boza</label>"
            "</entity>"
            "</meta>"
            "</household_member>"
            "<household_member>"
            "<full_name>Mtemi Bokono</full_name>"
            "<phone_number>0711111111</phone_number>"
            "<member_hhid>1</member_hhid>"
            "<meta>"
            '<entity dataset="members" create="1" '
            'id="8e160c1b-0c1e-4de5-899c-ebd5111d097c">'
            "<label>Mtemi Bokono</label>"
            "</entity>"
            "</meta>"
            "</household_member>"
            "<meta>"
            '<entity dataset="households" create="1" '
            'id="f82d80c7-6f82-4845-8040-0ebbf4f48c5a">'
            "<label>1</label>"
            "</entity>"
            "<instanceID>uuid:3e53e18c-bc7b-4433-8259-04bc20257980</instanceID>"
            "</meta>"
            "</data>"
        )
        instance = Instance.objects.create(xml=xml, user=self.user, xform=xform)

        self.assertEqual(
            Entity.objects.filter(entity_list=households_entity_list).count(), 0
        )
        self.assertEqual(
            Entity.objects.filter(entity_list=members_entity_list).count(), 0
        )

        create_or_update_entity_from_instance(instance)

        self.assertEqual(
            Entity.objects.filter(entity_list=households_entity_list).count(), 1
        )
        self.assertEqual(
            Entity.objects.filter(entity_list=members_entity_list).count(), 2
        )

        households_reg_form = RegistrationForm.objects.get(
            xform=xform, entity_list=households_entity_list
        )
        members_reg_form = RegistrationForm.objects.get(
            xform=xform, entity_list=members_entity_list
        )

        # Entity for the households list is created from the top-level fields
        household_entity = Entity.objects.get(
            uuid="f82d80c7-6f82-4845-8040-0ebbf4f48c5a"
        )
        household_json = {"id": "1", "geometry": "-1.238173 36.66086 0 0", "label": "1"}
        self.assertEqual(household_entity.entity_list, households_entity_list)
        self.assertDictEqual(household_entity.json, household_json)
        self.assertEqual(household_entity.history.count(), 1)

        household_history = household_entity.history.first()

        self.assertEqual(household_history.registration_form, households_reg_form)
        self.assertEqual(household_history.instance, instance)
        self.assertEqual(household_history.xml, instance.xml)
        self.assertDictEqual(household_history.json, household_json)
        self.assertEqual(household_history.form_version, xform.version)
        self.assertEqual(household_history.created_by, instance.user)
        self.assertEqual(
            household_history.mutation_type, EntityHistory.MutationType.CREATE
        )

        # Each repeat instance creates an Entity in the members list
        first_member = Entity.objects.get(uuid="fd31535f-1712-4805-b618-ca3cfec4d290")
        first_member_json = {
            "phone": "0700000000",
            "hhid": "1",
            "label": "Maimuna Boza",
        }
        self.assertEqual(first_member.entity_list, members_entity_list)
        self.assertDictEqual(first_member.json, first_member_json)
        self.assertEqual(first_member.history.count(), 1)

        first_member_history = first_member.history.first()

        self.assertEqual(first_member_history.registration_form, members_reg_form)
        self.assertEqual(first_member_history.instance, instance)
        self.assertEqual(first_member_history.xml, instance.xml)
        self.assertDictEqual(first_member_history.json, first_member_json)
        self.assertEqual(first_member_history.form_version, xform.version)
        self.assertEqual(first_member_history.created_by, instance.user)
        self.assertEqual(
            first_member_history.mutation_type, EntityHistory.MutationType.CREATE
        )

        second_member = Entity.objects.get(uuid="8e160c1b-0c1e-4de5-899c-ebd5111d097c")
        second_member_json = {
            "phone": "0711111111",
            "hhid": "1",
            "label": "Mtemi Bokono",
        }
        self.assertEqual(second_member.entity_list, members_entity_list)
        self.assertDictEqual(second_member.json, second_member_json)
        self.assertEqual(second_member.history.count(), 1)

        second_member_history = second_member.history.first()

        self.assertEqual(second_member_history.registration_form, members_reg_form)
        self.assertEqual(second_member_history.instance, instance)
        self.assertEqual(second_member_history.xml, instance.xml)
        self.assertDictEqual(second_member_history.json, second_member_json)
        self.assertEqual(second_member_history.form_version, xform.version)
        self.assertEqual(second_member_history.created_by, instance.user)
        self.assertEqual(
            second_member_history.mutation_type, EntityHistory.MutationType.CREATE
        )

    def test_entities_created_in_multi_lists_within_group(self):
        """A submission creates Entities in multiple EntityLists within a group"""
        md = """
        | survey   |
        |          | type        | name                    | label           | save_to             |
        |          | text        | hhid                    | Household ID    | households#id       |
        |          | geopoint    | location                | Location        | households#geometry |
        |          | begin_group | primary_contact         | Primary Contact |                     |
        |          | text        | full_name               | Full name       |                     |
        |          | text        | phone_number            | Phone number    | members#phone       |
        |          | end_group   |              |                  |                            |
        | settings |             |              |                  |                            |
        |          | form_title  | form_id                 | version          |                    |
        |          | Households  | households_registration | 2026072901       |                    |
        | entities |             |              |                  |                            |
        |          | list_name   | label        |                  |                            |
        |          | households  | ${hhid}      |                  |                            |
        |          | members     | ${full_name} |                  |                            |
        """
        xform = self._publish_markdown(md, self.user)
        households_entity_list = EntityList.objects.get(name="households")
        members_entity_list = EntityList.objects.get(name="members")
        xml = (
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="households_registration" '
            'version="2026072901">'
            "<formhub><uuid>c160aebf02644aee8f81bed71ce2e21c</uuid></formhub>"
            "<hhid>1</hhid>"
            "<location>-1.238173 36.66086 0 0</location>"
            "<primary_contact>"
            "<full_name>Maimuna Boza</full_name>"
            "<phone_number>0700000000</phone_number>"
            "<meta>"
            '<entity dataset="members" create="1" '
            'id="fd31535f-1712-4805-b618-ca3cfec4d290">'
            "<label>Maimuna Boza</label>"
            "</entity>"
            "</meta>"
            "</primary_contact>"
            "<meta>"
            '<entity dataset="households" create="1" '
            'id="f82d80c7-6f82-4845-8040-0ebbf4f48c5a">'
            "<label>1</label>"
            "</entity>"
            "<instanceID>uuid:3e53e18c-bc7b-4433-8259-04bc20257980</instanceID>"
            "</meta>"
            "</data>"
        )
        instance = Instance.objects.create(xml=xml, user=self.user, xform=xform)

        self.assertEqual(
            Entity.objects.filter(entity_list=households_entity_list).count(), 0
        )
        self.assertEqual(
            Entity.objects.filter(entity_list=members_entity_list).count(), 0
        )

        create_or_update_entity_from_instance(instance)

        self.assertEqual(
            Entity.objects.filter(entity_list=households_entity_list).count(), 1
        )
        self.assertEqual(
            Entity.objects.filter(entity_list=members_entity_list).count(), 1
        )

        households_reg_form = RegistrationForm.objects.get(
            xform=xform, entity_list=households_entity_list
        )
        members_reg_form = RegistrationForm.objects.get(
            xform=xform, entity_list=members_entity_list
        )

        # Entity for the households list is created from the top-level fields
        household_entity = Entity.objects.get(
            uuid="f82d80c7-6f82-4845-8040-0ebbf4f48c5a"
        )
        household_json = {"id": "1", "geometry": "-1.238173 36.66086 0 0", "label": "1"}
        self.assertEqual(household_entity.entity_list, households_entity_list)
        self.assertDictEqual(household_entity.json, household_json)
        self.assertEqual(household_entity.history.count(), 1)

        household_history = household_entity.history.first()

        self.assertEqual(household_history.registration_form, households_reg_form)
        self.assertEqual(household_history.instance, instance)
        self.assertEqual(household_history.xml, instance.xml)
        self.assertDictEqual(household_history.json, household_json)
        self.assertEqual(household_history.form_version, xform.version)
        self.assertEqual(household_history.created_by, instance.user)
        self.assertEqual(
            household_history.mutation_type, EntityHistory.MutationType.CREATE
        )

        # The group creates an Entity in the members list from its own fields
        member_entity = Entity.objects.get(uuid="fd31535f-1712-4805-b618-ca3cfec4d290")
        member_json = {"phone": "0700000000", "label": "Maimuna Boza"}
        self.assertEqual(member_entity.entity_list, members_entity_list)
        self.assertDictEqual(member_entity.json, member_json)
        self.assertEqual(member_entity.history.count(), 1)

        member_history = member_entity.history.first()

        self.assertEqual(member_history.registration_form, members_reg_form)
        self.assertEqual(member_history.instance, instance)
        self.assertEqual(member_history.xml, instance.xml)
        self.assertDictEqual(member_history.json, member_json)
        self.assertEqual(member_history.form_version, xform.version)
        self.assertEqual(member_history.created_by, instance.user)
        self.assertEqual(
            member_history.mutation_type, EntityHistory.MutationType.CREATE
        )

    def test_entities_updated_in_multi_lists(self):
        """A submission updates Entities in multiple EntityLists"""
        md = """
        | survey   |
        |          | type         | name                    | label            | calculation | save_to             |
        |          | text         | hhid                    | Household ID     |             | households#id       |
        |          | geopoint     | location                | Location         |             | households#geometry |
        |          | begin_repeat | household_member        | Household Member |             |                     |
        |          | text         | full_name               | Full name        |             |                     |
        |          | text         | phone_number            | Phone number     |             | members#phone       |
        |          | calculate    | member_hhid             |                  | ${hhid}     | members#hhid        |
        |          | end_repeat   |              |                  |             |                     |
        | settings |              |              |                  |             |                     |
        |          | form_title   | form_id                 | version          |             |                     |
        |          | Households   | households_registration | 2026072802       |             |                     |
        | entities |              |              |                  |             |                     |
        |          | list_name    | label        |                  |             |                     |
        |          | households   | ${hhid}      |                  |             |                     |
        |          | members      | ${full_name} |                  |             |                     |
        """
        xform = self._publish_markdown(md, self.user)
        households_entity_list = EntityList.objects.get(name="households")
        members_entity_list = EntityList.objects.get(name="members")
        # Existing Entities to be updated
        household_entity = Entity.objects.create(
            entity_list=households_entity_list,
            json={"id": "1", "geometry": "-1.238173 36.66086 0 0", "label": "1"},
            uuid="f82d80c7-6f82-4845-8040-0ebbf4f48c5a",
        )
        first_member = Entity.objects.create(
            entity_list=members_entity_list,
            json={"phone": "0700000000", "hhid": "1", "label": "Maimuna Boza"},
            uuid="fd31535f-1712-4805-b618-ca3cfec4d290",
        )
        second_member = Entity.objects.create(
            entity_list=members_entity_list,
            json={"phone": "0711111111", "hhid": "1", "label": "Mtemi Bokono"},
            uuid="8e160c1b-0c1e-4de5-899c-ebd5111d097c",
        )
        xml = (
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="households_registration" '
            'version="2026072802">'
            "<formhub><uuid>c160aebf02644aee8f81bed71ce2e21c</uuid></formhub>"
            "<hhid>1</hhid>"
            "<location>-1.298895 36.759096 0 0</location>"
            "<household_member>"
            "<full_name>Maimuna Boza</full_name>"
            "<phone_number>0733333333</phone_number>"
            "<member_hhid>1</member_hhid>"
            "<meta>"
            '<entity dataset="members" update="1" '
            'id="fd31535f-1712-4805-b618-ca3cfec4d290" baseVersion="1"/>'
            "</meta>"
            "</household_member>"
            "<household_member>"
            "<full_name>Mtemi Bokono</full_name>"
            "<phone_number>0744444444</phone_number>"
            "<member_hhid>1</member_hhid>"
            "<meta>"
            '<entity dataset="members" update="1" '
            'id="8e160c1b-0c1e-4de5-899c-ebd5111d097c" baseVersion="1"/>'
            "</meta>"
            "</household_member>"
            "<meta>"
            '<entity dataset="households" update="1" '
            'id="f82d80c7-6f82-4845-8040-0ebbf4f48c5a" baseVersion="1"/>'
            "<instanceID>uuid:3e53e18c-bc7b-4433-8259-04bc20257980</instanceID>"
            "</meta>"
            "</data>"
        )
        instance = Instance.objects.create(xml=xml, user=self.user, xform=xform)

        create_or_update_entity_from_instance(instance)

        # No new Entities created
        self.assertEqual(
            Entity.objects.filter(entity_list=households_entity_list).count(), 1
        )
        self.assertEqual(
            Entity.objects.filter(entity_list=members_entity_list).count(), 2
        )

        households_reg_form = RegistrationForm.objects.get(
            xform=xform, entity_list=households_entity_list
        )
        members_reg_form = RegistrationForm.objects.get(
            xform=xform, entity_list=members_entity_list
        )

        # Entity for the households list is updated from the top-level
        # fields, leaving the label unchanged
        household_entity.refresh_from_db()
        household_json = {
            "id": "1",
            "geometry": "-1.298895 36.759096 0 0",
            "label": "1",
        }
        self.assertDictEqual(household_entity.json, household_json)
        self.assertEqual(household_entity.history.count(), 1)

        household_history = household_entity.history.first()

        self.assertEqual(household_history.registration_form, households_reg_form)
        self.assertEqual(household_history.instance, instance)
        self.assertEqual(household_history.xml, instance.xml)
        self.assertDictEqual(household_history.json, household_json)
        self.assertEqual(household_history.form_version, xform.version)
        self.assertEqual(household_history.created_by, instance.user)
        self.assertEqual(
            household_history.mutation_type, EntityHistory.MutationType.UPDATE
        )

        # Each repeat instance updates its own Entity in the members list
        first_member.refresh_from_db()
        first_member_json = {
            "phone": "0733333333",
            "hhid": "1",
            "label": "Maimuna Boza",
        }
        self.assertDictEqual(first_member.json, first_member_json)
        self.assertEqual(first_member.history.count(), 1)

        first_member_history = first_member.history.first()

        self.assertEqual(first_member_history.registration_form, members_reg_form)
        self.assertEqual(first_member_history.instance, instance)
        self.assertEqual(first_member_history.xml, instance.xml)
        self.assertDictEqual(first_member_history.json, first_member_json)
        self.assertEqual(first_member_history.form_version, xform.version)
        self.assertEqual(first_member_history.created_by, instance.user)
        self.assertEqual(
            first_member_history.mutation_type, EntityHistory.MutationType.UPDATE
        )

        second_member.refresh_from_db()
        second_member_json = {
            "phone": "0744444444",
            "hhid": "1",
            "label": "Mtemi Bokono",
        }
        self.assertDictEqual(second_member.json, second_member_json)
        self.assertEqual(second_member.history.count(), 1)

        second_member_history = second_member.history.first()

        self.assertEqual(second_member_history.registration_form, members_reg_form)
        self.assertEqual(second_member_history.instance, instance)
        self.assertEqual(second_member_history.xml, instance.xml)
        self.assertDictEqual(second_member_history.json, second_member_json)
        self.assertEqual(second_member_history.form_version, xform.version)
        self.assertEqual(second_member_history.created_by, instance.user)
        self.assertEqual(
            second_member_history.mutation_type, EntityHistory.MutationType.UPDATE
        )

    def test_entities_updated_in_multi_lists_within_group(self):
        """A submission updates Entities in multiple EntityLists within a group"""
        md = """
        | survey   |
        |          | type        | name                    | label           | save_to             |
        |          | text        | hhid                    | Household ID    | households#id       |
        |          | geopoint    | location                | Location        | households#geometry |
        |          | begin_group | primary_contact         | Primary Contact |                     |
        |          | text        | full_name               | Full name       |                     |
        |          | text        | phone_number            | Phone number    | members#phone       |
        |          | end_group   |              |                  |                            |
        | settings |             |              |                  |                            |
        |          | form_title  | form_id                 | version          |                    |
        |          | Households  | households_registration | 2026072902       |                    |
        | entities |             |              |                  |                            |
        |          | list_name   | label        |                  |                            |
        |          | households  | ${hhid}      |                  |                            |
        |          | members     | ${full_name} |                  |                            |
        """
        xform = self._publish_markdown(md, self.user)
        households_entity_list = EntityList.objects.get(name="households")
        members_entity_list = EntityList.objects.get(name="members")
        # Existing Entities to be updated
        household_entity = Entity.objects.create(
            entity_list=households_entity_list,
            json={"id": "1", "geometry": "-1.238173 36.66086 0 0", "label": "1"},
            uuid="f82d80c7-6f82-4845-8040-0ebbf4f48c5a",
        )
        member_entity = Entity.objects.create(
            entity_list=members_entity_list,
            json={"phone": "0700000000", "label": "Maimuna Boza"},
            uuid="fd31535f-1712-4805-b618-ca3cfec4d290",
        )
        xml = (
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="households_registration" '
            'version="2026072902">'
            "<formhub><uuid>c160aebf02644aee8f81bed71ce2e21c</uuid></formhub>"
            "<hhid>1</hhid>"
            "<location>-1.298895 36.759096 0 0</location>"
            "<primary_contact>"
            "<full_name>Maimuna Boza</full_name>"
            "<phone_number>0733333333</phone_number>"
            "<meta>"
            '<entity dataset="members" update="1" '
            'id="fd31535f-1712-4805-b618-ca3cfec4d290" baseVersion="1"/>'
            "</meta>"
            "</primary_contact>"
            "<meta>"
            '<entity dataset="households" update="1" '
            'id="f82d80c7-6f82-4845-8040-0ebbf4f48c5a" baseVersion="1"/>'
            "<instanceID>uuid:3e53e18c-bc7b-4433-8259-04bc20257980</instanceID>"
            "</meta>"
            "</data>"
        )
        instance = Instance.objects.create(xml=xml, user=self.user, xform=xform)

        create_or_update_entity_from_instance(instance)

        # No new Entities created
        self.assertEqual(
            Entity.objects.filter(entity_list=households_entity_list).count(), 1
        )
        self.assertEqual(
            Entity.objects.filter(entity_list=members_entity_list).count(), 1
        )

        households_reg_form = RegistrationForm.objects.get(
            xform=xform, entity_list=households_entity_list
        )
        members_reg_form = RegistrationForm.objects.get(
            xform=xform, entity_list=members_entity_list
        )

        # Entity for the households list is updated from the top-level
        # fields, leaving the label unchanged
        household_entity.refresh_from_db()
        household_json = {
            "id": "1",
            "geometry": "-1.298895 36.759096 0 0",
            "label": "1",
        }
        self.assertDictEqual(household_entity.json, household_json)
        self.assertEqual(household_entity.history.count(), 1)

        household_history = household_entity.history.first()

        self.assertEqual(household_history.registration_form, households_reg_form)
        self.assertEqual(household_history.instance, instance)
        self.assertEqual(household_history.xml, instance.xml)
        self.assertDictEqual(household_history.json, household_json)
        self.assertEqual(household_history.form_version, xform.version)
        self.assertEqual(household_history.created_by, instance.user)
        self.assertEqual(
            household_history.mutation_type, EntityHistory.MutationType.UPDATE
        )

        # The group updates its own Entity in the members list, leaving the
        # label unchanged
        member_entity.refresh_from_db()
        member_json = {"phone": "0733333333", "label": "Maimuna Boza"}
        self.assertDictEqual(member_entity.json, member_json)
        self.assertEqual(member_entity.history.count(), 1)

        member_history = member_entity.history.first()

        self.assertEqual(member_history.registration_form, members_reg_form)
        self.assertEqual(member_history.instance, instance)
        self.assertEqual(member_history.xml, instance.xml)
        self.assertDictEqual(member_history.json, member_json)
        self.assertEqual(member_history.form_version, xform.version)
        self.assertEqual(member_history.created_by, instance.user)
        self.assertEqual(
            member_history.mutation_type, EntityHistory.MutationType.UPDATE
        )

    def test_entities_created_duplicate_field_in_repeat(self):
        """Entities get correct values when a field name recurs in a repeat"""
        md = """
        | survey   |
        |          | type         | name                    | label          | save_to         |
        |          | text         | code                    | Household code | households#code |
        |          | begin_repeat | household_member        | Member         |                 |
        |          | text         | code                    | Member code    | members#code    |
        |          | end_repeat   |              |                |                 |
        | settings |              |              |                |                 |
        |          | form_title   | form_id                 | version        |                 |
        |          | Households   | households_registration | 2026073101     |                 |
        | entities |              |              |                |                 |
        |          | list_name    | label        |                |                 |
        |          | households   | Household    |                |                 |
        |          | members      | Member       |                |                 |
        """
        xform = self._publish_markdown(md, self.user)
        households_entity_list = EntityList.objects.get(name="households")
        members_entity_list = EntityList.objects.get(name="members")
        xml = (
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="households_registration" '
            'version="2026073101">'
            "<formhub><uuid>c160aebf02644aee8f81bed71ce2e21c</uuid></formhub>"
            "<code>HH-1</code>"
            "<household_member>"
            "<code>MEM-9</code>"
            "<meta>"
            '<entity dataset="members" create="1" '
            'id="fd31535f-1712-4805-b618-ca3cfec4d290">'
            "<label>Member</label>"
            "</entity>"
            "</meta>"
            "</household_member>"
            "<meta>"
            '<entity dataset="households" create="1" '
            'id="f82d80c7-6f82-4845-8040-0ebbf4f48c5a">'
            "<label>Household</label>"
            "</entity>"
            "<instanceID>uuid:3e53e18c-bc7b-4433-8259-04bc20257980</instanceID>"
            "</meta>"
            "</data>"
        )
        instance = Instance.objects.create(xml=xml, user=self.user, xform=xform)

        create_or_update_entity_from_instance(instance)

        household_entity = Entity.objects.get(
            uuid="f82d80c7-6f82-4845-8040-0ebbf4f48c5a"
        )
        self.assertEqual(household_entity.entity_list, households_entity_list)
        self.assertDictEqual(
            household_entity.json, {"code": "HH-1", "label": "Household"}
        )

        member_entity = Entity.objects.get(uuid="fd31535f-1712-4805-b618-ca3cfec4d290")
        self.assertEqual(member_entity.entity_list, members_entity_list)
        self.assertDictEqual(member_entity.json, {"code": "MEM-9", "label": "Member"})

    def test_entities_created_duplicate_field_in_group(self):
        """Entities get correct values when a field name recurs in a group"""
        md = """
        | survey   |
        |          | type        | name                    | label           | save_to         |
        |          | text        | code                    | Household code  | households#code |
        |          | begin_group | primary_contact         | Primary Contact |                 |
        |          | text        | code                    | Contact code    | members#code    |
        |          | end_group   |              |                 |                 |
        | settings |             |              |                 |                 |
        |          | form_title  | form_id                 | version         |                 |
        |          | Households  | households_registration | 2026073102      |                 |
        | entities |             |              |                 |                 |
        |          | list_name   | label        |                 |                 |
        |          | households  | Household    |                 |                 |
        |          | members     | Member       |                 |                 |
        """
        xform = self._publish_markdown(md, self.user)
        households_entity_list = EntityList.objects.get(name="households")
        members_entity_list = EntityList.objects.get(name="members")
        xml = (
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="households_registration" '
            'version="2026073102">'
            "<formhub><uuid>c160aebf02644aee8f81bed71ce2e21c</uuid></formhub>"
            "<code>HH-1</code>"
            "<primary_contact>"
            "<code>MEM-9</code>"
            "<meta>"
            '<entity dataset="members" create="1" '
            'id="fd31535f-1712-4805-b618-ca3cfec4d290">'
            "<label>Member</label>"
            "</entity>"
            "</meta>"
            "</primary_contact>"
            "<meta>"
            '<entity dataset="households" create="1" '
            'id="f82d80c7-6f82-4845-8040-0ebbf4f48c5a">'
            "<label>Household</label>"
            "</entity>"
            "<instanceID>uuid:3e53e18c-bc7b-4433-8259-04bc20257981</instanceID>"
            "</meta>"
            "</data>"
        )
        instance = Instance.objects.create(xml=xml, user=self.user, xform=xform)

        create_or_update_entity_from_instance(instance)

        household_entity = Entity.objects.get(
            uuid="f82d80c7-6f82-4845-8040-0ebbf4f48c5a"
        )
        self.assertEqual(household_entity.entity_list, households_entity_list)
        self.assertDictEqual(
            household_entity.json, {"code": "HH-1", "label": "Household"}
        )

        member_entity = Entity.objects.get(uuid="fd31535f-1712-4805-b618-ca3cfec4d290")
        self.assertEqual(member_entity.entity_list, members_entity_list)
        self.assertDictEqual(member_entity.json, {"code": "MEM-9", "label": "Member"})

    def test_reg_form_inactive(self):
        """Entity is not created if RegistrationForm is inactive"""
        registration_form = RegistrationForm.objects.get(xform=self.xform)
        registration_form.is_active = False
        registration_form.save()

        create_or_update_entity_from_instance(self.instance)

        self.assertEqual(Entity.objects.count(), 0)

    def test_reg_form_not_found(self):
        """Entity is not created if RegistrationForm does not exist"""
        RegistrationForm.objects.filter(xform=self.xform).delete()

        create_or_update_entity_from_instance(self.instance)

        self.assertEqual(Entity.objects.count(), 0)

    def test_entity_list_not_found(self):
        """Entity is not created if EntityList not found"""
        entity_list = EntityList.objects.get(name="trees")
        entity_list.soft_delete()

        create_or_update_entity_from_instance(self.instance)

        self.assertEqual(Entity.objects.count(), 0)

    def test_mutations_atomic(self):
        """Entity mutations from a single Instance are applied atomically"""
        md = """
        | survey   |
        |          | type         | name         | label        | save_to      |
        |          | begin_repeat | tree         | Tree         |              |
        |          | barcode      | tree_id      | Tree ID      |              |
        |          | text         | year_planted | Year planted | year_planted |
        |          | end_repeat   |              |              |              |
        | settings |              |              |              |              |
        |          | form_title   | form_id      | version      |              |
        |          | Trees        | trees        | 202607241122 |              |
        | entities |              |              |              |              |
        |          | list_name    | label        |              |              |
        |          | trees_repeat | ${tree_id}   |              |              |
        """
        xform = self._publish_markdown(md, self.user)
        xml = (
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_repeats" version="202607241122">'
            "<formhub><uuid>080c4868778a4c9fa20e71f6dc3ef285</uuid></formhub>"
            "<tree>"
            "<tree_id>1</tree_id>"
            "<year_planted>2014</year_planted>"
            "<meta>"
            '<entity dataset="trees_repeat" create="1" '
            'id="e02dc9a9-0451-419d-934d-6d5621e4c5d6">'
            "<label>1</label>"
            "</entity>"
            "</meta>"
            "</tree>"
            "<tree>"
            "<tree_id>2</tree_id>"
            "<year_planted>2014</year_planted>"
            "<meta>"
            '<entity dataset="trees_repeat" create="1" id="invalid-uuid">'
            "<label>2</label>"
            "</entity>"
            "</meta>"
            "</tree>"
            "<meta>"
            "<instanceID>uuid:86d21baf-75a2-4907-be8d-84dbacae2ebd</instanceID>"
            "</meta>"
            "</data>"
        )
        instance = Instance.objects.create(xml=xml, user=self.user, xform=xform)

        with self.assertRaises(InstanceFormatError):
            create_or_update_entity_from_instance(instance)

        self.assertEqual(Entity.objects.count(), 0)
        self.assertFalse(EntityHistory.objects.exists())


class EntityListNumEntitiesBase(TestBase):
    def setUp(self):
        super().setUp()

        self.project = Project.objects.create(
            name="Entities", organization=self.user, created_by=self.user
        )
        self.entity_list = EntityList.objects.create(
            name="trees", project=self.project, num_entities=10
        )
        self.ids_key = "elist-num-entities-ids"
        self.lock_key = f"{self.ids_key}-lock"
        self.counter_key_prefix = "elist-num-entities-"
        self.counter_key = f"{self.counter_key_prefix}{self.entity_list.pk}"
        self.created_at_key = "elist-num-entities-ids-created-at"

    def tearDown(self) -> None:
        super().tearDown()

        cache.clear()


class IncEListNumEntitiesTestCase(EntityListNumEntitiesBase):
    """Tests for method `inc_elist_num_entities`"""

    def test_cache_locked(self):
        """Database counter is incremented if cache is locked"""
        cache.set(self.lock_key, "true")
        cache.set(self.counter_key, 3)
        adjust_elist_num_entities(self.entity_list, delta=1)
        self.entity_list.refresh_from_db()

        self.assertEqual(self.entity_list.num_entities, 11)
        # Cached counter should not be updated
        self.assertEqual(cache.get(self.counter_key), 3)

    @patch("django.utils.timezone.now")
    def test_cache_unlocked(self, mock_now):
        """Cache counter is incremented if cache is unlocked"""
        mocked_now = datetime(2024, 7, 26, 12, 45, 0, tzinfo=dtz.utc)
        mock_now.return_value = mocked_now

        self.assertIsNone(cache.get(self.counter_key))
        self.assertIsNone(cache.get(self.ids_key))
        self.assertIsNone(cache.get(self.created_at_key))

        adjust_elist_num_entities(self.entity_list, delta=1)

        self.assertEqual(cache.get(self.counter_key), 1)
        self.assertEqual(cache.get(self.ids_key), {self.entity_list.pk})
        self.assertEqual(cache.get(self.created_at_key), mocked_now)
        self.entity_list.refresh_from_db()
        # Database counter should not be updated
        self.assertEqual(self.entity_list.num_entities, 10)
        # New EntityList
        vaccine = EntityList.objects.create(name="vaccine", project=self.project)
        adjust_elist_num_entities(vaccine, delta=1)

        self.assertEqual(cache.get(f"{self.counter_key_prefix}{vaccine.pk}"), 1)
        self.assertEqual(cache.get(self.ids_key), {self.entity_list.pk, vaccine.pk})
        vaccine.refresh_from_db()
        self.assertEqual(vaccine.num_entities, 0)

        # Database counter incremented if cache inacessible
        with patch(
            "onadata.libs.utils.model_tools._increment_cached_counter"
        ) as mock_inc:
            with patch("onadata.libs.utils.model_tools.logger.exception") as mock_exc:
                mock_inc.side_effect = ConnectionError
                cache.set(self.counter_key, 3)
                adjust_elist_num_entities(self.entity_list, delta=1)
                self.entity_list.refresh_from_db()

                self.assertEqual(cache.get(self.counter_key), 3)
                self.assertEqual(self.entity_list.num_entities, 11)
                mock_exc.assert_called_once()

    @patch("django.utils.timezone.now")
    @patch.object(cache, "set")
    @patch.object(cache, "add")
    def test_cache_no_expire(self, mock_cache_add, mock_cache_set, mock_now):
        """Cached counter does not expire

        Clean up should be done periodically such as in a background task
        """
        mocked_now = datetime(2024, 7, 26, 12, 45, 0, tzinfo=dtz.utc)
        mock_now.return_value = mocked_now
        adjust_elist_num_entities(self.entity_list, delta=1)

        # Timeout should be `None`
        self.assertTrue(
            call(self.counter_key, 1, timeout=None) in mock_cache_add.call_args_list
        )
        self.assertTrue(
            call(self.created_at_key, mocked_now, timeout=None)
            in mock_cache_add.call_args_list
        )
        mock_cache_set.assert_called_once_with(
            self.ids_key, {self.entity_list.pk}, None
        )

    def test_time_cache_set_once(self):
        """The cached time of creation is set once"""
        now = timezone.now()
        cache.set(self.created_at_key, now)

        adjust_elist_num_entities(self.entity_list, delta=1)
        # Cache value is not overridden
        self.assertEqual(cache.get(self.created_at_key), now)

    @override_settings(COUNTER_COMMIT_FAILOVER_TIMEOUT=3)
    @patch("onadata.libs.utils.model_tools.report_exception")
    def test_failover(self, mock_report_exc):
        """Failover is executed if commit timeout threshold exceeded"""
        cache_created_at = timezone.now() - timedelta(minutes=10)
        cache.set(self.counter_key, 3)
        cache.set(self.created_at_key, cache_created_at)
        cache.set(self.ids_key, {self.entity_list.pk})

        adjust_elist_num_entities(self.entity_list, delta=1)
        self.entity_list.refresh_from_db()

        self.assertEqual(self.entity_list.num_entities, 14)
        self.assertIsNone(cache.get(self.counter_key))
        self.assertIsNone(cache.get(self.ids_key))
        self.assertIsNone(cache.get(self.created_at_key))
        subject = "Periodic task not running"
        task_name = "onadata.apps.logger.tasks.commit_cached_elist_num_entities_async"
        msg = (
            f"The failover has been executed because task {task_name} "
            "is not configured or has malfunctioned"
        )
        mock_report_exc.assert_called_once_with(subject, msg)
        self.assertEqual(cache.get("elist-failover-report-sent"), "sent")

    @override_settings(COUNTER_COMMIT_FAILOVER_TIMEOUT=3)
    @patch("onadata.libs.utils.model_tools.report_exception")
    def test_failover_report_cache_hit(self, mock_report_exc):
        """Report exception not sent if cache `elist-failover-report-sent` set"""
        cache.set("elist-failover-report-sent", "sent")
        cache_created_at = timezone.now() - timedelta(minutes=10)
        cache.set(self.counter_key, 3)
        cache.set(self.created_at_key, cache_created_at)
        cache.set(self.ids_key, {self.entity_list.pk})

        adjust_elist_num_entities(self.entity_list, delta=1)
        self.entity_list.refresh_from_db()

        self.assertEqual(self.entity_list.num_entities, 14)
        self.assertIsNone(cache.get(self.counter_key))
        self.assertIsNone(cache.get(self.ids_key))
        self.assertIsNone(cache.get(self.created_at_key))
        mock_report_exc.assert_not_called()


class DecEListNumEntitiesTestCase(EntityListNumEntitiesBase):
    """Tests for method `dec_elist_num_entities`"""

    def test_cache_locked(self):
        """Database counter is decremented if cache is locked"""
        counter_key = f"{self.counter_key_prefix}{self.entity_list.pk}"
        cache.set(self.lock_key, "true")
        cache.set(counter_key, 3)
        adjust_elist_num_entities(self.entity_list, delta=-1)
        self.entity_list.refresh_from_db()

        self.assertEqual(self.entity_list.num_entities, 9)
        # Cached counter should not be updated
        self.assertEqual(cache.get(counter_key), 3)

    def test_cache_unlocked(self):
        """Cache counter is decremented if cache is unlocked"""
        counter_key = f"{self.counter_key_prefix}{self.entity_list.pk}"
        cache.set(counter_key, 3)
        adjust_elist_num_entities(self.entity_list, delta=-1)

        self.assertEqual(cache.get(counter_key), 2)
        self.entity_list.refresh_from_db()
        # Database counter should not be updated
        self.assertEqual(self.entity_list.num_entities, 10)

        # Database counter is decremented if cache missing
        cache.delete(counter_key)
        adjust_elist_num_entities(self.entity_list, delta=-1)
        self.entity_list.refresh_from_db()
        self.assertEqual(self.entity_list.num_entities, 9)

        # Database counter is decremented if cache inaccesible
        with patch(
            "onadata.libs.utils.model_tools._decrement_cached_counter"
        ) as mock_dec:
            with patch("onadata.libs.utils.model_tools.logger.exception") as mock_exc:
                mock_dec.side_effect = ConnectionError
                cache.set(counter_key, 3)
                adjust_elist_num_entities(self.entity_list, delta=-1)
                self.entity_list.refresh_from_db()

                self.assertEqual(cache.get(counter_key), 3)
                self.assertEqual(self.entity_list.num_entities, 8)
                mock_exc.assert_called_once()


class CommitCachedEListNumEntitiesTestCase(EntityListNumEntitiesBase):
    """Tests for method `commit_cached_elist_num_entities`"""

    def test_counter_commited(self):
        """Cached counter is commited in the database"""
        cache.set(self.ids_key, {self.entity_list.pk})
        cache.set(self.counter_key, 3)
        cache.set(self.created_at_key, timezone.now())
        commit_cached_elist_num_entities()
        self.entity_list.refresh_from_db()

        self.assertEqual(self.entity_list.num_entities, 13)
        self.assertIsNone(cache.get(self.ids_key))
        self.assertIsNone(cache.get(self.counter_key))
        self.assertIsNone(cache.get(self.created_at_key))

    def test_cache_empty(self):
        """Empty cache is handled appropriately"""
        commit_cached_elist_num_entities()
        self.entity_list.refresh_from_db()
        self.assertEqual(self.entity_list.num_entities, 10)

    def test_lock_already_acquired(self):
        """Commit unsuccessful if lock is already acquired"""
        cache.set(self.lock_key, "true")
        cache.set(self.ids_key, {self.entity_list.pk})
        cache.set(self.counter_key, 3)
        cache.set(self.created_at_key, timezone.now())
        commit_cached_elist_num_entities()
        self.entity_list.refresh_from_db()

        self.assertEqual(self.entity_list.num_entities, 10)
        self.assertIsNotNone(cache.get(self.lock_key))
        self.assertIsNotNone(cache.get(self.ids_key))
        self.assertIsNotNone(cache.get(self.counter_key))
        self.assertIsNotNone(cache.get(self.created_at_key))


class ImportEntitiesFromCSVTestCase(TestBase):
    """Tests for method `import_entities_from_csv`"""

    def setUp(self):
        super().setUp()

        # Create a registration form which will create an EntityList with properties
        self._publish_registration_form(self.user)
        self.entity_list = EntityList.objects.get(name="trees", project=self.project)

    def _create_csv_file(self, content):
        """Helper to create a CSV file from content string"""
        return StringIO(content)

    def test_import_success(self):
        """Successfully imports entities from CSV with valid data"""
        csv_content = (
            "label,species,circumference_cm\n"
            "300cm purpleheart,purpleheart,300\n"
            "200cm mora,mora,200\n"
        )
        csv_file = self._create_csv_file(csv_content)

        for row_result in import_entities_from_csv(
            self.entity_list,
            csv_file,
            label_column="label",
            user=self.user,
            dry_run=False,
        ):
            for row_result.index in [2, 3]:
                self.assertEqual(row_result.status, "created")
                self.assertIsNotNone(row_result)

        entities = Entity.objects.filter(entity_list=self.entity_list).order_by("pk")

        self.assertEqual(entities.count(), 2)
        self.assertEqual(entities[0].json.get("label"), "300cm purpleheart")
        self.assertEqual(entities[0].json.get("species"), "purpleheart")
        self.assertEqual(entities[0].json.get("circumference_cm"), "300")
        self.assertEqual(entities[1].json.get("label"), "200cm mora")
        self.assertEqual(entities[1].json.get("species"), "mora")
        self.assertEqual(entities[1].json.get("circumference_cm"), "200")
        self.assertEqual(EntityHistory.objects.count(), 2)
        self.assertEqual(EntityHistory.objects.first().created_by, self.user)
        self.assertEqual(EntityHistory.objects.last().created_by, self.user)
        self.assertEqual(EntityHistory.objects.first().mutation_type, "create")
        self.assertEqual(EntityHistory.objects.last().mutation_type, "create")

    def test_dry_run(self):
        """Dry-run validates but does not create entities"""
        csv_content = (
            "label,species,circumference_cm\n300cm purpleheart,purpleheart,300\n"
        )
        csv_file = self._create_csv_file(csv_content)
        pre_count = Entity.objects.count()

        for row_result in import_entities_from_csv(
            self.entity_list,
            csv_file,
            label_column="label",
            user=self.user,
            dry_run=True,
        ):
            self.assertEqual(row_result.index, 2)
            self.assertEqual(row_result.status, "created")
            self.assertIsNone(row_result.error)

        post_count = Entity.objects.count()

        self.assertEqual(pre_count, post_count)

    def test_default_label_column(self):
        """Default label column is 'label' if not provided"""
        csv_content = (
            "label,species,circumference_cm\n300cm purpleheart,purpleheart,300\n"
        )
        csv_file = self._create_csv_file(csv_content)
        # Consume generator by casting into list
        list(
            import_entities_from_csv(
                self.entity_list,
                csv_file,
            )
        )

        self.assertEqual(Entity.objects.count(), 1)
        self.assertEqual(Entity.objects.first().json.get("label"), "300cm purpleheart")

    def test_default_uuid_column(self):
        """Default uuid column is 'uuid' if not provided"""
        csv_content = (
            "label,species,circumference_cm,uuid\n"
            "300cm purpleheart,purpleheart,300,dbee4c32-a922-451c-9df7-42f40bf78f48\n"
        )
        csv_file = self._create_csv_file(csv_content)
        # Consume generator by casting into list
        list(
            import_entities_from_csv(
                self.entity_list,
                csv_file,
            )
        )

        self.assertEqual(Entity.objects.count(), 1)
        self.assertEqual(
            str(Entity.objects.first().uuid), "dbee4c32-a922-451c-9df7-42f40bf78f48"
        )

    def test_pinned_caller_unpins_after_create_with_uuid(self):
        """A caller that pinned the thread can still unpin it after the import"""
        csv_file = self._create_csv_file(
            "label,species,circumference_cm,uuid\n"
            "300cm purpleheart,purpleheart,300,dbee4c32-a922-451c-9df7-42f40bf78f48\n"
        )
        unpin_this_thread()

        # Tests run this task inline, where it pins the thread itself
        with patch("onadata.apps.logger.tasks.adjust_elist_num_entities_async.delay"):
            with use_master:
                list(import_entities_from_csv(self.entity_list, csv_file))

        self.assertEqual(Entity.objects.count(), 1)
        self.assertFalse(this_thread_is_pinned())

    def test_default_user(self):
        """Default user is None if not provided"""
        csv_content = (
            "label,species,circumference_cm\n300cm purpleheart,purpleheart,300\n"
        )
        csv_file = self._create_csv_file(csv_content)
        # Consume generator by casting into list
        list(
            import_entities_from_csv(
                self.entity_list,
                csv_file,
            )
        )

        self.assertEqual(Entity.objects.count(), 1)
        entity = Entity.objects.first()
        self.assertIsNone(EntityHistory.objects.get(entity=entity).created_by)

    def test_missing_label_column(self):
        """Missing label column raises ValueError"""
        csv_content = "species,circumference_cm\npurpleheart,300\nmora,200\n"
        csv_file = self._create_csv_file(csv_content)

        with self.assertRaises(CSVImportError) as exc_info:
            list(import_entities_from_csv(self.entity_list, csv_file))

        self.assertEqual(str(exc_info.exception), "CSV must include a 'label' column.")

    def test_no_header_row(self):
        """A CSV without a header row is reported as missing the label column"""
        with self.assertRaises(CSVImportError) as exc_info:
            list(import_entities_from_csv(self.entity_list, self._create_csv_file("")))

        self.assertEqual(str(exc_info.exception), "CSV must include a 'label' column.")

    def test_custom_label_column(self):
        """Custom label column is used if provided"""
        csv_content = (
            "tree_name,species,circumference_cm\n300cm purpleheart,purpleheart,300\n"
        )
        csv_file = self._create_csv_file(csv_content)
        # Consume generator by casting into list
        list(
            import_entities_from_csv(
                self.entity_list,
                csv_file,
                label_column="tree_name",
            )
        )

        self.assertEqual(Entity.objects.count(), 1)
        self.assertEqual(Entity.objects.first().json.get("label"), "300cm purpleheart")

    def test_custom_uuid_column(self):
        """Custom uuid column is used if provided"""
        csv_content = (
            "label,species,circumference_cm,entity_id\n"
            "300cm purpleheart,purpleheart,300,dbee4c32-a922-451c-9df7-42f40bf78f48\n"
        )
        csv_file = self._create_csv_file(csv_content)
        # Consume generator by casting into list
        list(
            import_entities_from_csv(
                self.entity_list,
                csv_file,
                uuid_column="entity_id",
            )
        )

        self.assertEqual(Entity.objects.count(), 1)
        self.assertEqual(
            str(Entity.objects.first().uuid), "dbee4c32-a922-451c-9df7-42f40bf78f48"
        )

    def test_unknown_property_column_ignored(self):
        """Unknown property columns are ignored"""
        csv_content = (
            "label,species,circumference_cm,unknown_property\n"
            "300cm purpleheart,purpleheart,300,unknown\n"
        )
        csv_file = self._create_csv_file(csv_content)
        # Consume generator by casting into list
        list(
            import_entities_from_csv(
                self.entity_list,
                csv_file,
            )
        )

        self.assertEqual(Entity.objects.count(), 1)
        entity = Entity.objects.first()
        self.assertEqual(Entity.objects.first().json.get("label"), "300cm purpleheart")
        self.assertEqual(entity.json.get("species"), "purpleheart")
        self.assertEqual(entity.json.get("circumference_cm"), "300")
        self.assertNotIn("unknown_property", entity.json)

    def test_existing_entity_updated(self):
        """Existing entity is updated if uuid is provided"""
        self._simulate_existing_entity()
        csv_content = (
            "label,species,circumference_cm,uuid\n"
            f"450cm purpleheart,purpleheart,450,{self.entity.uuid}\n"
        )
        csv_file = self._create_csv_file(csv_content)

        for row_result in import_entities_from_csv(
            self.entity_list,
            csv_file,
        ):
            self.assertEqual(row_result.index, 2)
            self.assertEqual(row_result.status, "updated")
            self.assertIsNone(row_result.error)

        self.assertEqual(Entity.objects.count(), 1)
        self.entity.refresh_from_db()
        self.assertEqual(self.entity.json.get("label"), "450cm purpleheart")
        self.assertEqual(self.entity.json.get("species"), "purpleheart")
        self.assertEqual(self.entity.json.get("circumference_cm"), "450")
        self.assertEqual(self.entity.version, 2)

    def test_invalid_uuid(self):
        """A row with an invalid uuid fails, and the other rows still import"""
        for entity_uuid, error in (
            ("abc", "Must be a valid UUID."),
            ("886313e1-3b8a-5372-9b90-0c9aee199e5d", "Must be a version 4 UUID."),
        ):
            with self.subTest(uuid=entity_uuid):
                Entity.objects.all().delete()
                csv_file = self._create_csv_file(
                    "label,species,uuid\n"
                    f"300cm purpleheart,purpleheart,{entity_uuid}\n"
                    "200cm mora,mora,dbee4c32-a922-451c-9df7-42f40bf78f48\n"
                )
                row_results = list(import_entities_from_csv(self.entity_list, csv_file))

                self.assertEqual(
                    [(result.index, result.status) for result in row_results],
                    [(2, "error"), (3, "created")],
                )
                self.assertIn(error, row_results[0].error)
                self.assertEqual(Entity.objects.get().json["label"], "200cm mora")

    def test_existing_entity_uuid_not_v4(self):
        """A row updates an existing Entity whose uuid is not version 4"""
        entity = Entity.objects.create(
            entity_list=self.entity_list,
            uuid="886313e1-3b8a-5372-9b90-0c9aee199e5d",
            json={"label": "old"},
        )
        csv_file = self._create_csv_file(
            "label,species,uuid\nnew,mora,886313e1-3b8a-5372-9b90-0c9aee199e5d\n"
        )
        row_results = list(import_entities_from_csv(self.entity_list, csv_file))

        self.assertEqual([result.status for result in row_results], ["updated"])
        entity.refresh_from_db()
        self.assertEqual(entity.json["label"], "new")

    def test_entity_deleted_during_import(self):
        """A row whose Entity is deleted before it is saved reports why"""
        self._simulate_existing_entity()
        csv_file = self._create_csv_file(
            "label,species,circumference_cm,uuid\n"
            f"450cm purpleheart,purpleheart,450,{self.entity.uuid}\n"
        )
        is_valid = EntitySerializer.is_valid

        def delete_then_validate(serializer, *args, **kwargs):
            Entity.objects.filter(pk=self.entity.pk).update(deleted_at=timezone.now())
            return is_valid(serializer, *args, **kwargs)

        with patch.object(
            EntitySerializer,
            "is_valid",
            autospec=True,
            side_effect=delete_then_validate,
        ):
            row_results = list(import_entities_from_csv(self.entity_list, csv_file))

        self.assertEqual(len(row_results), 1)
        self.assertEqual(row_results[0].status, "error")
        self.assertEqual(row_results[0].error, "Entity not found.")

    @patch("onadata.libs.serializers.entity_serializer.EntitySerializer.is_valid")
    def test_errors(self, mock_is_valid):
        """Errors are recorded for invalid rows"""
        mock_is_valid.side_effect = Exception("Invalid data")
        csv_content = (
            "label,species,circumference_cm\n"
            "300cm purpleheart,purpleheart,300\n"
            "200cm mora,mora,200\n"
        )
        csv_file = self._create_csv_file(csv_content)

        for row_result in import_entities_from_csv(
            self.entity_list,
            csv_file,
        ):
            if row_result.index in [2, 3]:
                self.assertEqual(row_result.status, "error")
                self.assertEqual(row_result.error, "Invalid data")

    def test_properties_required_for_create(self):
        """At least one property must be provided for create."""
        csv_content = "label\n300cm\n"
        csv_file = self._create_csv_file(csv_content)

        for row_result in import_entities_from_csv(
            self.entity_list,
            csv_file,
        ):
            if row_result.index in [2]:
                self.assertEqual(row_result.status, "error")
                self.assertEqual(
                    row_result.error,
                    "At least 1 property is required to create Entity",
                )

    def test_delimiters(self):
        """Semicolon, tab and pipe delimited files are imported"""
        for delimiter in (";", "\t", "|"):
            with self.subTest(delimiter=delimiter):
                self.entity_list.entities.all().delete()
                rows = (("label", "species"), ("Oak, old", "oak"))
                content = "\n".join(delimiter.join(row) for row in rows)

                results = list(
                    import_entities_from_csv(
                        self.entity_list, self._create_csv_file(content)
                    )
                )

                self.assertEqual([result.status for result in results], ["created"])
                self.assertEqual(
                    self.entity_list.entities.get().json,
                    {"label": "Oak, old", "species": "oak"},
                )

    def test_header_contains_other_delimiter(self):
        """A file is imported when a header contains another delimiter"""
        for content in (
            "label,species,notes;'foo';bar\nOak,oak,x\n",
            "label;species;height (m, cm)\nOak;oak;3\n",
            "label\tspecies\theight (m, cm)\nOak\toak\t3\n",
            "label|species|height (m, cm)\nOak|oak|3\n",
            "Tree Name;species;height (m, cm)\nOak;oak;3\n",
        ):
            with self.subTest(content=content):
                self.entity_list.entities.all().delete()
                label_column = "tree name" if "Tree Name" in content else "label"

                results = list(
                    import_entities_from_csv(
                        self.entity_list,
                        self._create_csv_file(content),
                        label_column=label_column,
                    )
                )

                self.assertEqual([result.status for result in results], ["created"])
                self.assertEqual(
                    self.entity_list.entities.get().json,
                    {"label": "Oak", "species": "oak"},
                )

    def test_empty_extra_cells_ignored(self):
        """Empty cells beyond the header are ignored"""
        csv_file = self._create_csv_file("label,species\na,oak\nb,elm,, \nc,fir\n")

        results = list(import_entities_from_csv(self.entity_list, csv_file))

        self.assertEqual(
            [(result.index, result.status) for result in results],
            [(2, "created"), (3, "created"), (4, "created")],
        )

    def test_missing_cells_ignored(self):
        """Cells missing from the end of a row are treated as empty"""
        self.entity_list.props.get_or_create(name="species")
        self.entity_list.props.get_or_create(name="circumference_cm")
        entity = self.entity_list.entities.create(
            json={"label": "Old", "species": "pine", "circumference_cm": "10"}
        )
        csv_file = self._create_csv_file(
            "uuid,label,species,circumference_cm\n"
            f"{entity.uuid},New,oak\n"
            ",Elm,elm\n"
        )

        results = list(import_entities_from_csv(self.entity_list, csv_file))

        self.assertEqual(
            [(result.status, result.error) for result in results],
            [("updated", None), ("created", None)],
        )
        entity.refresh_from_db()
        self.assertEqual(
            entity.json, {"label": "New", "species": "oak", "circumference_cm": "10"}
        )
        self.assertEqual(
            self.entity_list.entities.exclude(pk=entity.pk).get().json,
            {"label": "Elm", "species": "elm"},
        )

    def test_extra_cells_with_values(self):
        """A row with values beyond the header fails and the others are imported"""
        csv_file = self._create_csv_file("label,species\na,oak\nb,elm,x\nc,fir\n")

        results = list(import_entities_from_csv(self.entity_list, csv_file))

        self.assertEqual(
            [(result.index, result.status) for result in results],
            [(2, "created"), (3, "error"), (4, "created")],
        )
        self.assertEqual(results[1].error, "Row has more values than the header.")
        self.assertEqual(
            list(
                self.entity_list.entities.order_by("pk").values_list(
                    "json__label", flat=True
                )
            ),
            ["a", "c"],
        )

    def test_dataset_must_have_properties(self):
        """Entity List must have properties defined prior to import."""
        entity_list = EntityList.objects.create(name="hospitals", project=self.project)
        csv_content = "label,county\nMakini,Nairobi\n"
        csv_file = self._create_csv_file(csv_content)

        with self.assertRaises(CSVImportError) as exc_info:
            list(import_entities_from_csv(entity_list, csv_file))

        self.assertEqual(
            str(exc_info.exception), "EntityList has no properties defined."
        )

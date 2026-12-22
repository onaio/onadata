"""Tests for module onadata.apps.logger.models.entity"""

import uuid
from datetime import datetime
from datetime import timezone as tz
from unittest.mock import patch

from django.db import connection
from django.db.utils import IntegrityError
from django.utils import timezone

from onadata.apps.logger.models import (
    Entity,
    EntityHistory,
    EntityList,
    Instance,
    SurveyType,
)
from onadata.apps.main.tests.test_base import TestBase
from onadata.libs.test_utils.lagging_replica import lagging_replica
from onadata.libs.utils.user_auth import get_user_default_project


class EntityTestCase(TestBase):
    """Tests for model Entity"""

    def setUp(self):
        super().setUp()

        self.mocked_now = datetime(2023, 11, 8, 13, 17, 0, tzinfo=tz.utc)
        self.project = get_user_default_project(self.user)
        self.entity_list = EntityList.objects.create(name="trees", project=self.project)

    @patch("django.utils.timezone.now")
    def test_creation(self, mock_now):
        """We can create an Entity"""
        mock_now.return_value = self.mocked_now
        entity_json = {
            "geometry": "-1.286905 36.772845 0 0",
            "circumference_cm": 300,
            "label": "300cm purpleheart",
        }
        entity_uuid = "dbee4c32-a922-451c-9df7-42f40bf78f48"
        entity = Entity.objects.create(
            entity_list=self.entity_list,
            json=entity_json,
            uuid=entity_uuid,
        )
        self.assertEqual(entity.entity_list, self.entity_list)
        self.assertEqual(entity.json, entity_json)
        self.assertEqual(entity.uuid, entity_uuid)
        self.assertEqual(f"{entity}", f"{entity.pk}|{self.entity_list}")
        self.assertEqual(entity.date_created, self.mocked_now)

    def test_optional_fields(self):
        """Defaults for optional fields are correct"""
        entity = Entity.objects.create(entity_list=self.entity_list)
        self.assertIsNone(entity.deleted_at)
        self.assertIsNone(entity.deleted_by)
        self.assertEqual(entity.json, {})
        self.assertIsInstance(entity.uuid, uuid.UUID)
        self.assertEqual(entity.version, 1)

    @patch("django.utils.timezone.now")
    def test_soft_delete(self, mock_now):
        """Soft delete works"""
        mock_now.return_value = self.mocked_now

        entity = Entity.objects.create(entity_list=self.entity_list)

        self.assertIsNone(entity.deleted_at)
        self.assertIsNone(entity.deleted_by)

        entity.soft_delete(self.user)

        self.assertEqual(entity.deleted_at, self.mocked_now)
        self.assertEqual(entity.deleted_by, self.user)

    def test_soft_delete_already_deleted(self):
        """Soft deleting an already-deleted Entity is a no-op"""
        deleted_at = timezone.now()
        entity = Entity.objects.create(
            entity_list=self.entity_list, deleted_at=deleted_at
        )
        entity.soft_delete(self.user)
        entity.refresh_from_db()
        # deleted_at should remain unchanged
        self.assertEqual(entity.deleted_at, deleted_at)

    def test_soft_delete_stale_copy_keeps_first_delete(self):
        """Soft deleting an outdated copy keeps the delete already stored"""
        entity = Entity.objects.create(entity_list=self.entity_list)
        stale_entity = Entity.objects.get(pk=entity.pk)
        entity.soft_delete(self.user)
        deleted_at = Entity.objects.get(pk=entity.pk).deleted_at

        stale_entity.soft_delete()

        entity.refresh_from_db()
        self.assertEqual(entity.deleted_at, deleted_at)
        self.assertEqual(entity.deleted_by, self.user)

    def test_soft_delete_stale_copy_with_lagging_replica(self):
        """Soft deleting an outdated copy updates it despite a lagging replica"""
        entity = Entity.objects.create(entity_list=self.entity_list)
        stale_entity = Entity.objects.get(pk=entity.pk)

        with lagging_replica():
            entity.soft_delete(self.user)
            stale_entity.soft_delete()

        self.assertEqual(stale_entity.deleted_at, entity.deleted_at)
        self.assertEqual(stale_entity.deleted_by, self.user)

    def test_soft_delete_deleted_by_optional(self):
        """deleted_by is optional when soft deleting"""
        entity = Entity.objects.create(entity_list=self.entity_list)
        entity.soft_delete()
        entity.refresh_from_db()

        self.assertIsNotNone(entity.deleted_at)
        self.assertIsNone(entity.deleted_by)

    def test_soft_delete_updates_last_entity_update_time(self):
        """Soft deleting updates EntityList last_entity_update_time"""
        entity = Entity.objects.create(entity_list=self.entity_list)
        self.entity_list.refresh_from_db()
        old_last_entity_update_time = self.entity_list.last_entity_update_time

        entity.soft_delete(self.user)
        self.entity_list.refresh_from_db()
        new_last_entity_update_time = self.entity_list.last_entity_update_time

        self.assertTrue(old_last_entity_update_time < new_last_entity_update_time)

    @patch("onadata.apps.logger.tasks.adjust_elist_num_entities_async.delay")
    def test_soft_delete_updates_elist_count(self, mock_adjust):
        """Soft deleting decrements EntityList num_entities"""
        entity = Entity.objects.create(entity_list=self.entity_list)
        # Clear the +1 call recorded during create so we can assert only
        # the -1 call from the soft delete
        mock_adjust.reset_mock()

        entity.soft_delete(self.user)

        mock_adjust.assert_called_once_with(self.entity_list.pk, delta=-1)

    def test_hard_delete_updates_last_entity_update_time(self):
        """Hard deleting updates EntityList last_entity_update_time"""
        entity = Entity.objects.create(entity_list=self.entity_list)
        self.entity_list.refresh_from_db()
        old_last_entity_update_time = self.entity_list.last_entity_update_time

        entity.delete()
        self.entity_list.refresh_from_db()
        new_last_entity_update_time = self.entity_list.last_entity_update_time

        self.assertTrue(old_last_entity_update_time < new_last_entity_update_time)

    @patch("onadata.apps.logger.tasks.adjust_elist_num_entities_async.delay")
    def test_hard_delete_updates_elist_count(self, mock_adjust):
        """Hard deleting decrements EntityList num_entities"""
        entity = Entity.objects.create(entity_list=self.entity_list)
        # Clear the +1 call recorded during create so we can assert only
        # the -1 call from the hard delete
        mock_adjust.reset_mock()

        entity.delete()

        mock_adjust.assert_called_once_with(self.entity_list.pk, delta=-1)

    def test_version_set_by_database_when_omitted(self):
        """Inserts that leave out the version, as older code does, get version 1"""
        with connection.cursor() as cursor:
            cursor.execute(
                "INSERT INTO logger_entity"
                " (entity_list_id, json, uuid, date_created, date_modified)"
                " VALUES (%s, '{}', %s, now(), now()) RETURNING id",
                [self.entity_list.pk, str(uuid.uuid4())],
            )
            entity_pk = cursor.fetchone()[0]
            cursor.execute(
                "INSERT INTO logger_entityhistory"
                " (entity_id, json, mutation_type, date_created, date_modified)"
                " VALUES (%s, '{}', 'create', now(), now()) RETURNING id",
                [entity_pk],
            )
            history_pk = cursor.fetchone()[0]

        self.assertEqual(Entity.objects.get(pk=entity_pk).version, 1)
        self.assertEqual(EntityHistory.objects.get(pk=history_pk).version, 1)

    def test_entity_list_uuid_unique(self):
        """`entity_list` and `uuid` are unique together"""
        entity_uuid = "dbee4c32-a922-451c-9df7-42f40bf78f48"
        Entity.objects.create(
            entity_list=self.entity_list,
            uuid=entity_uuid,
        )

        with self.assertRaises(IntegrityError):
            Entity.objects.create(
                entity_list=self.entity_list,
                uuid=entity_uuid,
            )


class EntityHistoryTestCase(TestBase):
    """Tests for model EntityHistory"""

    def setUp(self):
        super().setUp()
        self.mocked_now = datetime(2023, 11, 8, 13, 17, 0, tzinfo=tz.utc)
        self.xform = self._publish_registration_form(self.user)
        self.entity_list = EntityList.objects.first()
        self.entity = Entity.objects.create(entity_list=self.entity_list)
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

    @patch("django.utils.timezone.now")
    def test_creation(self, mock_now):
        """We can create an EntityHistory"""
        mock_now.return_value = self.mocked_now
        registration_form = self.xform.registration_forms.first()
        entity_json = {
            "species": "purpleheart",
            "geometry": "-1.286905 36.772845 0 0",
            "circumference_cm": 300,
            "label": "300cm purpleheart",
        }
        survey_type = SurveyType.objects.create(slug="slug-foo")
        instance = Instance(xform=self.xform, xml=self.xml, survey_type=survey_type)
        # We use bulk_create to avoid calling create_entity signal
        Instance.objects.bulk_create([instance])
        instance = Instance.objects.first()
        history = EntityHistory.objects.create(
            entity=self.entity,
            registration_form=registration_form,
            instance=instance,
            xml=self.xml,
            json=entity_json,
            form_version=self.xform.version,
            created_by=self.user,
            mutation_type="create",
        )
        self.assertEqual(history.entity, self.entity)
        self.assertEqual(history.registration_form, registration_form)
        self.assertEqual(history.instance, instance)
        self.assertEqual(history.xml, self.xml)
        self.assertEqual(history.form_version, self.xform.version)
        self.assertEqual(history.created_by, self.user)
        self.assertEqual(history.date_created, self.mocked_now)
        self.assertEqual(history.mutation_type, "create")

    def test_optional_fields(self):
        """Default for optional fields are correct"""
        history = EntityHistory.objects.create(entity=self.entity)
        self.assertEqual(history.entity, self.entity)
        self.assertIsNone(history.registration_form)
        self.assertIsNone(history.instance)
        self.assertIsNone(history.xml)
        self.assertIsNone(history.form_version)
        self.assertIsNone(history.created_by)
        self.assertEqual(history.mutation_type, "create")
        self.assertEqual(history.version, 1)

"""Tests for backfill_entity_versions management command"""

from io import StringIO

from django.core.management import call_command

from onadata.apps.logger.models import Entity, EntityHistory, EntityList
from onadata.apps.main.tests.test_base import TestBase
from onadata.libs.test_utils.lagging_replica import lagging_replica
from onadata.libs.utils.user_auth import get_user_default_project


class BackfillEntityVersionsTestCase(TestBase):
    """Tests for backfill_entity_versions management command"""

    def setUp(self):
        super().setUp()

        project = get_user_default_project(self.user)
        self.entity_list = EntityList.objects.create(name="trees", project=project)

    def _create_entity(self, history_count):
        """Create an Entity with `history_count` history records at version 1"""
        entity = Entity.objects.create(entity_list=self.entity_list)

        for _ in range(history_count):
            entity.history.create(json={}, version=1)

        return entity

    def _history_versions(self, entity):
        return list(entity.history.order_by("pk").values_list("version", flat=True))

    def test_versions_set_from_history(self):
        """Each Entity's history is numbered and its version is the count"""
        entities = [self._create_entity(count) for count in (0, 1, 2, 3)]
        out = StringIO()

        call_command("backfill_entity_versions", stdout=out)

        for entity, expected_version, expected_history in zip(
            entities, (1, 1, 2, 3), ([], [1], [1, 2], [1, 2, 3])
        ):
            entity.refresh_from_db()
            self.assertEqual(entity.version, expected_version)
            self.assertEqual(self._history_versions(entity), expected_history)

        self.assertIn("Updated 2 entities", out.getvalue())

    def test_rerun_repairs_writes_made_after_first_run(self):
        """A history record written at version 1 after a run is repaired by the next"""
        entity = self._create_entity(3)
        call_command("backfill_entity_versions", stdout=StringIO())
        entity.history.create(json={}, version=1)
        out = StringIO()

        call_command("backfill_entity_versions", stdout=out)

        entity.refresh_from_db()
        self.assertEqual(entity.version, 4)
        self.assertEqual(self._history_versions(entity), [1, 2, 3, 4])
        self.assertIn("Updated 1 entities", out.getvalue())

    def test_entities_already_numbered_skipped(self):
        """Entities whose versions match their history are left alone"""
        entity = Entity.objects.create(entity_list=self.entity_list, version=2)
        entity.history.create(json={}, version=1)
        entity.history.create(json={}, version=2)
        out = StringIO()

        call_command("backfill_entity_versions", stdout=out)

        self.assertIn("Updated 0 entities", out.getvalue())

    def test_lagging_replica(self):
        """History the replica hasn't replayed yet is counted"""
        entity = self._create_entity(2)

        with lagging_replica():
            entity.history.create(json={}, version=1)
            call_command("backfill_entity_versions", stdout=StringIO())

        entity.refresh_from_db()
        self.assertEqual(entity.version, 3)
        self.assertEqual(self._history_versions(entity), [1, 2, 3])
        self.assertEqual(EntityHistory.objects.filter(entity=entity).count(), 3)

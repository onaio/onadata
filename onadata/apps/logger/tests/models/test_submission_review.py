"""
Submission Review Model Tests Module
"""

from __future__ import unicode_literals

from django.utils import timezone


from onadata.apps.logger.models import Entity, Instance, Note, SubmissionReview
from onadata.apps.main.models.meta_data import MetaData
from onadata.apps.main.tests.test_base import TestBase

from onadata.libs.utils.user_auth import get_user_default_project


class TestSubmissionReview(TestBase):
    """
    TestSubmissionReview Class
    """

    def test_note_text_property_method(self):
        """
        Test :
            - note_text property
            - get_note_text method
        """
        self._publish_transportation_form_and_submit_instance()
        instance = Instance.objects.first()
        note = Note(
            instance=instance,
            note="Hey there",
            instance_field="",
        )

        submission_review = SubmissionReview(instance=instance)

        # Returns None if Submission_Review has no note_text
        self.assertIsNone(submission_review.get_note_text())
        self.assertIsNone(submission_review.note_text)

        submission_review = SubmissionReview(instance=instance, note=note)

        # Returns correct note text when note is present
        self.assertEqual(note.note, submission_review.get_note_text())
        self.assertEqual(note.note, submission_review.note_text)

    def test_set_deleted(self):
        """
        Test :
            - set_deleted method
        """
        self._publish_transportation_form_and_submit_instance()
        instance = Instance.objects.first()
        submission_review = SubmissionReview(instance=instance)

        time = timezone.now()

        submission_review.set_deleted(deleted_at=time)

        self.assertEqual(time, submission_review.deleted_at)
        self.assertEqual(None, submission_review.deleted_by)

    def test_entity_created(self):
        """Entity is created for when submission is approved"""
        self.project = get_user_default_project(self.user)
        xform = self._publish_registration_form(self.user)
        MetaData.submission_review(xform, "true")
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
            "<instanceID>uuid:9d3f042e-cfec-4d2a-8b5b-212e3b04802b</instanceID>"
            "<instanceName>300cm purpleheart</instanceName>"
            '<entity create="1" dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48">'
            "<label>300cm purpleheart</label>"
            "</entity>"
            "</meta>"
            "</data>"
        )
        instance = Instance.objects.create(xml=xml, user=self.user, xform=xform)

        self.assertEqual(Entity.objects.count(), 0)

        SubmissionReview.objects.create(
            instance=instance, status=SubmissionReview.APPROVED
        )

        self.assertEqual(Entity.objects.count(), 1)

    def test_entity_created_approved_only(self):
        """Entity is only created if status is Approved"""
        self.project = get_user_default_project(self.user)
        xform = self._publish_registration_form(self.user)
        MetaData.submission_review(xform, "true")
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
            "<instanceID>uuid:9d3f042e-cfec-4d2a-8b5b-212e3b04802b</instanceID>"
            "<instanceName>300cm purpleheart</instanceName>"
            '<entity create="1" dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48">'
            "<label>300cm purpleheart</label>"
            "</entity>"
            "</meta>"
            "</data>"
        )
        instance = Instance.objects.create(xml=xml, user=self.user, xform=xform)
        SubmissionReview.objects.create(
            instance=instance, status=SubmissionReview.REJECTED
        )

        self.assertEqual(Entity.objects.count(), 0)

        SubmissionReview.objects.create(
            instance=instance, status=SubmissionReview.PENDING
        )

        self.assertEqual(Entity.objects.count(), 0)

    def test_entity_created_approved_edit(self):
        """Entity created when submission review changes to Approved"""
        self.project = get_user_default_project(self.user)
        xform = self._publish_registration_form(self.user)
        MetaData.submission_review(xform, "true")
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
            "<instanceID>uuid:9d3f042e-cfec-4d2a-8b5b-212e3b04802b</instanceID>"
            "<instanceName>300cm purpleheart</instanceName>"
            '<entity create="1" dataset="trees" id="dbee4c32-a922-451c-9df7-42f40bf78f48">'
            "<label>300cm purpleheart</label>"
            "</entity>"
            "</meta>"
            "</data>"
        )
        instance = Instance.objects.create(xml=xml, user=self.user, xform=xform)
        review = SubmissionReview.objects.create(
            instance=instance, status=SubmissionReview.REJECTED
        )

        self.assertEqual(Entity.objects.count(), 0)

        review.status = SubmissionReview.APPROVED
        review.save()

        self.assertEqual(Entity.objects.count(), 1)

    def test_rejecting_keeps_entity_update(self):
        """Rejecting a submission keeps the Entity update it already applied"""
        self._simulate_existing_entity()
        xform = self._publish_entity_update_form(self.user)
        MetaData.submission_review(xform, "true")
        instance = self._create_entity_update_instance(
            xform, 30, "2024-05-28", "45d27780-48fd-4035-8655-9332649385bd"
        )

        SubmissionReview.objects.create(
            instance=instance, status=SubmissionReview.REJECTED
        )

        self.entity.refresh_from_db()
        self.assertEqual(self.entity.json["circumference_cm"], 30)
        self.assertEqual(self.entity.history.count(), 1)

    def test_approving_does_not_overwrite_newer_update(self):
        """Approving an older submission keeps a newer Entity update"""
        self._simulate_existing_entity()
        xform = self._publish_entity_update_form(self.user)
        MetaData.submission_review(xform, "true")
        older_instance = self._create_entity_update_instance(
            xform, 30, "2024-05-28", "45d27780-48fd-4035-8655-9332649385bd"
        )
        self._create_entity_update_instance(
            xform, 32, "2024-06-19", "fa6bcdce-e344-4dbd-9227-0f1cbdddb09c"
        )

        SubmissionReview.objects.create(
            instance=older_instance, status=SubmissionReview.APPROVED
        )

        self.entity.refresh_from_db()
        self.assertEqual(self.entity.json["circumference_cm"], 32)
        self.assertEqual(self.entity.history.count(), 2)

    def test_approving_does_not_repeat_entity_update(self):
        """Approving a submission does not apply its update again"""
        self._simulate_existing_entity()
        xform = self._publish_entity_update_form(self.user)
        MetaData.submission_review(xform, "true")
        instance = self._create_entity_update_instance(
            xform, 30, "2024-05-28", "45d27780-48fd-4035-8655-9332649385bd"
        )

        self.entity.refresh_from_db()
        self.assertEqual(self.entity.json["circumference_cm"], 30)
        self.assertEqual(self.entity.history.count(), 1)

        SubmissionReview.objects.create(
            instance=instance, status=SubmissionReview.APPROVED
        )

        self.entity.refresh_from_db()
        self.assertEqual(self.entity.json["circumference_cm"], 30)
        self.assertEqual(self.entity.history.count(), 1)

    def test_approving_deleted_submission(self):
        """Approving a submission deleted after it was loaded keeps it deleted"""
        xform = self._publish_entity_update_form(self.user)
        MetaData.submission_review(xform, "true")
        instance = self._create_entity_update_instance(
            xform, 30, "2024-05-28", "45d27780-48fd-4035-8655-9332649385bd"
        )
        self._simulate_existing_entity()
        Instance.objects.filter(pk=instance.pk).update(deleted_at=timezone.now())

        SubmissionReview.objects.create(
            instance=instance, status=SubmissionReview.APPROVED
        )

        self.assertIsNotNone(Instance.objects.get(pk=instance.pk).deleted_at)
        self.entity.refresh_from_db()
        self.assertEqual(self.entity.json["circumference_cm"], 300)
        self.assertEqual(self.entity.history.count(), 0)

    def test_deleting_approval(self):
        """Deleting an approval does not update the Entity"""
        xform = self._publish_entity_update_form(self.user)
        MetaData.submission_review(xform, "true")
        instance = self._create_entity_update_instance(
            xform, 30, "2024-05-28", "45d27780-48fd-4035-8655-9332649385bd"
        )
        review = SubmissionReview.objects.create(
            instance=instance, status=SubmissionReview.APPROVED
        )
        self._simulate_existing_entity()

        review.set_deleted()

        self.entity.refresh_from_db()
        self.assertEqual(self.entity.json["circumference_cm"], 300)
        self.assertEqual(self.entity.history.count(), 0)

    def test_editing_after_deleting_approval(self):
        """Editing a submission whose approval was deleted does not update the Entity"""
        self._simulate_existing_entity()
        xform = self._publish_entity_update_form(self.user)
        MetaData.submission_review(xform, "true")
        instance = self._create_entity_update_instance(
            xform, 30, "2024-05-28", "45d27780-48fd-4035-8655-9332649385bd"
        )
        review = SubmissionReview.objects.create(
            instance=instance, status=SubmissionReview.APPROVED
        )
        review.set_deleted()

        instance.xml = instance.xml.replace(
            "<circumference>30</circumference>", "<circumference>31</circumference>"
        ).replace(
            "uuid:45d27780-48fd-4035-8655-9332649385bd",
            "uuid:e8b3cb3a-56a0-4bba-b3c1-3c8e0a1d2f5a",
        )
        instance.save()

        self.entity.refresh_from_db()
        self.assertEqual(self.entity.json["circumference_cm"], 30)
        self.assertEqual(self.entity.history.count(), 1)

    def test_reviewing_after_form_upgrade_keeps_version(self):
        """Reviewing keeps the submission's stored version in its JSON"""
        self._publish_transportation_form_and_submit_instance()
        instance = Instance.objects.first()
        original_version = instance.version
        Instance.objects.filter(pk=instance.pk).update(
            xml=instance.xml.replace(f' version="{original_version}"', "")
        )
        self.xform.version = "202612080000"
        self.xform.save()
        instance = Instance.objects.get(pk=instance.pk)

        SubmissionReview.objects.create(
            instance=instance, status=SubmissionReview.PENDING
        )

        instance.refresh_from_db()
        self.assertEqual(instance.version, original_version)
        self.assertEqual(instance.json["_version"], original_version)

    def test_reviewing_after_form_upgrade_keeps_geolocation(self):
        """Reviewing keeps the submission's stored location in its JSON"""
        self.project = get_user_default_project(self.user)
        xform = self._publish_registration_form(self.user)
        xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<data xmlns:jr="http://openrosa.org/javarosa" xmlns:orx='
            '"http://openrosa.org/xforms" id="trees_registration" version="2022110901">'
            "<formhub><uuid>d156a2dce4c34751af57f21ef5c4e6cc</uuid></formhub>"
            "<location>-1.286905 36.772845 0 0</location>"
            "<species>purpleheart</species>"
            "<circumference>300</circumference>"
            "<meta>"
            "<instanceID>uuid:9d3f042e-cfec-4d2a-8b5b-212e3b04802b</instanceID>"
            "</meta>"
            "</data>"
        )
        instance = Instance.objects.create(xml=xml, user=self.user, xform=xform)
        original_geom = instance.geom
        # The form now reads the geopoint from a path the older XML lacks
        Instance.objects.filter(pk=instance.pk).update(
            xml=xml.replace("<location>-1.286905 36.772845 0 0</location>", "")
        )
        instance = Instance.objects.get(pk=instance.pk)

        SubmissionReview.objects.create(
            instance=instance, status=SubmissionReview.PENDING
        )

        instance.refresh_from_db()
        self.assertEqual(instance.geom, original_geom)
        self.assertEqual(instance.json["_geolocation"], [-1.286905, 36.772845])

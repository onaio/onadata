# -*- coding: utf-8 -*-
"""
Submission Review Serializer Test Module
"""
from __future__ import unicode_literals

from django.db.models.signals import post_save
from django.http import HttpRequest
from django.utils import timezone
from rest_framework.exceptions import NotFound, ValidationError

from onadata.apps.logger.models import Instance, Note, SubmissionReview
from onadata.apps.main.tests.test_base import TestBase
from onadata.libs.serializers.submission_review_serializer import \
    SubmissionReviewSerializer
from onadata.libs.utils.common_tags import (COMMENT_REQUIRED,
                                            SUBMISSION_REVIEW_INSTANCE_FIELD)


class TestSubmissionReviewSerializer(TestBase):
    """
    TestSubmissionReviewSerializer Class
    """

    def _create_submission_review(self):
        """
        Utility to create a submission review
        """

        self._publish_transportation_form_and_submit_instance()

        instance = Instance.objects.first()

        data = {
            "instance": instance.id,
            "note": "Hey there",
            "status": SubmissionReview.APPROVED
        }
        request = HttpRequest()
        request.user = self.user
        serializer_instance = SubmissionReviewSerializer(data=data, context={
            "request": request})
        self.assertFalse(Note.objects.filter(instance=instance).exists())

        self.assertTrue(serializer_instance.is_valid())

        submission_review = serializer_instance.save()

        # Creates Note Object
        self.assertTrue(Note.objects.filter(instance=instance).exists())

        note = submission_review.note
        self.assertEqual(instance, submission_review.instance)
        self.assertEqual("Hey there", submission_review.note_text)
        self.assertEqual(SUBMISSION_REVIEW_INSTANCE_FIELD, note.instance_field)
        self.assertEqual(note.instance, submission_review.instance)

        return serializer_instance.data

    def test_validate_bad_data(self):
        """
        Test:
            - Rejects Rejected Submission Reviews with no comments
        """

        self._publish_transportation_form_and_submit_instance()

        instance = Instance.objects.first()

        data = {"instance": instance.id, "status": SubmissionReview.REJECTED}

        with self.assertRaises(ValidationError) as no_comment:
            SubmissionReviewSerializer().validate(data)

            no_comment_error_detail = no_comment.exception.detail['note']
            self.assertEqual(COMMENT_REQUIRED, no_comment_error_detail)

    def test_submission_review_create(self):
        """
        Test:
            - Can create a Submission Review
        """
        serializer_instance = self._create_submission_review()

        expected_fields = [
            'id', 'instance', 'created_by', 'status', 'date_created',
            'date_modified', 'note'
        ]

        self.assertEqual(set(expected_fields), set(list(serializer_instance)))

    def test_submission_review_update(self):
        """
        Test:
            - We can update a submission review
            - Updating a Submission Review Doesnt Create
              a new Note
        """
        data = self._create_submission_review()
        submission_review = SubmissionReview.objects.first()
        old_note_text = submission_review.note_text

        data['note'] = "Goodbye"

        self.assertEqual(len(Note.objects.all()), 1)
        request = HttpRequest()
        request.user = self.user
        serializer_instance = SubmissionReviewSerializer(
            instance=submission_review, data=data,
            context={"request": request})
        self.assertTrue(serializer_instance.is_valid())
        new_review = serializer_instance.save()

        # Doesnt create a new note
        self.assertEqual(len(Note.objects.all()), 1)
        self.assertNotEqual(old_note_text, new_review.note_text)

    def test_approving_review_rejected_after_load(self):
        """Approving saves the approval even if the review changed after loading"""
        data = self._create_submission_review()
        submission_review = SubmissionReview.objects.first()
        submission_review.status = SubmissionReview.APPROVED
        submission_review.save()
        SubmissionReview.objects.filter(pk=submission_review.pk).update(
            status=SubmissionReview.REJECTED
        )
        data["status"] = SubmissionReview.APPROVED
        request = HttpRequest()
        request.user = self.user
        serializer_instance = SubmissionReviewSerializer(
            instance=submission_review, data=data, context={"request": request}
        )
        self.assertTrue(serializer_instance.is_valid())

        serializer_instance.save()

        submission_review.refresh_from_db()
        self.assertEqual(submission_review.status, SubmissionReview.APPROVED)

    def test_comment_edit_returns_status_rejected_after_load(self):
        """Editing only the comment returns the review's current status"""
        self._create_submission_review()
        submission_review = SubmissionReview.objects.first()
        SubmissionReview.objects.filter(pk=submission_review.pk).update(
            status=SubmissionReview.REJECTED
        )
        request = HttpRequest()
        request.user = self.user
        serializer_instance = SubmissionReviewSerializer(
            instance=submission_review,
            data={"note": "Goodbye"},
            partial=True,
            context={"request": request},
        )
        self.assertTrue(serializer_instance.is_valid())

        serializer_instance.save()

        self.assertEqual(serializer_instance.data["status"], SubmissionReview.REJECTED)

    def test_comment_edit_returns_rejection_saved_meanwhile(self):
        """Editing only the comment returns a rejection's status and reason together"""
        self._create_submission_review()
        submission_review = SubmissionReview.objects.first()

        def reject(sender, instance, update_fields=None, **kwargs):
            if update_fields and "status" not in update_fields:
                Note.objects.filter(pk=instance.note_id).update(note="Missing evidence")
                SubmissionReview.objects.filter(pk=instance.pk).update(
                    status=SubmissionReview.REJECTED
                )

        post_save.connect(reject, sender=SubmissionReview)
        self.addCleanup(post_save.disconnect, reject, sender=SubmissionReview)
        request = HttpRequest()
        request.user = self.user
        serializer_instance = SubmissionReviewSerializer(
            instance=submission_review,
            data={"note": "Looks good"},
            partial=True,
            context={"request": request},
        )
        self.assertTrue(serializer_instance.is_valid())

        serializer_instance.save()

        self.assertEqual(serializer_instance.data["status"], SubmissionReview.REJECTED)
        self.assertEqual(serializer_instance.data["note"], "Missing evidence")

    def _edit_comment_while(self, side_effect):
        """Edits only the review's comment, running side_effect after it saves"""
        self._create_submission_review()
        submission_review = SubmissionReview.objects.first()

        def run_side_effect(sender, instance, update_fields=None, **kwargs):
            if update_fields and "status" not in update_fields:
                side_effect(SubmissionReview.objects.filter(pk=instance.pk))

        post_save.connect(run_side_effect, sender=SubmissionReview)
        self.addCleanup(post_save.disconnect, run_side_effect, sender=SubmissionReview)
        request = HttpRequest()
        request.user = self.user
        serializer_instance = SubmissionReviewSerializer(
            instance=submission_review,
            data={"note": "Looks good"},
            partial=True,
            context={"request": request},
        )
        self.assertTrue(serializer_instance.is_valid())
        serializer_instance.save()

    def test_comment_edit_of_review_soft_deleted_meanwhile_returns_not_found(self):
        """Editing the comment of a review soft-deleted during the edit returns 404"""
        with self.assertRaises(NotFound):
            self._edit_comment_while(
                lambda review_qs: review_qs.update(deleted_at=timezone.now())
            )

    def test_comment_edit_of_review_removed_meanwhile_returns_not_found(self):
        """Editing the comment of a review removed during the edit returns 404"""
        with self.assertRaises(NotFound):
            self._edit_comment_while(lambda review_qs: review_qs.delete())

    def test_approved_and_pending_status_allows_blank_in_note(self):
        self._publish_transportation_form()
        self._make_submissions()

        instance = Instance.objects.first()

        data = {
            "instance": instance.id,
            "status": SubmissionReview.APPROVED
        }
        serializer_instance = SubmissionReviewSerializer(data=data)
        self.assertTrue(serializer_instance.is_valid())
        data = {
            "instance": instance.id,
            "note": "",
            "status": SubmissionReview.PENDING
        }
        serializer_instance = SubmissionReviewSerializer(data=data)
        self.assertTrue(serializer_instance.is_valid())
        data = {
            "instance": instance.id,
            "note": "",
            "status": SubmissionReview.REJECTED
        }
        serializer_instance = SubmissionReviewSerializer(data=data)
        self.assertTrue(serializer_instance.is_valid())
        with self.assertRaises(ValidationError) as no_comment:
            serializer_instance.validate(data)

            no_comment_error_detail = no_comment.exception.detail['note']
            self.assertEqual(COMMENT_REQUIRED, no_comment_error_detail)

        # bulk creation of approved submissions without comments
        list_data = [{
            "instance": instance.id,
            "status": SubmissionReview.APPROVED
        },
            {
                "instance": instance.id + 1,
                "status": SubmissionReview.APPROVED
            }
        ]
        serializer_instance = SubmissionReviewSerializer(
            data=list_data, many=True)
        self.assertTrue(serializer_instance.is_valid())

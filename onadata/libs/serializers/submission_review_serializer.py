# -*- coding: utf-8 -*-
"""
Submission Review Serializer Module
"""
from __future__ import unicode_literals

from django.db import transaction

from multidb.pinning import pin_this_thread, this_thread_is_pinned, unpin_this_thread
from rest_framework import exceptions, serializers

from onadata.apps.logger.models import Note, SubmissionReview
from onadata.libs.utils.common_tags import (
    COMMENT_REQUIRED,
    SUBMISSION_REVIEW_INSTANCE_FIELD,
)


class SubmissionReviewSerializer(serializers.ModelSerializer):
    """
    SubmissionReviewSerializer Class
    """

    note = serializers.CharField(
        source="note.note", required=False, allow_blank=True, allow_null=True
    )

    class Meta:
        """
        Meta Options for SubmissionReviewSerializer
        """

        model = SubmissionReview
        fields = (
            "id",
            "instance",
            "created_by",
            "status",
            "date_created",
            "note",
            "date_modified",
        )

    def validate(self, attrs):
        """
        Custom Validate Method for SubmissionReviewSerializer
        """
        status = attrs.get("status")
        note = attrs.get("note")

        if status == SubmissionReview.REJECTED and not note:
            raise exceptions.ValidationError({"note": COMMENT_REQUIRED})
        return attrs

    def create(self, validated_data):
        """
        Custom create method for SubmissionReviewSerializer
        """
        request = self.context.get("request")

        if request:
            validated_data["created_by"] = request.user

        if "note" in validated_data:
            note_data = validated_data.pop("note")
            if note_data["note"]:
                note_data["instance"] = validated_data.get("instance")
                note_data["created_by"] = validated_data.get("created_by")
                note_data["instance_field"] = SUBMISSION_REVIEW_INSTANCE_FIELD

                note = Note.objects.create(**note_data)
                validated_data["note"] = note

        submission_review = SubmissionReview.objects.create(**validated_data)

        return submission_review

    def update(self, instance, validated_data):
        """
        Custom update method for SubmissionReviewSerializer
        """
        note_data = validated_data.pop("note")

        # use_master keeps one entry state per thread, which nested calls overwrite
        was_pinned = this_thread_is_pinned()
        pin_this_thread()
        try:
            with transaction.atomic():
                try:
                    instance = SubmissionReview.objects.select_for_update().get(
                        pk=instance.pk, deleted_at__isnull=True
                    )
                except SubmissionReview.DoesNotExist as exc:
                    raise exceptions.NotFound() from exc

                note = instance.note
                note.note = note_data["note"]
                note.save()

                update_fields = ["date_modified"]
                if "status" in validated_data:
                    instance.status = validated_data["status"]
                    update_fields.append("status")
                instance.save(update_fields=update_fields)
        finally:
            if not was_pinned:
                unpin_this_thread()

        return instance

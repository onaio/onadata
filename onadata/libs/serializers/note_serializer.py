# -*- coding: utf-8 -*-
"""
Note Serializers Module
"""
from django.utils.translation import gettext as _

from guardian.shortcuts import assign_perm
from rest_framework import exceptions, serializers

from onadata.apps.logger.models import Note
from onadata.libs.permissions import can_view_submission


class NoteSerializer(serializers.ModelSerializer):
    """
    NoteSerializer class
    """

    owner = serializers.SerializerMethodField()

    class Meta:
        """
        Meta Options for NoteSerializer
        """

        model = Note
        fields = (
            "id",
            "note",
            "instance",
            "instance_field",
            "created_by",
            "date_created",
            "date_modified",
            "owner",
        )

    def get_owner(self, obj):
        """
        Custom method return the username of Note
        creator
        """
        if obj and obj.created_by_id:
            return obj.created_by.username

        return None

    def create(self, validated_data):
        request = self.context.get("request")
        obj = super().create(validated_data)

        if request:
            assign_perm("add_note", request.user, obj)
            assign_perm("change_note", request.user, obj)
            assign_perm("delete_note", request.user, obj)
            assign_perm("view_note", request.user, obj)

        # should update instance json
        obj.instance.save(update_fields=["date_modified"])

        return obj

    def validate_instance(self, value):
        """
        Hide submissions the requester cannot view.

        A submission is viewable when the requester holds ``view_xform`` on
        its form and the form's meta permissions do not exclude it from the
        requester's data reads.
        """
        request = self.context.get("request")

        if request and not can_view_submission(request.user, value):
            # echo the submitted value, not the resolved pk, so a padded id
            # of a hidden submission reads the same as an unknown id
            self.fields["instance"].fail(
                "does_not_exist", pk_value=self.initial_data.get("instance")
            )

        return value

    def validate(self, attrs):
        instance = attrs.get("instance")
        request = self.context.get("request")

        if request and request.user.is_anonymous:
            raise exceptions.ParseError(
                _("You are not authorized to add/change notes on this form.")
            )

        attrs["created_by"] = request.user

        if instance is None and self.instance is not None:
            instance = self.instance.instance

            # validate_instance only runs when the payload carries
            # "instance"; an update must also be refused once the note's
            # current submission is on a form the author cannot view
            if request and not can_view_submission(request.user, instance):
                message = self.fields["instance"].error_messages[
                    "does_not_exist"
                ].format(pk_value=instance.pk)
                raise exceptions.ValidationError({"instance": [message]})

        field = attrs.get("instance_field")

        if field and instance.xform.get_label(field) is None:
            raise exceptions.ValidationError(
                "instance_field must be a field on the form"
            )

        return attrs

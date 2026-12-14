# -*- coding: utf-8 -*-
"""
MetaData Serializer
"""

import logging
import os

from django.conf import settings
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.core.validators import URLValidator
from django.db.utils import IntegrityError
from django.shortcuts import get_object_or_404
from django.utils.http import content_disposition_header
from django.utils.translation import gettext as _

from rest_framework import serializers
from rest_framework.reverse import reverse
from six.moves.urllib.parse import urlparse

from onadata.apps.logger.models import DataView, Instance, Project, XForm
from onadata.apps.main.models import MetaData
from onadata.apps.main.models.meta_data import LINKED_DATASET_MODELS
from onadata.libs.permissions import ROLES, ManagerRole
from onadata.libs.serializers.fields.instance_related_field import InstanceRelatedField
from onadata.libs.serializers.fields.json_field import JsonField
from onadata.libs.serializers.fields.project_related_field import ProjectRelatedField
from onadata.libs.serializers.fields.xform_related_field import XFormRelatedField
from onadata.libs.utils.api_export_tools import get_metadata_format
from onadata.libs.utils.common_tags import (
    IMPORTED_VIA_CSV_BY,
    SUBMISSION_REVIEW,
    XFORM_META_PERMS,
)
from onadata.libs.utils.logger_tools import get_storages_media_download_url
from onadata.libs.utils.upload_validation import (
    FORM_MEDIA_ALLOWED_EXTENSIONS,
    FORM_MEDIA_UPLOAD_CONTEXT,
    SUPPORTING_DOC_ALLOWED_EXTENSIONS,
    SUPPORTING_DOC_UPLOAD_CONTEXT,
    UploadValidationError,
    generic_upload_validation_error_message,
    sanitized_original_filename,
    validate_uploaded_file,
)
from onadata.libs.utils.xform_utils import update_role_by_meta_xform_perms

logger = logging.getLogger(__name__)

UNIQUE_TOGETHER_ERROR = "Object already exists"

MEDIA_TYPE = "media"
DOC_TYPE = "supporting_doc"
METADATA_TYPES = (
    ("data_license", _("Data License")),
    ("enketo_preview_url", _("Enketo Preview URL")),
    ("enketo_url", _("Enketo URL")),
    ("form_license", _("Form License")),
    ("mapbox_layer", _("Mapbox Layer")),
    (MEDIA_TYPE, _("Media")),
    ("public_link", _("Public Link")),
    ("source", _("Source")),
    (DOC_TYPE, _("Supporting Document")),
    ("external_export", _("External Export")),
    ("textit", _("TextIt")),
    ("google_sheets", _("Google Sheet")),
    (XFORM_META_PERMS, _("Xform meta permissions")),
    ("submission_review", _("Submission Review")),
    (IMPORTED_VIA_CSV_BY, _("Imported via CSV by")),
)  # yapf:disable

DATAVIEW_TAG = "dataview"
XFORM_TAG = "xform"

PROJECT_METADATA_TYPES = (
    (MEDIA_TYPE, _("Media")),
    ("supporting_doc", _("Supporting Document")),
)


def get_linked_object(parts):
    """Returns the XForm, DataView or EntityList object that ``parts`` link to

    Raises 404 Exception if object  is not found.
    Raises serializers.ValidationError if the format of the linked
    object is not valid.
    """
    if isinstance(parts, list) and parts:
        obj_type = parts[0]
        if "geojson" in obj_type:
            obj_type = obj_type.split("_")[0]
        if obj_type in LINKED_DATASET_MODELS and len(parts) > 1:
            obj_pk = parts[1]
            try:
                obj_pk = int(obj_pk)
            except ValueError as error:
                raise serializers.ValidationError(
                    {
                        "data_value": _(
                            "Invalid %(type)s id %(id)s."
                            % {"type": obj_type, "id": obj_pk}
                        )
                    }
                ) from error
            return get_object_or_404(LINKED_DATASET_MODELS[obj_type], pk=obj_pk)
    return None


def create_xform_meta_permissions(data_value, xform):
    """
    Creates and updates xform meta permissions.

    :param data_value: example: "editor-no-download|dataentry-only|readonly-no-download"
    :param xform: The xform object for which to set metadata
    :returns: The created metadata object
    :raises serializers.ValidationError: If the permissions format is invalid
    """
    metadata = MetaData.xform_meta_permission(xform, data_value=data_value)
    update_role_by_meta_xform_perms(xform)
    return metadata


class MetaDataSerializer(serializers.HyperlinkedModelSerializer):
    """
    MetaData HyperlinkedModelSerializer
    """

    id = serializers.ReadOnlyField()  # pylint: disable=invalid-name
    xform = XFormRelatedField(queryset=XForm.objects.all(), required=False)
    project = ProjectRelatedField(queryset=Project.objects.all(), required=False)
    instance = InstanceRelatedField(queryset=Instance.objects.all(), required=False)
    data_value = serializers.CharField(max_length=255, required=True)
    data_type = serializers.ChoiceField(choices=METADATA_TYPES)
    data_file = serializers.FileField(required=False)
    extra_data = JsonField(required=False)
    data_file_type = serializers.CharField(
        max_length=255, required=False, allow_blank=True
    )
    media_url = serializers.SerializerMethodField()
    date_created = serializers.ReadOnlyField()

    _xform_field = None
    _project_field = None

    class Meta:
        model = MetaData
        fields = (
            "id",
            "xform",
            "project",
            "instance",
            "data_value",
            "data_type",
            "data_file",
            "extra_data",
            "data_file_type",
            "media_url",
            "file_hash",
            "url",
            "date_created",
        )

    def get_media_url(self, obj):
        """
        Returns media URL for given metadata
        """
        if getattr(obj, "data_file") and getattr(obj.data_file, "url"):
            media_name = obj.data_file.name
            filename = sanitized_original_filename(obj.data_value)
            content_disposition = content_disposition_header(
                as_attachment=False, filename=filename
            )
            signed_url = get_storages_media_download_url(
                media_name,
                content_disposition,
                obj.data_file_type,
                expires_in=settings.METADATA_SIGNED_URL_EXPIRATION,
            )

            return signed_url or obj.data_file.url
        if obj.data_type in [MEDIA_TYPE] and obj.is_linked_dataset:
            request = self.context.get("request")
            kwargs = {
                "kwargs": {
                    "pk": obj.content_object.pk,
                    "username": obj.content_object.user.username,
                    "metadata": obj.pk,
                },
                "request": request,
                "format": get_metadata_format(obj.data_value),
            }

            return reverse("xform-media", **kwargs)
        return None

    def to_representation(self, instance):
        """Use the filename-aware URL for both uploaded-file URL fields."""
        representation = super().to_representation(instance)

        if instance.data_file and representation["media_url"] != instance.data_file.url:
            representation["data_file"] = representation["media_url"]

        return representation

    @staticmethod
    def _validate_data_file(attrs, data_type, data_file):
        """Validate ``data_file`` and update ``attrs`` with the stored metadata."""
        if data_type == MEDIA_TYPE:
            allowed_extensions = FORM_MEDIA_ALLOWED_EXTENSIONS
            upload_context = FORM_MEDIA_UPLOAD_CONTEXT
        else:
            allowed_extensions = SUPPORTING_DOC_ALLOWED_EXTENSIONS
            upload_context = SUPPORTING_DOC_UPLOAD_CONTEXT

        try:
            upload = validate_uploaded_file(
                data_file, allowed_extensions, upload_context
            )
        except UploadValidationError as error:
            logger.warning("Metadata file upload validation failed: %s", error)
            raise serializers.ValidationError(
                {"data_file": generic_upload_validation_error_message(data_file)}
            ) from error

        data_file.name = upload.storage_basename
        data_file.content_type = upload.content_type
        attrs["data_value"] = upload.original_name
        attrs["data_file_type"] = upload.content_type

    # pylint: disable=too-many-branches
    def validate(self, attrs):
        """
        Validate url if we are adding a media uri instead of a media file

        A partial update can leave out the type or the value. The row then
        keeps its stored one, so validate against that.
        """
        instance = self.instance if isinstance(self.instance, MetaData) else None
        value = attrs.get("data_value", getattr(instance, "data_value", None))
        data_type = attrs.get("data_type", getattr(instance, "data_type", None))
        data_file = attrs.get("data_file")
        stored_file = getattr(instance, "data_file", None)

        if not ("project" in attrs or "xform" in attrs or "instance" in attrs):
            raise serializers.ValidationError(
                {
                    "missing_field": _(
                        "`xform` or `project` or `instance` field is required."
                    )
                }
            )

        if data_file:
            self._validate_data_file(attrs, data_type, data_file)

        if data_type == MEDIA_TYPE and data_file is None and not stored_file:
            try:
                URLValidator()(value)
            except ValidationError as error:
                parts = value.split()
                if len(parts) < 3:
                    raise serializers.ValidationError(
                        {
                            "data_value": _(
                                "Expecting 'xform [xform id] [media name]' "
                                "or 'dataview [dataview id] [media name]' "
                                "or a valid URL."
                            )
                        }
                    )
                obj = get_linked_object(parts)
                if obj:
                    xform = obj.xform if isinstance(obj, DataView) else obj
                    request = self.context["request"]
                    user_has_role = ManagerRole.user_has_role
                    has_perm = (
                        isinstance(xform, XForm) and user_has_role(request.user, xform)
                    ) or user_has_role(request.user, obj.project)
                    if not has_perm:
                        raise serializers.ValidationError(
                            {"data_value": _("User has no permission to the dataview.")}
                        ) from error
                else:
                    raise serializers.ValidationError(
                        {"data_value": _("Invalid url '%(value)s'.") % {"value": value}}
                    ) from error
            else:
                # check if we have a value for the filename.
                if not os.path.basename(urlparse(value).path):
                    raise serializers.ValidationError(
                        {
                            "data_value": _(
                                "Cannot get filename from URL %(value)s. URL should "
                                "include the filename e.g "
                                "http://example.com/data.csv"
                            )
                            % {"value": value}
                        }
                    )

        if data_type == XFORM_META_PERMS:
            perms = value.split("|")
            if len(perms) != 3 or not set(perms).issubset(set(ROLES)):
                raise serializers.ValidationError(
                    _(
                        "Format must be: "
                        "'editor role' | 'dataentry role' | 'readonly role', "
                        "or an invalid role was provided."
                    )
                )
            self._require_a_form(attrs, instance)

        return attrs

    def _require_a_form(self, attrs, instance):
        """Meta permissions apply to a form only. A write on anything else
        fails after the gate, so refuse it here."""
        content_object = self.get_content_object(attrs) or getattr(
            instance, "content_object", None
        )
        if not isinstance(content_object, XForm):
            raise serializers.ValidationError(
                {"xform": _("Meta permissions apply to a form only.")}
            )

    def get_content_object(self, validated_data):
        """
        Returns the validated 'xform' or 'project' or 'instance' ids being
        linked to the metadata.
        """

        if validated_data:
            return (
                validated_data.get("xform")
                or validated_data.get("project")
                or validated_data.get("instance")
            )
        return None

    def create(self, validated_data):
        data_type = validated_data.get("data_type")
        data_file = validated_data.get("data_file")
        data_file_type = validated_data.get("data_file_type")
        extra_data = validated_data.get("extra_data")

        content_object = self.get_content_object(validated_data)
        data_value = validated_data.get("data_value") or (
            data_file.name if data_file else None
        )

        content_type = ContentType.objects.get_for_model(content_object)

        try:
            if data_type == XFORM_META_PERMS:
                metadata = create_xform_meta_permissions(data_value, content_object)

            elif data_type == SUBMISSION_REVIEW:
                # ensure only one submission_review metadata exists per form
                if MetaData.submission_review(content_object):
                    raise serializers.ValidationError(_(UNIQUE_TOGETHER_ERROR))
                metadata = MetaData.submission_review(
                    content_object, data_value=data_value
                )
            elif data_type == IMPORTED_VIA_CSV_BY:
                metadata = MetaData.instance_csv_imported_by(
                    content_object, data_value=data_value
                )
            else:
                metadata = MetaData.objects.create(
                    content_type=content_type,
                    data_type=data_type,
                    data_value=data_value,
                    data_file=data_file,
                    extra_data=extra_data,
                    data_file_type=data_file_type,
                    object_id=content_object.id,
                )

            return metadata
        except IntegrityError as error:
            raise serializers.ValidationError(_(UNIQUE_TOGETHER_ERROR)) from error

    def update(self, instance, validated_data):
        instance = super().update(instance, validated_data)

        if instance.data_type == XFORM_META_PERMS:
            xform = instance.content_object
            update_role_by_meta_xform_perms(xform)

        return instance

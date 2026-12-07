# -*- coding: utf-8 -*-
"""
MetaData model
"""

from __future__ import unicode_literals

import gzip
import hashlib
import importlib
import logging
import mimetypes
import os
import shutil
from contextlib import closing, nullcontext
from copy import copy
from functools import partial
from tempfile import SpooledTemporaryFile

from django.conf import settings
from django.contrib.contenttypes.fields import GenericForeignKey
from django.contrib.contenttypes.models import ContentType
from django.core.exceptions import ValidationError
from django.core.files import File
from django.core.files.storage import FileSystemStorage
from django.core.files.temp import NamedTemporaryFile
from django.core.files.uploadedfile import InMemoryUploadedFile
from django.core.validators import URLValidator
from django.db import IntegrityError, models, router, transaction
from django.db.models.signals import post_delete, post_save
from django.utils import timezone

import requests

from onadata.apps.logger.models import EntityList, XForm
from onadata.apps.logger.models.data_view import DataView
from onadata.libs.utils.cache_tools import (
    ENKETO_PREVIEW_URL_CACHE,
    ENKETO_SINGLE_SUBMIT_URL_CACHE,
    ENKETO_URL_CACHE,
    ENKETO_URLS_CACHE,
    XFORM_MANIFEST_CACHE,
    XFORM_METADATA_CACHE,
    safe_cache_delete,
)
from onadata.libs.utils.common_tags import (
    GOOGLE_SHEET_DATA_TYPE,
    TEXTIT,
    TEXTIT_DETAILS,
    XFORM_META_PERMS,
)
from onadata.libs.utils.upload_validation import (
    FORM_MEDIA_ALLOWED_EXTENSIONS,
    FORM_MEDIA_UPLOAD_CONTEXT,
    SUPPORTING_DOC_ALLOWED_EXTENSIONS,
    SUPPORTING_DOC_UPLOAD_CONTEXT,
    UploadValidationError,
    validate_uploaded_file,
)

ANONYMOUS_USERNAME = "anonymous"
CHUNK_SIZE = 1024
INSTANCE_MODEL_NAME = "instance"
PROJECT_MODEL_NAME = "project"
XFORM_MODEL_NAME = "xform"

FORM_MEDIA_GZIP_URL_TTL = 3600

DEFAULT_REQUEST_TIMEOUT = getattr(settings, "DEFAULT_REQUEST_TIMEOUT", 30)


def is_valid_url(uri):
    """
    Validates a URI.
    """
    try:
        URLValidator()(uri)
    except ValidationError:
        return False

    return True


def upload_to(instance, filename):
    """
    Returns the upload path for given ``filename``.
    """
    is_instance_model = instance.content_type.model == INSTANCE_MODEL_NAME
    username = None

    if instance.content_object.user is None and is_instance_model:
        username = instance.content_object.xform.user.username
    else:
        username = instance.content_object.user.username

    if instance.data_type == "media":
        return os.path.join(username, "formid-media", filename)

    return os.path.join(username, "docs", filename)


def save_metadata(metadata_obj):
    """
    Saves the MetaData object and returns it.
    """
    try:
        metadata_obj.save()
    except IntegrityError:
        logging.exception("MetaData object '%s' already exists", metadata_obj)

    return metadata_obj


def get_default_content_type():
    """
    Returns the default content type id for the XForm model.
    """
    content_object, _created = ContentType.objects.get_or_create(
        app_label="logger", model=XFORM_MODEL_NAME
    )

    return content_object.id


def unique_type_for_form(
    content_object, data_type, data_value=None, data_file=None, extra_data=None
):
    """
    Ensure that each metadata object has unique xform and data_type fields

    return the metadata object
    """
    defaults = {}

    if data_value:
        defaults["data_value"] = data_value

    if extra_data:
        defaults["extra_data"] = extra_data

    content_type = ContentType.objects.get_for_model(content_object)

    if data_value is None and data_file is None:
        # pylint: disable=no-member
        result = MetaData.objects.filter(
            object_id=content_object.id, content_type=content_type, data_type=data_type
        ).first()
    else:
        result, metadata_created = MetaData.objects.update_or_create(
            object_id=content_object.id,
            content_type=content_type,
            data_type=data_type,
            defaults=defaults,
        )

        # Force Django to recognize changes to extra_data by ensuring it always updates
        # During update, Django skips updating extra_data since it thinks the value
        # hasn't changed
        if not metadata_created and extra_data:
            result.extra_data = extra_data
            result.save()

    if data_file:
        if result.data_value is None or result.data_value == "":
            result.data_value = data_file.name
        result.data_file = data_file
        result.data_file_type = data_file.content_type
        result = save_metadata(result)

    return result


def type_for_form(content_object, data_type):
    """
    Returns the MetaData queryset for ``content_object`` of the given ``data_type``.
    """
    content_type = ContentType.objects.get_for_model(content_object)
    return MetaData.objects.filter(
        object_id=content_object.id, content_type=content_type, data_type=data_type
    )


def create_media(media):
    """Download media link"""
    if is_valid_url(media.data_value):
        filename = media.data_value.split("/")[-1]
        data_file = NamedTemporaryFile()
        content_type = mimetypes.guess_type(filename)
        with closing(
            requests.get(media.data_value, stream=True, timeout=DEFAULT_REQUEST_TIMEOUT)
        ) as resp:
            # pylint: disable=no-member
            for chunk in resp.iter_content(chunk_size=CHUNK_SIZE):
                if chunk:
                    data_file.write(chunk)
        data_file.seek(os.SEEK_SET, os.SEEK_END)
        size = os.path.getsize(data_file.name)
        data_file.seek(os.SEEK_SET)
        media.data_value = filename
        media.data_file = InMemoryUploadedFile(
            data_file, "data_file", filename, content_type, size, charset=None
        )

        return media

    return None


def media_resources(media_list, download=False):
    """List of MetaData objects of type media

    @param media_list - list of MetaData objects of type `media`
    @param download - boolean, when True downloads media files when
    media.data_value is a valid url

    return a list of MetaData objects

    """
    data = []
    for media in media_list:
        if media.data_file.name == "" and download:
            media = create_media(media)

            if media:
                data.append(media)
        else:
            data.append(media)

    return data


def _store_validated_metadata_file(
    content_object, data_type, data_file, allowed_extensions, upload_context
):
    """Validate ``data_file`` and persist it as a ``MetaData`` record.

    Shared by :meth:`MetaData.supporting_docs` and :meth:`MetaData.media_upload`
    which differ only in the data type and the allowed extensions/context.
    """
    try:
        upload = validate_uploaded_file(data_file, allowed_extensions, upload_context)
    except UploadValidationError as error:
        raise ValidationError({"data_file": str(error)}) from error

    data_file.name = upload.storage_basename
    data_file.content_type = upload.content_type
    content_type = ContentType.objects.get_for_model(content_object)

    MetaData.objects.update_or_create(
        data_type=data_type,
        content_type=content_type,
        object_id=content_object.id,
        data_value=upload.original_name,
        defaults={
            "data_file": data_file,
            "data_file_type": upload.content_type,
        },
    )


class FormMediaGzipCleanup(models.Model):
    """A superseded CSV whose gzip copy can be removed after signed URLs expire."""

    original_path = models.CharField(max_length=255, unique=True)
    date_created = models.DateTimeField(auto_now_add=True)
    delete_after = models.DateTimeField(null=True, db_index=True)


def _save_gzip_companion(storage, name, content):
    """Apply encoding metadata to this upload only."""
    # pylint: disable=import-outside-toplevel
    try:
        from storages.backends.s3 import S3Storage  # noqa: PLC0415
    except ImportError:
        S3Storage = ()  # pylint: disable=invalid-name

    try:
        from storages.backends.azure_storage import AzureStorage  # noqa: PLC0415
    except ImportError:
        AzureStorage = ()  # pylint: disable=invalid-name

    if isinstance(storage, S3Storage):
        headers = {"ContentType": "text/csv", "ContentEncoding": "gzip"}
    elif isinstance(storage, AzureStorage):
        headers = {"content_type": "text/csv", "content_encoding": "gzip"}
    else:
        return storage.save(name, content)

    companion_storage = copy(storage)
    companion_storage.get_object_parameters = lambda key: {
        **storage.get_object_parameters(key),
        **headers,
    }
    return companion_storage.save(name, content)


# pylint: disable=too-many-public-methods
class MetaData(models.Model):
    """MetaData class model."""

    data_type = models.CharField(max_length=255)
    data_value = models.CharField(max_length=255)
    extra_data = models.JSONField(default=dict, blank=True, null=True)
    data_file = models.FileField(upload_to=upload_to, blank=True, null=True)
    data_file_type = models.CharField(max_length=255, blank=True, null=True)
    file_hash = models.CharField(max_length=50, blank=True, null=True)
    date_created = models.DateTimeField(null=True, auto_now_add=True)
    date_modified = models.DateTimeField(null=True, auto_now=True)
    deleted_at = models.DateTimeField(null=True, default=None)
    content_type = models.ForeignKey(
        ContentType, on_delete=models.CASCADE, default=get_default_content_type
    )
    object_id = models.PositiveIntegerField(null=True, blank=True)
    content_object = GenericForeignKey("content_type", "object_id")

    objects = models.Manager()

    class Meta:
        app_label = "main"
        unique_together = ("object_id", "data_type", "data_value", "content_type")
        indexes = [
            models.Index(
                fields=["object_id", "data_type"], name="main_metada_object__363d70_idx"
            ),
        ]

    # pylint: disable=arguments-differ
    def save(self, *args, **kwargs):
        update_fields = kwargs.get("update_fields")
        writes_companion = not isinstance(
            self.data_file.storage, FileSystemStorage
        ) and (update_fields is None or "data_file" in update_fields)
        using = kwargs.get("using") or router.db_for_write(MetaData, instance=self)
        track_replacement = self.pk and writes_companion
        with transaction.atomic(using=using) if track_replacement else nullcontext():
            previous_csv = None
            if track_replacement:
                previous_csv = (
                    MetaData.objects.using(using)
                    .select_for_update(of=("self",))
                    .filter(
                        pk=self.pk,
                        data_type="media",
                        content_type__model=XFORM_MODEL_NAME,
                        data_file_type="text/csv",
                    )
                    .values_list("data_file", flat=True)
                    .first()
                )
            # Django marks uploads as uncommitted until FileField saves them.
            new_csv = (
                writes_companion
                and self.is_uploaded_form_csv
                and not self.data_file._committed  # pylint: disable=protected-access
            )
            self.set_hash()
            super().save(*args, **kwargs)
            if previous_csv and previous_csv != self.data_file.name:
                FormMediaGzipCleanup.objects.using(using).get_or_create(
                    original_path=previous_csv
                )
        if new_csv:
            transaction.on_commit(
                partial(
                    self._store_gzip_copy,
                    self.data_file.name,
                    self.data_file.storage,
                    using,
                ),
                using=using,
                robust=True,
            )

    @property
    def is_uploaded_form_csv(self):
        """Return whether this file is a CSV attachment on a form."""
        return (
            bool(self.data_file)
            and self.data_type == "media"
            and self.data_file_type == "text/csv"
            and self.content_type.model == XFORM_MODEL_NAME
        )

    def _store_gzip_copy(self, name, storage, using):
        """Publish a gzip companion after the original and its record commit."""
        current = MetaData.objects.using(using).filter(pk=self.pk, data_file=name)
        companion = f"{name}.gz"
        if not current.exists() or storage.exists(companion):
            return
        with storage.open(name, "rb") as source, SpooledTemporaryFile(
            max_size=settings.FILE_UPLOAD_MAX_MEMORY_SIZE
        ) as output:
            with gzip.GzipFile(
                filename="", fileobj=output, mode="wb", mtime=0
            ) as encoded:
                shutil.copyfileobj(source, encoded)
            output.seek(0)
            saved_name = _save_gzip_companion(storage, companion, File(output))
        if saved_name != companion:
            storage.delete(saved_name)
        elif not current.exists():
            pending = FormMediaGzipCleanup.objects.using(using)
            if (
                pending.filter(original_path=name).exists()
                or MetaData.objects.using(using).filter(pk=self.pk).exists()
            ):
                pending.get_or_create(original_path=name)
            else:
                storage.delete(saved_name)

    @property
    def hash(self):
        """
        Returns the md5 hash of the metadata file.
        """
        if self.file_hash is not None and self.file_hash != "":
            return self.file_hash

        return self.set_hash()

    def set_hash(self):
        """
        Returns the md5 hash of the metadata file.
        """
        if not self.data_file:
            return None

        file_exists = self.data_file.storage.exists(self.data_file.name)

        if (file_exists and self.data_file.name != "") or (
            not file_exists and self.data_file
        ):
            try:
                self.data_file.seek(os.SEEK_SET)
            except IOError:
                pass
            else:
                file_hash = hashlib.new(
                    "md5", self.data_file.read(), usedforsecurity=False
                ).hexdigest()
                self.file_hash = f"md5:{file_hash}"

                return self.file_hash

        return ""

    def soft_delete(self):
        """
        Mark the MetaData as soft deleted,
        by updating the deleted_at field.
        """
        soft_deletion_time = timezone.now()
        self.deleted_at = soft_deletion_time
        self.save()

    def restore(self):
        """
        Restore the MetaData by setting the deleted_at field to None.
        """
        self.deleted_at = None
        self.save()

    @staticmethod
    def public_link(content_object, data_value=None):
        """Returns the public link metadata."""
        data_type = "public_link"
        if data_value is False:
            data_value = "False"
        metadata = unique_type_for_form(content_object, data_type, data_value)
        # make text field a boolean
        return metadata and metadata.data_value == "True"

    @staticmethod
    def set_google_sheet_details(content_object, data_value=None):
        """Returns Google Sheet details metadata object."""
        data_type = GOOGLE_SHEET_DATA_TYPE
        return unique_type_for_form(content_object, data_type, data_value)

    @staticmethod
    def get_google_sheet_details(obj):
        """
        Converts a metadata google sheet value, which contains data that is
        pipe separated, to a dictionary e.g 'valueA a | valueB b' to
        { 'valueA': 'a', 'valueB': 'b'}
        :param content_object_pk: xform primary key
        :return dictionary containing google sheet details
        """
        if isinstance(obj, str):
            metadata_data_value = obj
        else:
            metadata = MetaData.objects.filter(
                object_id=obj, data_type=GOOGLE_SHEET_DATA_TYPE
            ).first()
            metadata_data_value = metadata and metadata.data_value

        if metadata_data_value:
            data_list = metadata_data_value.split("|")
            if data_list:
                # the data_list format is something like ['A a', 'B b c'] and
                # the list comprehension and dict cast results to
                # {'A': 'a', 'B': 'b c'}
                return dict([tuple(a.strip().split(" ", 1)) for a in data_list])

        return metadata_data_value

    @staticmethod
    def published_by_formbuilder(content_object, data_value=None):
        """
        Returns the metadata object where data_type is 'published_by_formbuilder'
        """
        data_type = "published_by_formbuilder"
        return unique_type_for_form(content_object, data_type, data_value)

    @staticmethod
    def enketo_url(content_object, data_value=None):
        """
        Returns the metadata object where data_type is 'enket_url'
        """
        data_type = "enketo_url"
        return unique_type_for_form(content_object, data_type, data_value)

    @staticmethod
    def enketo_preview_url(content_object, data_value=None):
        """
        Returns the metadata object where data_type is 'enketo_preview_url'
        """
        data_type = "enketo_preview_url"
        return unique_type_for_form(content_object, data_type, data_value)

    @staticmethod
    def enketo_single_submit_url(content_object, data_value=None):
        """
        Returns the metadata object where data_type is 'enketo_single_submit_url'
        """
        data_type = "enketo_single_submit_url"
        return unique_type_for_form(content_object, data_type, data_value)

    @staticmethod
    def form_license(content_object, data_value=None):
        """
        Returns the metadata object where data_type is 'form_license'
        """
        data_type = "form_license"
        obj = unique_type_for_form(content_object, data_type, data_value)

        return obj.data_value if obj else None

    @staticmethod
    def data_license(content_object, data_value=None):
        """
        Returns the metadata object where data_type is 'data_license'
        """
        data_type = "data_license"
        obj = unique_type_for_form(content_object, data_type, data_value)

        return obj.data_value if obj else None

    @staticmethod
    def source(content_object, data_value=None, data_file=None):
        """
        Returns the metadata object where data_type is 'source'
        """
        data_type = "source"
        return unique_type_for_form(content_object, data_type, data_value, data_file)

    @staticmethod
    def supporting_docs(content_object, data_file=None):
        """
        Returns the metadata object where data_type is 'supporting_doc'
        """
        data_type = "supporting_doc"
        if data_file:
            _store_validated_metadata_file(
                content_object,
                data_type,
                data_file,
                SUPPORTING_DOC_ALLOWED_EXTENSIONS,
                SUPPORTING_DOC_UPLOAD_CONTEXT,
            )

        return type_for_form(content_object, data_type)

    @staticmethod
    def media_upload(content_object, data_file=None, download=False):
        """
        Returns the metadata object where data_type is 'media'
        """
        data_type = "media"
        if data_file:
            _store_validated_metadata_file(
                content_object,
                data_type,
                data_file,
                FORM_MEDIA_ALLOWED_EXTENSIONS,
                FORM_MEDIA_UPLOAD_CONTEXT,
            )
        return media_resources(type_for_form(content_object, data_type), download)

    @staticmethod
    def media_add_uri(content_object, uri):
        """Add a uri as a media resource"""
        data_type = "media"

        if is_valid_url(uri):
            _media, _created = MetaData.objects.update_or_create(
                data_type=data_type,
                data_value=uri,
                defaults={
                    "content_object": content_object,
                },
            )

    @staticmethod
    def mapbox_layer_upload(content_object, data=None):
        """
        Returns the metadata object where data_type is 'mapbox_layer'
        """
        data_type = "mapbox_layer"
        if data and not MetaData.objects.filter(
            object_id=content_object.id, data_type="mapbox_layer"
        ):
            data_value = ""
            for key in data:
                data_value = data_value + data[key] + "||"

            content_type = ContentType.objects.get_for_model(content_object)
            mapbox_layer = MetaData(
                data_type=data_type,
                content_type=content_type,
                object_id=content_object.id,
                data_value=data_value,
            )
            mapbox_layer.save()
        if type_for_form(content_object, data_type):
            values = type_for_form(content_object, data_type)[0].data_value.split("||")
            data_values = {}
            data_values["map_name"] = values[0]
            data_values["link"] = values[1]
            data_values["attribution"] = values[2]
            data_values["id"] = type_for_form(content_object, data_type)[0].id
            return data_values

        return None

    @staticmethod
    def external_export(content_object, data_value=None):
        """
        Returns the metadata object where data_type is 'external_export'
        """
        data_type = "external_export"

        if data_value:
            content_type = ContentType.objects.get_for_model(content_object)
            result = MetaData(
                data_type=data_type,
                content_type=content_type,
                object_id=content_object.id,
                data_value=data_value,
            )
            result.save()
            return result

        return MetaData.objects.filter(
            object_id=content_object.id, data_type=data_type
        ).order_by("-id")

    @property
    def external_export_url(self):
        """
        Returns the external export URL
        """
        parts = self.data_value.split("|")

        return parts[1] if len(parts) > 1 else None

    @property
    def external_export_name(self):
        """
        Returns the external export name
        """
        parts = self.data_value.split("|")

        return parts[0] if len(parts) > 1 else None

    @property
    def external_export_template(self):
        """
        Returns the exxernal export, "XLS report", template
        """
        parts = self.data_value.split("|")

        return parts[1].replace("xls", "templates") if len(parts) > 1 else None

    @staticmethod
    def textit(content_object, data_value=None):
        """Add a textit auth token flow uuid and default contact uuid"""
        data_type = TEXTIT
        obj = unique_type_for_form(content_object, data_type, data_value)

        return obj and obj.data_value

    @staticmethod
    def textit_flow_details(content_object, data_value: str = ""):
        """
        Returns the metadata object where data_type is 'textit_details'
        """
        data_type = TEXTIT_DETAILS
        return unique_type_for_form(content_object, data_type, data_value)

    @property
    def is_linked_dataset(self):
        """
        Returns True if the metadata object is a linked dataset.
        """
        return isinstance(self.data_value, str) and (
            self.data_value.startswith("xform")
            or self.data_value.startswith("dataview")
            or self.data_value.startswith("entity_list")
        )

    @staticmethod
    def xform_meta_permission(content_object, data_value=None):
        """
        Returns the metadata object where data_type is 'xform_meta_perms'
        """
        data_type = XFORM_META_PERMS

        return unique_type_for_form(content_object, data_type, data_value)

    @staticmethod
    def submission_review(content_object, data_value=None):
        """
        Returns the metadata object where data_type is 'submission_review'
        """
        data_type = "submission_review"
        return unique_type_for_form(content_object, data_type, data_value)

    @staticmethod
    def instance_csv_imported_by(content_object, data_value=None):
        """
        Returns the metadata object where data_type is 'imported_via_csv_by'
        """
        data_type = "imported_via_csv_by"
        return unique_type_for_form(content_object, data_type, data_value)


# pylint: disable=unused-argument,invalid-name
def clear_cached_metadata_instance_object(
    sender, instance=None, created=False, **kwargs
):
    """
    Clear the cache for the metadata object.
    """
    xform_id = instance.object_id
    safe_cache_delete(f"{XFORM_METADATA_CACHE}{xform_id}")

    if instance.data_type == "media":
        safe_cache_delete(f"{XFORM_MANIFEST_CACHE}{xform_id}")

    if instance.data_type in (
        "enketo_url",
        "enketo_preview_url",
        "enketo_single_submit_url",
    ):
        safe_cache_delete(f"{ENKETO_URLS_CACHE}{xform_id}")
        safe_cache_delete(f"{ENKETO_URL_CACHE}{xform_id}")
        safe_cache_delete(f"{ENKETO_PREVIEW_URL_CACHE}{xform_id}")
        safe_cache_delete(f"{ENKETO_SINGLE_SUBMIT_URL_CACHE}{xform_id}")


def delete_form_csv_gzip_copy(sender, instance, using, **kwargs):
    """Remove the companion when its metadata record is permanently deleted."""
    if (
        not isinstance(instance.data_file.storage, FileSystemStorage)
        and instance.is_uploaded_form_csv
    ):
        transaction.on_commit(
            partial(instance.data_file.storage.delete, f"{instance.data_file.name}.gz"),
            using=using,
            robust=True,
        )


# pylint: disable=unused-argument
def update_attached_object(sender, instance=None, created=False, **kwargs):
    """
    Save the content_object attached to a MetaData instance.
    """
    if instance:
        instance.content_object.save()


# pylint: disable=too-many-locals
def generate_linked_dataset(sender, instance=None, created=False, **kwargs):
    """
    Generate dataset if the MetaData instance is a linked dataset.


    Improves download speed for follow up forms by generating
    the linked dataset export as soon as the MetaData is created and prior to
    the form download request.
    """
    # Avoid circular import
    export_tools = importlib.import_module("onadata.libs.utils.export_tools")
    api_export_tools = importlib.import_module("onadata.libs.utils.api_export_tools")
    viewer_tasks = importlib.import_module("onadata.apps.viewer.tasks")

    if created and instance.is_linked_dataset:
        export_type = api_export_tools.get_metadata_format(instance.data_value)
        export_metadata_options = export_tools.get_query_params_from_metadata(instance)
        export_request_options = {}

        if export_type == "csv":
            # For external CSV data in XLSForms, period is used as the group delimiter
            # and the repeat index tags are underscores
            export_request_options.update(
                {
                    "group_delimiter": ".",
                    "repeat_index_tags": ("_", "_"),
                }
            )

        export_options = {
            **export_tools.parse_request_export_options(export_request_options),
            **export_metadata_options,
            "dataview_pk": False,
        }
        xform = None
        entity_list = None

        if instance.data_value.startswith("xform"):
            _, xform_id, _ = instance.data_value.split()
            xform = XForm.objects.get(pk=xform_id)

        elif instance.data_value.startswith("dataview"):
            _, dataview_id, _ = instance.data_value.split()
            dataview = DataView.objects.get(pk=dataview_id)
            xform = dataview.xform
            export_options.update(export_tools.get_dataview_export_options(dataview))

        elif instance.data_value.startswith("entity_list"):
            _, elist_id, _ = instance.data_value.split()
            entity_list = EntityList.objects.get(pk=elist_id)

        if xform and export_tools.should_create_new_export(
            xform, export_type, export_options
        ):
            api_export_tools.create_export_async(
                xform, export_type, options=export_options
            )
        elif entity_list and export_tools.should_create_new_export(
            entity_list, export_type, {}, is_generic=True
        ):
            viewer_tasks.create_entity_list_export_async.delay(entity_list.pk)


post_save.connect(
    clear_cached_metadata_instance_object,
    sender=MetaData,
    dispatch_uid="clear_cached_metadata_instance_object",
)
post_save.connect(
    update_attached_object, sender=MetaData, dispatch_uid="update_attached_xform"
)
post_delete.connect(
    clear_cached_metadata_instance_object,
    sender=MetaData,
    dispatch_uid="clear_cached_metadata_instance_delete",
)
post_delete.connect(delete_form_csv_gzip_copy, sender=MetaData)
post_save.connect(
    generate_linked_dataset,
    sender=MetaData,
    dispatch_uid="generate_linked_dataset",
)

# -*- coding: utf-8 -*-
"""
Instance model class
"""

# pylint: disable=too-many-lines

import importlib
import logging
import math
from datetime import datetime
from functools import partial

from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.contrib.gis.db import models
from django.contrib.gis.geos import GeometryCollection, Point
from django.core.files.storage import storages
from django.db import connection, transaction
from django.db.models import Q
from django.db.models.signals import post_delete, post_save, pre_delete, pre_save
from django.urls import reverse
from django.utils import timezone
from django.utils.translation import gettext as _

from deprecated import deprecated
from multidb.pinning import use_master
from taggit.managers import TaggableManager

from onadata.apps.logger.models.submission_review import SubmissionReview
from onadata.apps.logger.models.survey_type import SurveyType
from onadata.apps.logger.models.xform import (
    XFORM_TITLE_LENGTH,
    XForm,
    clear_merged_dataset_caches,
)
from onadata.apps.logger.xform_instance_parser import (
    XFormInstanceParser,
    clean_and_parse_xml,
    get_uuid_from_xml,
    is_encrypted_submission,
)
from onadata.libs.data.query import get_numeric_fields
from onadata.libs.utils.cache_tools import (
    DATAVIEW_BBOX_CACHE,
    DATAVIEW_COUNT,
    IS_ORG,
    PROJ_NUM_DATASET_CACHE,
    PROJ_SUB_DATE_CACHE,
    PROJECT_DATE_MODIFIED_CACHE,
    XFORM_BBOX_CACHE,
    XFORM_COUNT,
    XFORM_DATA_VERSIONS,
    XFORM_SUBMISSION_COUNT_FOR_DAY,
    XFORM_SUBMISSION_COUNT_FOR_DAY_DATE,
    safe_cache_decr,
    safe_cache_delete,
    safe_cache_get,
    safe_cache_incr,
    safe_cache_set,
)
from onadata.libs.utils.common_tags import (
    ATTACHMENTS,
    BAMBOO_DATASET_ID,
    DATE_MODIFIED,
    DECRYPTION_ERROR,
    DELETEDAT,
    DURATION,
    EDITED,
    END,
    GEOLOCATION,
    ID,
    LAST_EDITED,
    LAST_EDITED_BY,
    MEDIA_ALL_RECEIVED,
    MEDIA_COUNT,
    NOTES,
    REVIEW_COMMENT,
    REVIEW_DATE,
    REVIEW_STATUS,
    START,
    STATUS,
    SUBMISSION_TIME,
    SUBMITTED_BY,
    TAGS,
    TOTAL_MEDIA,
    UUID,
    VERSION,
    XFORM_ID,
    XFORM_ID_STRING,
)
from onadata.libs.utils.common_tools import get_abbreviated_xpath
from onadata.libs.utils.dict_tools import get_values_matching_key
from onadata.libs.utils.model_tools import queryset_iterator, set_uuid
from onadata.libs.utils.timing import calculate_duration

logger = logging.getLogger(__name__)

# pylint: disable=invalid-name
User = get_user_model()
storage = storages["default"]


def get_attachment_url(attachment, suffix=None):
    """
    Returns the attachment URL for a given suffix
    """
    kwargs = {"pk": attachment.pk}
    url = (
        f"{reverse('files-detail', kwargs=kwargs)}"
        f"?filename={attachment.media_file.name}"
    )
    if suffix:
        url += f"&suffix={suffix}"

    return url


def _get_attachments_from_instance(instance):
    attachments = []
    for item in instance.attachments.filter(deleted_at__isnull=True):
        attachment = {}
        attachment["download_url"] = get_attachment_url(item)
        attachment["small_download_url"] = get_attachment_url(item, "small")
        attachment["medium_download_url"] = get_attachment_url(item, "medium")
        attachment["mimetype"] = item.mimetype
        attachment["filename"] = item.media_file.name
        attachment["name"] = item.name
        attachment["instance"] = item.instance.pk
        attachment["xform"] = instance.xform.id
        attachment["id"] = item.id
        attachments.append(attachment)

    return attachments


def _get_tag_or_element_type_xpath(xform, tag):
    elems = xform.get_survey_elements_of_type(tag)

    return get_abbreviated_xpath(elems[0].get_xpath()) if elems else tag


class FormInactiveError(Exception):
    """Exception class for inactive forms"""

    def __str__(self):
        return _("Form is inactive")


class FormIsMergedDatasetError(Exception):
    """Exception class for merged datasets"""

    def __str__(self):
        return _("Submissions are not allowed on merged datasets.")


def numeric_checker(string_value):
    """
    Checks if a ``string_value`` is a numeric value.
    """
    try:
        return int(string_value)
    except ValueError:
        try:
            value = float(string_value)
        except ValueError:
            pass
        else:
            return 0 if math.isnan(value) else value

    return string_value


# need to establish id_string of the xform before we run get_dict since
# we now rely on data dictionary to parse the xml


def get_id_string_from_xml_str(xml_str):
    """
    Parses an XML ``xml_str`` and returns the top level id string.
    """
    xml_obj = clean_and_parse_xml(xml_str)
    root_node = xml_obj.documentElement
    id_string = root_node.getAttribute("id")

    if not id_string:
        # may be hidden in submission/data/id_string
        elems = root_node.getElementsByTagName("data")

        for data in elems:
            id_string = data.childNodes[0].getAttribute("id")

            if id_string:
                break

    return id_string


def now():
    """Returns current timestamp via timezone.now()."""
    return timezone.now()


def _update_submission_count_for_today(
    form_id: int, incr: bool = True, date_created=None
):
    # Track submissions made today
    current_date = timezone.localdate().isoformat()
    date_cache_key = f"{XFORM_SUBMISSION_COUNT_FOR_DAY_DATE}{form_id}"
    count_cache_key = f"{XFORM_SUBMISSION_COUNT_FOR_DAY}{form_id}"

    if not safe_cache_get(date_cache_key) == current_date:
        safe_cache_set(date_cache_key, current_date, 86400)

    if date_created:
        date_created = (
            date_created.astimezone(timezone.get_current_timezone()).date().isoformat()
        )

    current_count = safe_cache_get(count_cache_key)
    if not current_count and incr:
        safe_cache_set(count_cache_key, 1, 86400)
    elif incr:
        safe_cache_incr(count_cache_key)
    elif current_count and current_count > 0 and date_created == current_date:
        safe_cache_decr(count_cache_key)


def invalidate_bbox_cache(xform_id):
    """Bust cached bbox responses affected by a change to ``xform_id``.

    Clears the form's own bbox plus every DataView whose extent includes this
    xform, so the next request recomputes from current rows. Run from the Instance
    signals on submission create, edit, and delete.
    """
    # pylint: disable=import-outside-toplevel
    from onadata.apps.logger.models.data_view import DataView

    safe_cache_delete(f"{XFORM_BBOX_CACHE}{xform_id}")

    dataview_ids = DataView.objects.filter(xform_id=xform_id).values_list(
        "pk", flat=True
    )
    for dataview_id in dataview_ids:
        safe_cache_delete(f"{DATAVIEW_BBOX_CACHE}{dataview_id}")


def clear_merged_dataset_caches_on_commit(xform_id):
    """Clears the caches of the merged datasets that include ``xform_id``.

    Waits for the commit because a read before it would cache the old values. A
    failed clear is logged rather than raised, because a task retried after the
    commit would count its submission again.
    """
    # pylint: disable=import-outside-toplevel
    from onadata.apps.logger.models.merged_xform import MergedXForm

    def clear_caches():
        merged_ids = MergedXForm.objects.filter(xforms__pk=xform_id).values_list(
            "pk", flat=True
        )
        for merged_id in merged_ids:
            clear_merged_dataset_caches(merged_id)

    transaction.on_commit(clear_caches, robust=True)


def update_xform_submission_count(instance):
    """Updates the XForm submissions count on a new submission being created."""
    with transaction.atomic():
        # update xform.num_of_submissions
        cursor = connection.cursor()
        sql = (
            "UPDATE logger_xform SET "
            "num_of_submissions = num_of_submissions + 1, "
            "last_submission_time = %s "
            "WHERE id = %s"
        )
        params = [instance.date_created, instance.xform_id]

        # update user profile.num_of_submissions
        cursor.execute(sql, params)
        sql = (
            "UPDATE main_userprofile SET "
            "num_of_submissions = num_of_submissions + 1 "
            "WHERE user_id = %s"
        )
        cursor.execute(sql, [instance.xform.user_id])

    # Track submissions made today
    _update_submission_count_for_today(instance.xform_id)

    safe_cache_delete(f"{XFORM_DATA_VERSIONS}{instance.xform_id}")
    safe_cache_delete(f"{DATAVIEW_COUNT}{instance.xform_id}")
    # A read before the commit would cache the old count, and a cached 0 is trusted.
    transaction.on_commit(
        partial(safe_cache_delete, f"{XFORM_COUNT}{instance.xform_id}")
    )
    clear_merged_dataset_caches_on_commit(instance.xform_id)
    # Clear project cache
    # pylint: disable=import-outside-toplevel
    from onadata.apps.logger.models.xform import clear_project_cache

    clear_project_cache(instance.xform.project_id)


def _update_xform_submission_count_delete(instance):
    """Updates the XForm submissions count on deletion of a submission."""
    with transaction.atomic():
        try:
            xform = XForm.objects.select_for_update().get(pk=instance.xform.pk)
        except XForm.DoesNotExist:
            pass
        else:
            xform.num_of_submissions -= 1

            xform.num_of_submissions = max(xform.num_of_submissions, 0)
            xform.save(update_fields=["num_of_submissions"])
            profile_qs = User.profile.get_queryset()
            try:
                profile = profile_qs.select_for_update().get(pk=xform.user.profile.pk)
            except profile_qs.model.DoesNotExist:
                pass
            else:
                profile.num_of_submissions -= 1
                profile.num_of_submissions = max(profile.num_of_submissions, 0)
                profile.save()

    # Track submissions made today
    _update_submission_count_for_today(
        xform.id, incr=False, date_created=instance.date_created
    )

    for cache_prefix in [PROJ_NUM_DATASET_CACHE, PROJ_SUB_DATE_CACHE]:
        safe_cache_delete(f"{cache_prefix}{xform.project.pk}")

    safe_cache_delete(f"{IS_ORG}{xform.pk}")
    safe_cache_delete(f"{XFORM_DATA_VERSIONS}{xform.pk}")
    safe_cache_delete(f"{DATAVIEW_COUNT}{xform.pk}")
    safe_cache_delete(f"{XFORM_COUNT}{xform.pk}")

    # Bust bbox caches so a removed submission no longer counts toward extent.
    invalidate_bbox_cache(xform.pk)


# pylint: disable=unused-argument
@use_master
def decr_xform_num_of_submissions_on_hard_delete(sender, instance, **kwargs):
    """Decrement XForm `num_of_submissions` counter on Instance hard delete"""
    _update_xform_submission_count_delete(instance)


def _is_instance_soft_deleted(sender, instance):
    """Check if an Instance was soft deleted"""
    if not instance.pk or instance.deleted_at is None:
        return False

    try:
        old_instance = sender.objects.get(pk=instance.pk)
    except sender.DoesNotExist:
        return False

    return old_instance.deleted_at is None and instance.deleted_at is not None


@use_master
def decr_xform_num_of_submissions_on_soft_delete(sender, instance, **kwargs):
    """Decrement XForm `num_of_submissions` counter on Instance soft delete"""
    if not _is_instance_soft_deleted(sender, instance):
        return

    _update_xform_submission_count_delete(instance)


def _update_geopoints(instance):
    if (
        instance.xform.instances.filter(deleted_at__isnull=True)
        .exclude(geom=None)
        .count()
        < 1
    ):
        if instance.xform.polygon_xpaths() or instance.xform.geotrace_xpaths():
            instance.xform.instances_with_geopoints = True
        else:
            instance.xform.instances_with_geopoints = False
        instance.xform.save()


@use_master
def update_geopoints_on_hard_delete(sender, instance, **kwargs):
    """Update geopoints on Instance hard delete"""
    _update_geopoints(instance)


def save_full_json(instance, include_related=True):
    """Save full json dict

    Args:
        include_related (bool): Whether to include related objects
    """
    json = instance.get_full_dict(include_related)

    # Preserve dynamic metadata fields if present
    if (
        instance.decryption_status
        in (
            Instance.DecryptionStatus.PENDING,
            Instance.DecryptionStatus.IN_PROGRESS,
            Instance.DecryptionStatus.FAILED,
        )
        and instance.json.get(DECRYPTION_ERROR) is not None
    ):
        json[DECRYPTION_ERROR] = instance.json[DECRYPTION_ERROR]

    # Skip the write if the XML changed since the instance was loaded, such as
    # when it was decrypted meanwhile, so stale json does not overwrite newer json
    Instance.objects.filter(pk=instance.pk, checksum=instance.checksum).update(
        json=json
    )


def update_project_date_modified(instance):
    """Update the project's date_modified

    Changes the etag value of the projects endpoint.
    """
    # update the date modified field of the project which will change
    # the etag value of the projects endpoint
    timeout = getattr(settings, "PROJECT_IDS_CACHE_TIMEOUT", 3600)
    project_id = instance.xform.project_id

    # Log project id and date motified in cache with timeout
    project_ids = safe_cache_get(PROJECT_DATE_MODIFIED_CACHE, {})
    project_ids[project_id] = instance.date_modified
    safe_cache_set(PROJECT_DATE_MODIFIED_CACHE, project_ids, timeout=timeout)


def convert_to_serializable_date(date):
    """Returns the ISO format of a date object if it has the attribute 'isoformat'."""
    if hasattr(date, "isoformat"):
        return date.isoformat()

    return date


class InstanceBaseClass:
    """Interface of functions for Instance and InstanceHistory model"""

    @property
    def point(self):
        """Returns the Point of the first geom if it is a collection."""
        geom_collection = self.geom

        if geom_collection and geom_collection.num_points:
            return geom_collection[0]
        return self.geom

    def numeric_converter(self, json_dict, numeric_fields=None):
        """Converts strings in a python object ``json_dict`` to their numeric value."""
        if numeric_fields is None:
            # pylint: disable=no-member
            numeric_fields = get_numeric_fields(self.xform)
        for key, value in json_dict.items():
            if isinstance(value, str) and key in numeric_fields:
                json_dict[key] = numeric_checker(value)
            elif isinstance(value, dict):
                json_dict[key] = self.numeric_converter(value, numeric_fields)
            elif isinstance(value, list):
                for k, v in enumerate(value):
                    if isinstance(v, str) and key in numeric_fields:
                        json_dict[key] = numeric_checker(v)
                    elif isinstance(v, dict):
                        value[k] = self.numeric_converter(v, numeric_fields)
        return json_dict

    def _set_geom(self):
        # pylint: disable=no-member
        xform = self.xform
        geo_xpaths = xform.geopoint_xpaths()
        doc = self.get_dict()
        points = []

        if geo_xpaths:
            for xpath in geo_xpaths:
                for gps in get_values_matching_key(doc, xpath):
                    try:
                        geometry = [float(s) for s in gps.split()]
                        lat, lng = geometry[0:2]
                        points.append(Point(lng, lat))
                    except ValueError:
                        return

            if not xform.instances_with_geopoints and points:
                xform.instances_with_geopoints = True
                xform.save()

            # pylint: disable=attribute-defined-outside-init
            if points:
                self.geom = GeometryCollection(points)
            else:
                self.geom = None

    def get_full_dict(self, include_related=True):
        """Returns the submission XML as a python dictionary object

        Include metadata

        Args:
            include_related (bool): Whether to include related objects
            or not
        """
        # Get latest dict
        doc = self.get_dict()
        # Update dict
        geopoint = [self.point.y, self.point.x] if self.point else [None, None]
        doc.update(
            {
                UUID: self.uuid,
                BAMBOO_DATASET_ID: self.xform.bamboo_dataset,
                STATUS: self.status,
                VERSION: self.version,
                DURATION: self.get_duration(),
                XFORM_ID_STRING: self._parser.get_xform_id_string(),
                XFORM_ID: self.xform.pk,
                GEOLOCATION: geopoint,
                SUBMITTED_BY: self.user.username if self.user else None,
                DATE_MODIFIED: self.date_modified.isoformat(),
                SUBMISSION_TIME: self.date_created.isoformat(),
                TOTAL_MEDIA: self.total_media,
                MEDIA_COUNT: self.media_count,
                MEDIA_ALL_RECEIVED: self.media_all_received,
            }
        )

        if isinstance(self.deleted_at, datetime):
            doc[DELETEDAT] = self.deleted_at.isoformat()

        if hasattr(self, "last_edited"):
            edited = self.last_edited is not None
        else:
            edited = False

        doc[EDITED] = edited

        last_edited_by = None
        if hasattr(self, "last_edited_by"):
            last_edited_by = self.last_edited_by

        doc[LAST_EDITED_BY] = (
            last_edited_by.username if last_edited_by is not None else None
        )

        if edited:
            doc.update({LAST_EDITED: convert_to_serializable_date(self.last_edited)})

        if self.id:
            doc[ID] = self.id

            if include_related:
                doc.update(
                    {
                        ATTACHMENTS: _get_attachments_from_instance(self),
                        TAGS: list(self.tags.names()),
                        NOTES: self.get_notes(),
                    }
                )

                for osm in self.osm_data.all():
                    doc.update(osm.get_tags_with_prefix())

                # pylint: disable=no-member
                if self.has_a_review:
                    review = self.get_latest_review()

                    if review:
                        doc[REVIEW_STATUS] = review.status
                        doc[REVIEW_DATE] = review.date_created.isoformat()

                        if review.get_note_text():
                            doc[REVIEW_COMMENT] = review.get_note_text()

        return doc

    def _set_parser(self):
        if not hasattr(self, "_parser"):
            # pylint: disable=no-member
            # pylint: disable=attribute-defined-outside-init
            self._parser = XFormInstanceParser(self.xml, self.xform)

    def _set_survey_type(self):
        # pylint: disable=attribute-defined-outside-init
        self.survey_type, _created = SurveyType.objects.get_or_create(
            slug=self.get_root_node_name()
        )

    def _set_uuid(self):
        # pylint: disable=no-member,attribute-defined-outside-init
        # pylint: disable=access-member-before-definition
        if self.xml and not self.uuid:
            # pylint: disable=no-member
            uuid = get_uuid_from_xml(self.xml)
            if uuid is not None:
                self.uuid = uuid
        set_uuid(self)

    def get(self, abbreviated_xpath):
        """Returns the XML element at the ``abbreviated_xpath``."""
        self._set_parser()
        return self._parser.get(abbreviated_xpath)

    # pylint: disable=unused-argument
    def get_dict(self, force_new=False, flat=True):
        """Return a python object representation of this instance's XML."""
        self._set_parser()

        instance_dict = (
            self._parser.get_flat_dict_with_attributes()
            if flat
            else self._parser.to_dict()
        )
        return self.numeric_converter(instance_dict)

    def get_notes(self):
        """Returns a list of notes."""
        # pylint: disable=no-member
        return [note.get_data() for note in self.notes.all()]

    @deprecated(version="2.5.3", reason="Deprecated in favour of `get_latest_review`")
    def get_review_status_and_comment(self):
        """
        Return a tuple of review status and comment.
        """
        try:
            # pylint: disable=no-member
            status = self.reviews.latest("date_modified").status
            comment = self.reviews.latest("date_modified").get_note_text()
            return status, comment
        except SubmissionReview.DoesNotExist:
            return None

    def get_root_node(self):
        """Returns the XML submission's root node."""
        self._set_parser()
        return self._parser.get_root_node()

    def get_root_node_name(self):
        """Returns the XML submission's root node name."""
        self._set_parser()
        return self._parser.get_root_node_name()

    def get_duration(self):
        """Returns the duration between the `start` and `end` questions of a form."""
        data = self.get_dict()
        # pylint: disable=no-member
        start_name = _get_tag_or_element_type_xpath(self.xform, START)
        end_name = _get_tag_or_element_type_xpath(self.xform, END)
        start_time, end_time = data.get(start_name), data.get(end_name)

        return calculate_duration(start_time, end_time)

    def get_latest_review(self):
        """
        Returns the latest review.
        Used in favour of `get_review_status_and_comment`.
        """
        try:
            # pylint: disable=no-member
            return self.reviews.latest("date_modified")
        except SubmissionReview.DoesNotExist:
            return None


# pylint: disable=too-many-instance-attributes
class Instance(models.Model, InstanceBaseClass):
    """
    Model representing a single submission to an XForm
    """

    class DecryptionStatus(models.TextChoices):  # pylint: disable=too-many-ancestors
        UNMANAGED = "unmanaged", _("Does not use managed keys")
        PENDING = "pending", _("Pending decryption")
        IN_PROGRESS = "in_progress", _("Decryption in progress")
        SUCCESS = "success", _("Decryption successful")
        FAILED = "failed", _("Decryption failed")

    class ValidationStatus(models.TextChoices):  # pylint: disable=too-many-ancestors
        VALID = "valid", _("Content matches its signature")
        NOT_VALID = "not_valid", _("Content does not match its signature")
        NOT_VALIDATED = "not_validated", _("No signature to check against")

    json = models.JSONField(default=dict, null=False)
    xml = models.TextField()
    user = models.ForeignKey(
        User, related_name="instances", null=True, on_delete=models.SET_NULL
    )
    xform = models.ForeignKey(
        "logger.XForm", null=False, related_name="instances", on_delete=models.CASCADE
    )
    survey_type = models.ForeignKey("logger.SurveyType", on_delete=models.PROTECT)
    # shows when we first received this instance
    date_created = models.DateTimeField(
        default=now,
        editable=False,
        blank=True,
    )
    # this will end up representing "date last parsed"
    date_modified = models.DateTimeField(
        default=now,
        editable=False,
        blank=True,
    )
    # this will end up representing "date instance was deleted"
    deleted_at = models.DateTimeField(null=True, default=None)
    deleted_by = models.ForeignKey(
        User, related_name="deleted_instances", null=True, on_delete=models.SET_NULL
    )

    # this will be edited when we need to create a new InstanceHistory object
    last_edited = models.DateTimeField(null=True, default=None)
    last_edited_by = models.ForeignKey(
        User, related_name="edited_instances", null=True, on_delete=models.SET_NULL
    )

    # ODK keeps track of three statuses for an instance:
    # incomplete, submitted, complete
    # we add the following additional statuses:
    # - submitted_via_web
    # - imported_via_csv
    status = models.CharField(max_length=20, default="submitted_via_web")
    uuid = models.CharField(max_length=249, default="", db_index=True)
    version = models.CharField(max_length=XFORM_TITLE_LENGTH, null=True)

    # store a geographic objects associated with this instance
    geom = models.GeometryCollectionField(null=True)

    # Keep track of whether all media attachments have been received
    media_all_received = models.BooleanField(
        _("Received All Media Attachemts"), null=True, default=True
    )
    total_media = models.PositiveIntegerField(
        _("Total Media Attachments"), null=True, default=0
    )
    media_count = models.PositiveIntegerField(
        _("Received Media Attachments"), null=True, default=0
    )
    checksum = models.CharField(max_length=64, null=True, blank=True, db_index=True)
    # Keep track of submission reviews, only query reviews if True
    has_a_review = models.BooleanField(_("has_a_review"), default=False)
    is_encrypted = models.BooleanField(default=False)
    decryption_status = models.CharField(
        max_length=20,
        choices=DecryptionStatus.choices,
        default=DecryptionStatus.UNMANAGED,
    )
    validation_status = models.CharField(
        max_length=20,
        choices=ValidationStatus.choices,
        null=True,
        default=None,
        help_text=_(
            "Outcome of checking a decrypted submission against the signature "
            "it was submitted with. Null if the submission was never decrypted."
        ),
    )

    tags = TaggableManager()

    class Meta:
        app_label = "logger"
        unique_together = ("xform", "uuid")
        # Adding a standalone last_edited index reintroduces the scan this
        # (user, date_created) one fixes. Pair it with (last_edited_by,
        # last_edited).
        indexes = [
            models.Index(fields=["date_created"]),
            models.Index(fields=["date_modified"]),
            models.Index(fields=["deleted_at"]),
            models.Index(fields=["xform_id", "id"]),
            models.Index(fields=["decryption_status"]),
            models.Index(fields=["xform_id", "date_created"]),
            models.Index(fields=["xform_id", "date_modified"]),
            models.Index(fields=["xform_id", "last_edited"]),
            models.Index(fields=["user", "date_created"]),
            models.Index(
                fields=["validation_status"],
                condition=Q(validation_status__isnull=False),
                name="logger_inst_validat_6ae220_idx",
            ),
        ]

    @classmethod
    def set_deleted_at(cls, instance_id, deleted_at=timezone.now(), user=None):
        """Set's the timestamp when a submission was deleted."""
        try:
            instance = cls.objects.get(id=instance_id)
        except cls.DoesNotExist:
            pass
        else:
            instance.set_deleted(deleted_at, user)

    def _check_active(self, force):
        """Check that form is active and raise exception if not.

        :param force: Ignore restrictions on saving.
        """
        # pylint: disable=no-member
        if not force and self.xform and not self.xform.downloadable:
            raise FormInactiveError()

    def _check_is_merged_dataset(self):
        """Check for merged datasets.

        Raises an exception to prevent datasubmissions
        """
        # pylint: disable=no-member
        if self.xform and self.xform.is_merged_dataset:
            raise FormIsMergedDatasetError()

    def _set_encryption_status(self):
        """Sets the encryption status"""
        if self.check_encrypted():
            self.is_encrypted = True

            if self._state.adding and self.xform.is_was_managed:
                self.decryption_status = Instance.DecryptionStatus.PENDING
        else:
            self.is_encrypted = False

    def get_expected_media(self):
        """
        Returns a list of expected media files from the submission data.
        """
        if not hasattr(self, "_expected_media"):
            # pylint: disable=no-member
            data = self.get_dict()
            media_list = []
            if "encryptedXmlFile" in data and (
                self.xform.encrypted or self.xform.is_was_managed
            ):
                media_list.append(data["encryptedXmlFile"])
                if "media" in data:
                    # pylint: disable=no-member
                    media_list.extend([i["media/file"] for i in data["media"]])
            else:
                media_xpaths = (
                    self.xform.get_media_survey_xpaths()
                    + self.xform.get_osm_survey_xpaths()
                )
                for media_xpath in media_xpaths:
                    media_list.extend(get_values_matching_key(data, media_xpath))
            # pylint: disable=attribute-defined-outside-init
            self._expected_media = list(set(media_list))

        return self._expected_media

    def check_encrypted(self) -> bool:
        """Checks if submission XML is encrypted."""
        return is_encrypted_submission(self.xml)

    @property
    def num_of_media(self):
        """
        Returns number of media attachments expected in the submission.
        """
        if not hasattr(self, "_num_of_media"):
            # pylint: disable=attribute-defined-outside-init
            self._num_of_media = len(self.get_expected_media())

        return self._num_of_media

    @property
    def attachments_count(self):
        """Returns the number of attachments a submission has."""
        return (
            self.attachments.filter(name__in=self.get_expected_media())
            .distinct("name")
            .order_by("name")
            .count()
        )

    # pylint: disable=arguments-differ
    def save(self, *args, **kwargs):
        force = kwargs.get("force")
        self.date_modified = now()
        update_fields = kwargs.get("update_fields")
        if update_fields is not None:
            update_fields = frozenset(update_fields)
            kwargs["update_fields"] = update_fields
        if update_fields is None or "version" in update_fields:
            self.version = self.get_dict().get(VERSION, self.xform.version)

        if force:
            del kwargs["force"]

        self._check_is_merged_dataset()
        self._check_active(force)
        if update_fields is None or "geom" in update_fields:
            self._set_geom()
        self._set_survey_type()
        self._set_uuid()
        self._set_encryption_status()

        super().save(*args, **kwargs)

    # pylint: disable=no-member
    def set_deleted(self, deleted_at=timezone.now(), user=None):
        """Set the timestamp and user when a submission is deleted."""
        if user:
            self.deleted_by = user
        self.deleted_at = deleted_at
        self.save()
        # force submission count re-calculation
        self.xform.submission_count(force_update=True)
        self.parsed_instance.save()

    def soft_delete_attachments(self, user=None):
        """
        Soft deletes an attachment by adding a deleted_at timestamp.
        """
        queryset = self.attachments.filter(
            ~Q(name__in=self.get_expected_media()), deleted_at__isnull=True
        )
        kwargs = {"deleted_at": timezone.now()}
        if user:
            kwargs.update({"deleted_by": user})
        queryset.update(**kwargs)


# pylint: disable=unused-argument
@use_master
def post_save_submission(sender, instance=None, created=False, **kwargs):
    """Update XForm, Project, JSON field

    - XForm submission count & instances_with_geopoints field
    - Project date modified
    - Update the submission JSON field data. We save the full_json in
        post_save signal because some implementations in get_full_dict
        require the id to be available
    """
    # Saving the form in _update_geopoints locks it. Skip the check when a
    # partial save changes neither deleted_at nor geom.
    update_fields = kwargs.get("update_fields")
    if instance.deleted_at is not None and (
        update_fields is None or {"deleted_at", "geom"}.intersection(update_fields)
    ):
        _update_geopoints(instance)

    # Avoid cyclic dependency errors
    logger_tasks = importlib.import_module("onadata.apps.logger.tasks")
    auto_decrypt = (
        getattr(settings, "KMS_AUTO_DECRYPT_INSTANCE", False)
        and instance.xform.is_was_managed
        and instance.is_encrypted
        and instance.media_all_received
    )

    if (
        hasattr(settings, "ASYNC_POST_SUBMISSION_PROCESSING_ENABLED")
        and settings.ASYNC_POST_SUBMISSION_PROCESSING_ENABLED
    ):
        # We first save metadata data without related objects
        # (metadata from non-performance intensive tasks) first since we
        # do not know when the async processing will complete
        save_full_json(instance, False)

        if created:
            transaction.on_commit(
                lambda: logger_tasks.update_xform_submission_count_async.apply_async(
                    args=[instance.pk]
                )
            )

        if auto_decrypt:
            # Decryption saves the instance again, which queues the json task
            # once the XML is decrypted. Queuing it here as well lets a task
            # that loaded the encrypted XML overwrite the decrypted json.
            transaction.on_commit(
                lambda: logger_tasks.decrypt_instance_async.delay(instance.pk)
            )
        else:
            transaction.on_commit(
                lambda: logger_tasks.save_full_json_async.apply_async(
                    args=[instance.pk]
                )
            )
            transaction.on_commit(
                lambda: logger_tasks.update_project_date_modified_async.apply_async(
                    args=[instance.pk]
                )
            )

    else:
        if created:
            update_xform_submission_count(instance)

        save_full_json(instance)
        update_project_date_modified(instance)

        if auto_decrypt:
            transaction.on_commit(
                lambda: logger_tasks.decrypt_instance_async.delay(instance.pk)
            )

    # Bust bbox caches so the next map-fit request reflects this submission's
    # geom, whether it was just created or edited.
    invalidate_bbox_cache(instance.xform_id)
    if not created:
        # Here rather than in the soft delete pre_save receiver, which with no
        # transaction would clear before the row is written. A new submission
        # clears these once its count is updated.
        clear_merged_dataset_caches_on_commit(instance.xform_id)


# pylint: disable=unused-argument
@use_master
def permanently_delete_attachments(sender, instance=None, created=False, **kwargs):
    if instance:
        attachments = instance.attachments.all()
        for attachment in queryset_iterator(attachments):
            # pylint: disable=expression-not-assigned
            storage.exists(attachment.media_file.name) and storage.delete(
                attachment.media_file.name
            )


@use_master
def soft_delete_attachments_on_soft_delete(sender, instance, **kwargs):
    """Soft delete attachments on Instance soft delete"""
    if not _is_instance_soft_deleted(sender, instance):
        return

    instance.attachments.filter(deleted_at__isnull=True).update(
        deleted_at=instance.deleted_at, deleted_by=instance.deleted_by
    )


def _decr_xform_num_of_decrypted_submissions(instance: Instance):
    """Decrement XForm `num_of_decrypted_submissions` counter"""
    # Avoid cyclic dependency errors
    logger_tasks = importlib.import_module("onadata.apps.logger.tasks")

    transaction.on_commit(
        lambda: logger_tasks.adjust_xform_num_of_decrypted_submissions_async.delay(
            instance.xform_id, delta=-1
        )
    )


def decr_xform_num_of_decrypted_submissions_on_hard_delete(sender, instance, **kwargs):
    """Decrement XForm `num_of_decrypted_submissions` counter on Instance hard delete"""
    _decr_xform_num_of_decrypted_submissions(instance)


def decr_xform_num_of_decrypted_submissions_on_soft_delete(sender, instance, **kwargs):
    """Decrement XForm `num_of_decrypted_submissions` counter on Instance soft delete"""
    if not instance.pk or instance.deleted_at is None:
        return

    try:
        old_instance = sender.objects.get(pk=instance.pk)
    except sender.DoesNotExist:
        return

    if old_instance.deleted_at is None and instance.deleted_at is not None:
        # Instance was soft deleted
        _decr_xform_num_of_decrypted_submissions(instance)


post_save.connect(
    post_save_submission, sender=Instance, dispatch_uid="post_save_submission"
)

post_delete.connect(
    decr_xform_num_of_submissions_on_hard_delete,
    sender=Instance,
    dispatch_uid="decr_xform_num_of_submissions_on_hard_delete",
)

post_delete.connect(
    update_geopoints_on_hard_delete,
    sender=Instance,
    dispatch_uid="update_geopoints_on_hard_delete",
)

pre_delete.connect(
    permanently_delete_attachments,
    sender=Instance,
    dispatch_uid="permanently_delete_attachments",
)


pre_save.connect(
    decr_xform_num_of_submissions_on_soft_delete,
    sender=Instance,
    dispatch_uid="decr_xform_num_of_submissions_on_soft_delete",
)

pre_save.connect(
    soft_delete_attachments_on_soft_delete,
    sender=Instance,
    dispatch_uid="soft_delete_attachments_on_soft_delete",
)

post_delete.connect(
    decr_xform_num_of_decrypted_submissions_on_hard_delete,
    sender=Instance,
    dispatch_uid="decr_xform_num_of_decrypted_submissions_on_hard_delete",
)

pre_save.connect(
    decr_xform_num_of_decrypted_submissions_on_soft_delete,
    sender=Instance,
    dispatch_uid="decr_xform_num_of_decrypted_submissions_on_soft_delete",
)


def create_or_update_entity(sender, instance, created=False, **kwargs):
    """Create or update an Entity after Instance saved"""
    update_fields = kwargs.get("update_fields")

    if update_fields is not None and "xml" not in update_fields:
        return

    # Avoid cyclic dependency errors
    meta_data = importlib.import_module("onadata.apps.main.models.meta_data")
    entities_utils = importlib.import_module("onadata.libs.utils.entities_utils")

    content_type = ContentType.objects.get_for_model(instance.xform)
    is_review_enabled = meta_data.MetaData.objects.filter(
        content_type=content_type,
        object_id=instance.xform.id,
        data_type="submission_review",
        data_value="true",
    ).exists()
    should_create_or_update = False

    if not is_review_enabled:
        should_create_or_update = True

    else:
        if not created:
            is_review_approved = SubmissionReview.objects.filter(
                instance_id=instance.id,
                status=SubmissionReview.APPROVED,
                deleted_at__isnull=True,
            ).exists()
            should_create_or_update = is_review_approved

    if should_create_or_update:
        entities_utils.create_or_update_entity_from_instance(instance)


post_save.connect(
    create_or_update_entity, sender=Instance, dispatch_uid="create_or_update_entity"
)


class InstanceHistory(models.Model, InstanceBaseClass):
    """Stores deleted submission XML to maintain a history of edits."""

    xform_instance = models.ForeignKey(
        Instance, related_name="submission_history", on_delete=models.CASCADE
    )
    user = models.ForeignKey(User, null=True, on_delete=models.CASCADE)

    xml = models.TextField()
    # old instance id
    uuid = models.CharField(max_length=249, default="", db_index=True)

    date_created = models.DateTimeField(auto_now_add=True)
    date_modified = models.DateTimeField(auto_now=True)
    submission_date = models.DateTimeField(null=True, default=None)
    geom = models.GeometryCollectionField(null=True)
    checksum = models.CharField(max_length=64, null=True, blank=True, db_index=True)

    class Meta:
        app_label = "logger"
        indexes = [
            models.Index(fields=["checksum"]),
            models.Index(fields=["uuid"]),
        ]

    @property
    def xform(self):
        """Returns the XForm object linked to this submission."""
        return self.xform_instance.xform

    @property
    def attachments(self):
        """Returns the attachments linked to this submission."""
        return self.xform_instance.attachments.all()

    @property
    def json(self):
        """Returns the XML submission as a python dictionary object."""
        return self.get_full_dict()

    @property
    def status(self):
        """Returns the submission's status"""
        return self.xform_instance.status

    @property
    def tags(self):
        """Returns the tags linked to the submission."""
        return self.xform_instance.tags

    @property
    def notes(self):
        """Returns the notes attached to the submission."""
        return self.xform_instance.notes.all()

    @property
    def reviews(self):
        """Returns the submission reviews."""
        return self.xform_instance.reviews.all()

    @property
    def version(self):
        """Returns the XForm verison for the submission."""
        return self.xform_instance.version

    @property
    def osm_data(self):
        """Returns the OSM data for the submission."""
        return self.xform_instance.osm_data

    @property
    def deleted_at(self):
        """Mutes the deleted_at method for the history record."""
        return None

    @property
    def total_media(self):
        """Returns the number of attachments linked to submission."""
        return self.xform_instance.total_media

    @property
    def has_a_review(self):
        """Returns the value of a submission.has_a_review."""
        return self.xform_instance.has_a_review

    @property
    def media_count(self):
        """Returns the number of media attached to the submission."""
        return self.xform_instance.media_count

    @property
    def media_all_received(self):
        """Returns the value of the submission.media_all_received."""
        return self.xform_instance.media_all_received

    def _set_parser(self):
        if not hasattr(self, "_parser"):
            # pylint: disable=attribute-defined-outside-init
            self._parser = XFormInstanceParser(self.xml, self.xform_instance.xform)

    # pylint: disable=unused-argument
    @classmethod
    def set_deleted_at(cls, instance_id, deleted_at=timezone.now()):
        """Mutes the set_deleted_at method for the history record."""
        return None

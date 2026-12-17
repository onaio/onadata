# -*- coding: utf-8 -*-
"""
Messaging constant variables.
"""

from __future__ import unicode_literals

from builtins import str as text

from django.utils.translation import gettext as _

XFORM = text("xform")
PROJECT = text("project")
USER = text("user")
KMS_KEY = text("kmskey")
ENTITY_LIST = text("entitylist")

APP_LABEL_MAPPING = {
    XFORM: "logger",
    PROJECT: "logger",
    USER: "auth",
    KMS_KEY: "logger",
    ENTITY_LIST: "logger",
}

MESSAGE = "message"
UNKNOWN_TARGET = _("Unknown target.")
SUBMISSION_CREATED = "submission_created"
SUBMISSION_EDITED = "submission_edited"
SUBMISSION_DELETED = "submission_deleted"
SUBMISSION_REVIEWED = "submission_reviewed"
EXPORT_CREATED = "export_created"
EXPORT_DOWNLOADED = "export_downloaded"
FORM_UPDATED = "form_updated"
KMS_KEY_ROTATED = "kmskey_rotated"
ENTITY_LIST_IMPORTED = "entitylist_imported"
ENTITY_LIST_DELETED = "entitylist_deleted"
PROFILE_UPDATED = "profile_updated"
STEP_UP_REQUIRED = "step_up_required"
STEP_UP_REFUSED = "step_up_refused"
STEP_UP_SPENT = "step_up_spent"
STEP_UP_SKIPPED = "step_up_skipped"
MESSAGE_VERBS = [
    MESSAGE,
    SUBMISSION_REVIEWED,
    SUBMISSION_CREATED,
    SUBMISSION_EDITED,
    SUBMISSION_DELETED,
    FORM_UPDATED,
    KMS_KEY_ROTATED,
    EXPORT_CREATED,
    EXPORT_DOWNLOADED,
    ENTITY_LIST_IMPORTED,
    ENTITY_LIST_DELETED,
    PROFILE_UPDATED,
    STEP_UP_REQUIRED,
    STEP_UP_REFUSED,
    STEP_UP_SPENT,
    STEP_UP_SKIPPED,
]
VERB_TOPIC_DICT = {
    SUBMISSION_CREATED: "submission/created",
    SUBMISSION_EDITED: "submission/edited",
    SUBMISSION_DELETED: "submission/deleted",
    SUBMISSION_REVIEWED: "submission/reviewed",
    FORM_UPDATED: "form/updated",
    KMS_KEY_ROTATED: "kmskey/rotated",
    EXPORT_CREATED: "export/created",
    EXPORT_DOWNLOADED: "export/downloaded",
    ENTITY_LIST_IMPORTED: "entitylist/imported",
    ENTITY_LIST_DELETED: "entitylist/deleted",
    PROFILE_UPDATED: "profile/updated",
    STEP_UP_REQUIRED: "stepup/required",
    STEP_UP_REFUSED: "stepup/refused",
    STEP_UP_SPENT: "stepup/spent",
    STEP_UP_SKIPPED: "stepup/skipped",
}

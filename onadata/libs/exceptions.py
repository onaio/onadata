# -*- coding: utf-8 -*-
"""Custom Expecting classes."""

from django.utils.translation import gettext_lazy as _

from rest_framework.exceptions import APIException, ParseError


class EnketoError(Exception):
    """Enketo specigic exceptions"""

    default_message = _(
        "There was a problem with your submission or form. Please contact support."
    )

    def __init__(self, message=None):
        self.message = message if message is not None else self.default_message
        super().__init__(self.message)


class NoRecordsFoundError(Exception):
    """Raise for when no records are found."""


class NoRecordsPermission(Exception):
    """Raise when no permissions to access records."""


class J2XException(Exception):
    """Raise for json-to-xls exceptions on external exports."""


# pylint: disable=too-few-public-methods
class ServiceUnavailable(APIException):
    """Custom service unavailable exception."""

    status_code = 503
    default_detail = "Service temporarily unavailable, try again later."


class ApprovalTargetChanged(APIException):
    """An approval uses a registration and list the batch did not record
    for this form and dataset at the start.
    """

    status_code = 409
    default_detail = _("Entity registrations changed. Please retry the whole batch.")


class InavlidDateFormat(ParseError):
    """Raise when request query has invalid date."""

    default_detail = _("Invalid date format.")


class EncryptionError(Exception):
    """Raised when XForm encryption fails."""


class DecryptionError(Exception):
    """Raised when XForm decryption fails."""


class NotAllMediaReceivedError(DecryptionError):
    """Raised when not all media files have been received for decryption."""


class CSVImportError(Exception):
    """Raised when importing entities fails."""


class EntityVersionConflictError(Exception):
    """Raised when an update is based on a different version of an Entity."""

    def __init__(self, entity, base_version):
        self.entity = entity
        super().__init__(
            _("The Entity is at version %(version)s, not version %(base_version)s.")
            % {"version": entity.version, "base_version": base_version}
        )

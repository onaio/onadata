# -*- coding: utf-8 -*-
"""
BaseModel abstract class - sets date_created/date_modified fields.
"""

from django.db import models


class BaseModel(models.Model):
    """
    BaseModel abstract class - sets date_created/date_modified fields.
    """

    date_created = models.DateTimeField(auto_now_add=True)
    date_modified = models.DateTimeField(auto_now=True)

    class Meta:
        abstract = True


class SoftDeleteManager(models.Manager):  # pylint: disable=too-few-public-methods
    """Manager that leaves out soft deleted rows

    Models declare it as ``objects`` alongside an unfiltered ``all_objects``
    manager for the code that needs the deleted rows.
    """

    def get_queryset(self):
        """Return the rows that have not been soft deleted"""
        return super().get_queryset().filter(deleted_at__isnull=True)

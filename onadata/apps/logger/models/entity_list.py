"""
EntityList model
"""

import importlib

from django.contrib.auth import get_user_model
from django.contrib.auth.models import Group, Permission
from django.contrib.contenttypes.fields import GenericRelation
from django.db import models, transaction
from django.db.models.signals import post_delete, post_save
from django.utils import timezone
from django.utils.translation import gettext_lazy as _

from guardian.compat import user_model_label
from guardian.models import GroupObjectPermissionBase, UserObjectPermissionBase

from onadata.apps.logger.models.project import Project
from onadata.apps.logger.models.xform import clear_project_cache
from onadata.libs.models import BaseModel, SoftDeleteManager
from onadata.libs.utils.model_tools import queryset_iterator

User = get_user_model()


class EntityList(BaseModel):
    """The dataset where each entity will be save to

    Entities of the same type are organized in entity lists
    """

    name = models.CharField(
        max_length=255,
        help_text=_("The name that the follow-up form will reference"),
    )
    project = models.ForeignKey(
        Project,
        related_name="entity_lists",
        on_delete=models.CASCADE,
    )
    num_entities = models.IntegerField(default=0)
    last_entity_update_time = models.DateTimeField(blank=True, null=True)
    exports = GenericRelation("viewer.GenericExport")
    deleted_at = models.DateTimeField(null=True, blank=True)
    deleted_by = models.ForeignKey(User, null=True, on_delete=models.SET_NULL)

    objects = SoftDeleteManager()
    all_objects = models.Manager()

    def __str__(self):
        name = self.name

        # The deletion suffix is not stored if appending it would exceed
        # the name's max length
        if self.deleted_at is not None:
            deletion_suffix = self.deleted_at.strftime("-deleted-at-%s")

            if not name.endswith(deletion_suffix):
                name += deletion_suffix

        return f"{name}|{self.project}"

    @property
    def properties(self) -> list[str]:
        """All dataset properties"""
        return list(self.props.values_list("name", flat=True))

    @transaction.atomic()
    def soft_delete(self, deleted_by=None):
        """Soft delete EntityList"""
        # Avoid circular import
        meta_data = importlib.import_module("onadata.apps.main.models.meta_data")

        if self.deleted_at is None:
            deletion_time = timezone.now()
            deletion_suffix = deletion_time.strftime("-deleted-at-%s")
            self.deleted_at = deletion_time
            self.deleted_by = deleted_by
            original_name = self.name

            # Never store a truncated suffix
            if len(self.name) + len(deletion_suffix) <= 255:
                self.name += deletion_suffix

            self.save()
            clear_project_cache(self.project.pk)
            # Soft delete follow up forms link
            metadata_qs = meta_data.MetaData.objects.filter(
                data_type="media",
                data_value=f"entity_list {self.pk} {original_name}",
            )

            for datum in queryset_iterator(metadata_qs):
                datum.soft_delete()

    @transaction.atomic()
    def restore(self):
        """Restore a soft-deleted EntityList"""
        # Avoid circular import
        meta_data = importlib.import_module("onadata.apps.main.models.meta_data")

        if self.deleted_at is not None:
            deletion_suffix = self.deleted_at.strftime("-deleted-at-%s")
            self.deleted_at = None
            self.deleted_by = None

            if self.name.endswith(deletion_suffix):
                self.name = self.name[: -len(deletion_suffix)]
            elif len(self.name) == 255:
                # Legacy: soft delete previously truncated the name to
                # 255 characters, retaining only part of the deletion
                # suffix
                for length in range(len(deletion_suffix) - 1, 0, -1):
                    if self.name.endswith(deletion_suffix[:length]):
                        self.name = self.name[:-length]
                        break

            self.save()
            clear_project_cache(self.project.pk)
            # Restore follow up forms link
            metadata_qs = meta_data.MetaData.all_objects.filter(
                data_type="media",
                data_value=f"entity_list {self.pk} {self.name}",
            )

            for datum in queryset_iterator(metadata_qs):
                # Do not reactivate metadata whose owning form is itself
                # soft deleted e.g. a follow-up form that was soft deleted
                # before the EntityList was soft deleted
                if getattr(datum.content_object, "deleted_at", None) is None:
                    datum.restore()

    class Meta(BaseModel.Meta):
        app_label = "logger"
        constraints = [
            models.UniqueConstraint(
                fields=["name", "project"],
                condition=models.Q(deleted_at__isnull=True),
                name="unique_active_entity_list_name_per_project",
            )
        ]
        indexes = [models.Index(fields=["deleted_at"])]


class EntityListProperty(BaseModel):
    """EntityList properties"""

    class Source(models.TextChoices):  # pylint: disable=too-many-ancestors
        """Choices for source"""

        XFORM = "xform", _("XForm")
        API = "api", _("API")

    name = models.CharField(max_length=255)
    entity_list = models.ForeignKey(
        EntityList, on_delete=models.CASCADE, related_name="props"
    )
    created_by = models.ForeignKey(
        User, null=True, blank=True, on_delete=models.SET_NULL
    )
    source = models.CharField(
        max_length=20, choices=Source.choices, default=Source.XFORM
    )

    class Meta(BaseModel.Meta):
        app_label = "logger"
        unique_together = ("name", "entity_list")
        indexes = [
            models.Index(fields=["name", "entity_list"]),
        ]


class EntityListUserObjectPermission(UserObjectPermissionBase):
    """Guardian model to create direct foreign keys."""

    content_object = models.ForeignKey(
        EntityList, on_delete=models.CASCADE, db_index=False
    )
    # Override fields' (db_index=False) so that we can create indexes manually
    # concurrently in the migration
    # (0018_entityhistory_entitylistgroupobjectpermission_and_more) for
    # improved performance in huge databases
    user = models.ForeignKey(user_model_label, on_delete=models.CASCADE, db_index=False)
    permission = models.ForeignKey(Permission, on_delete=models.CASCADE, db_index=False)


# pylint: disable=too-few-public-methods
class EntityListGroupObjectPermission(GroupObjectPermissionBase):
    """Guardian model to create direct foreign keys."""

    content_object = models.ForeignKey(
        EntityList, on_delete=models.CASCADE, db_index=False
    )
    # Override fields' (db_index=False) so that we can create indexes manually
    # concurrently in the migration
    # (0018_entityhistory_entitylistgroupobjectpermission_and_more) for
    # improved performance in huge databases
    group = models.ForeignKey(Group, on_delete=models.CASCADE, db_index=False)
    permission = models.ForeignKey(Permission, on_delete=models.CASCADE, db_index=False)


# pylint: disable=unused-argument
def set_entity_list_perms(sender, instance, created=False, **kwargs):
    """Set project permissions to EntityList"""
    # Avoid cyclic dependency errors
    logger_tasks = importlib.import_module("onadata.apps.logger.tasks")

    if created:
        transaction.on_commit(
            lambda: logger_tasks.set_entity_list_perms_async.delay(instance.pk)
        )


def delete_entity_list_metadata(sender, instance, **kwargs):
    """Delete EntityList related data on delete"""
    # Avoid cyclic dependency errors
    meta_data = importlib.import_module("onadata.apps.main.models.meta_data")

    clear_project_cache(instance.project.pk)
    # We get original name incase name has been modified in the case where
    # EntityList was first soft deleted
    entity_list_name = instance.name.split("-")[0]
    meta_data.MetaData.objects.filter(
        data_type="media",
        data_value=f"entity_list {instance.pk} {entity_list_name}",
    ).delete()


post_save.connect(
    set_entity_list_perms, sender=EntityList, dispatch_uid="set_entity_list_perms"
)

post_delete.connect(
    delete_entity_list_metadata,
    sender=EntityList,
    dispatch_uid="delete_entity_list_metadata",
)

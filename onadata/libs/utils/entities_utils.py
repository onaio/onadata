import csv
import hashlib
import importlib
import logging
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Callable, Iterator, TextIO
from uuid import UUID

from django.contrib.auth.models import AbstractBaseUser
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.db.models import QuerySet
from django.utils.translation import gettext as _

from multidb.pinning import use_master

from onadata.apps.logger.models import (
    Entity,
    EntityHistory,
    EntityList,
    Instance,
    RegistrationForm,
)
from onadata.apps.logger.xform_instance_parser import (
    InstanceFormatError,
    get_entity_group_data,
    get_entity_label_from_node,
    get_entity_nodes_from_xml,
)
from onadata.libs.exceptions import CSVImportError, EntityVersionConflictError
from onadata.libs.utils.cache_tools import (
    ELIST_FAILOVER_REPORT_SENT,
    ELIST_NUM_ENTITIES,
    ELIST_NUM_ENTITIES_CREATED_AT,
    ELIST_NUM_ENTITIES_IDS,
    ELIST_NUM_ENTITIES_LOCK,
)
from onadata.libs.utils.model_tools import (
    adjust_counter,
    commit_cached_counters,
    queryset_iterator,
)

logger = logging.getLogger(__name__)

# Above this many Entities to create or update, a submission locks whole Entity
# Lists instead. Postgres sizes its shared lock table at max_locks_per_transaction
# (64 by default) per connection, and a submission's table and index locks use
# that allowance too
MAX_ENTITY_LOCKS = 16


def get_entity_json_from_instance(
    instance: Instance, registration_form: RegistrationForm, entity_node
) -> dict:
    """Parses Instance data and returns Entity json for a single entity node

    A submission can create more than one Entity when the entity is defined
    within a repeat, so the Entity json is built from the fields belonging to
    the entity node's group.

    :param instance: Instance to create Entity from
    :param registration_form: RegistrationForm to create Entity from
    :param entity_node: The submission's entity XML node
    :return: Entity properties
    """
    # Getting a mapping of save_to field to the field xpath
    mapped_properties = registration_form.get_save_to(instance.version)
    # Field xpaths with an alias defined mapped to the alias
    field_alias = {field: alias for alias, field in mapped_properties.items()}
    # Field values are read from the submission XML and numeric fields
    # converted to match the parsed submission dictionary
    group_data = instance.numeric_converter(get_entity_group_data(entity_node))
    entity_json: dict[str, Any] = {}

    for field_xpath, field_data in group_data.items():
        if field_xpath in field_alias:
            entity_json[field_alias[field_xpath]] = field_data

    label = get_entity_label_from_node(entity_node)

    # An update submission may omit the label or leave it blank, leaving it
    # unchanged
    if label:
        entity_json["label"] = label

    return entity_json


def _create_entity_from_instance(
    instance: Instance, registration_form: RegistrationForm, entity_node
) -> Entity:
    """Create an Entity

    :param instance: Submission from which the Entity is created from
    :param registration_form: RegistrationForm creating the Entity
    :param entity_node: The submission's entity XML node
    :return: A newly created Entity
    """
    entity_json = get_entity_json_from_instance(
        instance, registration_form, entity_node
    )
    entity_json = {key: value for key, value in entity_json.items() if value != ""}
    entity_list = registration_form.entity_list
    entity = Entity.objects.create(
        entity_list=entity_list,
        json=entity_json,
        uuid=entity_node.getAttribute("id"),
    )
    entity.history.create(
        registration_form=registration_form,
        xml=instance.xml,
        instance=instance,
        form_version=instance.version,
        json=entity_json,
        created_by=instance.user,
        mutation_type=EntityHistory.MutationType.CREATE,
        version=entity.version,
    )

    return entity


def _update_entity_from_instance(
    entity: Entity,
    instance: Instance,
    registration_form: RegistrationForm,
    entity_node,
) -> Entity:
    """Updates Entity

    :param entity: Entity to be updated
    :param instance: Submission that updates an Entity
    :param registration_form: RegistrationForm updating the Entity
    :param entity_node: The submission's entity XML node
    :return: updated Entity, or None if it has been deleted
    """
    patch_data = get_entity_json_from_instance(instance, registration_form, entity_node)

    def merge(entity_json):
        updated_json = {**entity_json, **patch_data}

        for key, value in patch_data.items():
            if value == "":
                del updated_json[key]

        return updated_json

    return update_entity(
        entity,
        merge,
        registration_form=registration_form,
        xml=instance.xml,
        instance=instance,
        form_version=instance.version,
        created_by=instance.user,
    )


# A submission can update many Entities in one transaction, and Postgres slows
# down once a transaction has more than 64 savepoints that wrote or locked rows
@transaction.atomic(savepoint=False)
def update_entity(
    entity: Entity,
    merge: Callable[[dict], dict],
    base_version: int | None = None,
    **history_fields,
) -> Entity | None:
    """Apply an update to the stored Entity and raise its version

    Locks the Entity and merges the update into the stored copy, so concurrent
    updates keep each other's changes and never undo a delete.

    :param entity: Entity to update, looked up again by its primary key
    :param merge: Takes the stored json and returns the new json
    :param base_version: Version the update is based on, if it must still match
    :param history_fields: Extra fields for the EntityHistory record
    :return: updated Entity, or None if it has been deleted
    :raises EntityVersionConflictError: If the Entity is not at `base_version`
    """
    try:
        entity = Entity.objects.select_for_update().get(
            pk=entity.pk, deleted_at__isnull=True
        )
    except Entity.DoesNotExist:
        return None

    if base_version is not None and entity.version != base_version:
        raise EntityVersionConflictError(entity, base_version)

    entity.json = merge(entity.json)
    entity.version += 1
    entity.save(update_fields=["json", "version", "date_modified"])
    entity.history.create(
        json=entity.json,
        mutation_type=EntityHistory.MutationType.UPDATE,
        version=entity.version,
        **history_fields,
    )

    return entity


def _advisory_lock_key(name: str) -> int:
    """Return the 64-bit Postgres advisory lock key for `name`"""
    digest = hashlib.blake2b(name.encode(), digest_size=8).digest()

    return int.from_bytes(digest, "big", signed=True)


def _get_entity_mutations(entity_nodes, registration_form_qs) -> list:
    """Return the entity nodes that name an Entity in a registered Entity List

    :param entity_nodes: The submission's entity XML nodes
    :param registration_form_qs: The form's active RegistrationForms
    :return: (entity node, uuid, RegistrationForm) for each such node
    """
    mutations = []

    # A repeat can create multiple Entities in the same EntityList
    for entity_node in entity_nodes:
        entity_uuid = entity_node.getAttribute("id")

        if not entity_uuid:
            continue

        registration_form = registration_form_qs.filter(
            entity_list__name=entity_node.getAttribute("dataset")
        ).first()

        if registration_form is None:
            continue

        mutations.append((entity_node, entity_uuid, registration_form))

    return mutations


def _get_mutated_entity_ids(mutations, mutation_success_checks) -> set:
    """Return (EntityList pk, uuid) for each entity node that creates or updates

    :param mutations: (entity node, uuid, RegistrationForm) for each entity node
    :param mutation_success_checks: Attribute values that mean create or update
    :return: (EntityList pk, normalised uuid) pairs
    """
    entity_ids = set()

    for entity_node, entity_uuid, registration_form in mutations:
        if (
            entity_node.getAttribute("create") not in mutation_success_checks
            and entity_node.getAttribute("update") not in mutation_success_checks
        ):
            continue

        try:
            entity_ids.add((registration_form.entity_list_id, str(UUID(entity_uuid))))
        except ValueError:
            # Not a UUID, so the Entity lookup rejects it
            continue

    return entity_ids


def lock_entity_ids(entity_ids: set[tuple[int, str]]) -> None:
    """Lock Entities by list and uuid until the transaction ends

    Unlike a row lock, this also covers Entities that don't exist yet, so two
    submissions creating the same Entity wait for each other.

    A submission that creates or updates more than MAX_ENTITY_LOCKS Entities
    takes an exclusive lock on each of their Entity Lists instead. Smaller
    submissions take a shared lock on each of their lists, so large and small
    submissions still wait for each other. It locks lists before Entities, each
    in a fixed order, so submissions never deadlock on these locks.

    It then locks the rows of the Entities that exist, so a concurrent API
    update or delete can't take one of them while the submission holds an
    Entity List row.

    :param entity_ids: (EntityList pk, Entity uuid) pairs
    """
    whole_lists = len(entity_ids) > MAX_ENTITY_LOCKS
    list_lock_sql = (
        "SELECT pg_advisory_xact_lock(%s)"
        if whole_lists
        else "SELECT pg_advisory_xact_lock_shared(%s)"
    )
    list_lock_keys = sorted(
        {
            _advisory_lock_key(f"entity_list:{entity_list_id}")
            for entity_list_id, _ in entity_ids
        }
    )
    entity_lock_keys = (
        []
        if whole_lists
        else sorted(
            {
                _advisory_lock_key(f"{entity_list_id}:{entity_uuid}")
                for entity_list_id, entity_uuid in entity_ids
            }
        )
    )

    with connection.cursor() as cursor:
        for lock_key in list_lock_keys:
            cursor.execute(list_lock_sql, [lock_key])

        for lock_key in entity_lock_keys:
            cursor.execute("SELECT pg_advisory_xact_lock(%s)", [lock_key])

    uuids_by_list: dict[int, list[str]] = {}

    for entity_list_id, entity_uuid in entity_ids:
        uuids_by_list.setdefault(entity_list_id, []).append(entity_uuid)

    for entity_list_id in sorted(uuids_by_list):
        list(
            Entity.objects.select_for_update()
            .filter(
                entity_list_id=entity_list_id,
                uuid__in=uuids_by_list[entity_list_id],
                deleted_at__isnull=True,
            )
            .order_by("pk")
            .values_list("pk", flat=True)
        )


def soft_delete_entities_bulk(entity_qs: QuerySet[Entity], deleted_by=None) -> None:
    """Soft delete Entities in bulk

    :param entity_qs: Entity queryset
    :param deleted_by: User initiating the delete
    """
    for entity in queryset_iterator(entity_qs):
        entity.soft_delete(deleted_by)


@use_master
@transaction.atomic()
def create_or_update_entity_from_instance(instance: Instance) -> None:
    """Create or Update Entity from Instance

    :param instance: Instance to create/update Entity from
    """
    registration_form_qs = RegistrationForm.objects.filter(
        xform=instance.xform, is_active=True
    )

    if not registration_form_qs.exists():
        return

    # Concurrent saves of the same Instance must not both apply its update,
    # and the caller's copy may be older than the stored row
    try:
        instance = Instance.objects.select_for_update().get(pk=instance.pk)
    except Instance.DoesNotExist:
        return

    if instance.deleted_at is not None:
        return

    entity_nodes = get_entity_nodes_from_xml(instance.xml)

    if not entity_nodes:
        return

    mutation_success_checks = ["1", "true"]

    applied_entity_ids = set(
        EntityHistory.objects.filter(instance=instance).values_list(
            "entity_id", flat=True
        )
    )

    # Each Entity save locks its Entity List's row, so apply the changes one
    # list at a time in a fixed order
    mutations = sorted(
        _get_entity_mutations(entity_nodes, registration_form_qs),
        key=lambda mutation: mutation[2].entity_list_id,
    )
    lock_entity_ids(_get_mutated_entity_ids(mutations, mutation_success_checks))

    for entity_node, entity_uuid, registration_form in mutations:
        try:
            entity = Entity.objects.get(
                uuid=entity_uuid, entity_list=registration_form.entity_list
            )
        except ValidationError as exc:
            raise InstanceFormatError(_("Entity ID must be a valid UUID.")) from exc
        except Entity.DoesNotExist:
            if entity_node.getAttribute("create") in mutation_success_checks:
                # Create Entity
                _create_entity_from_instance(instance, registration_form, entity_node)

        else:
            # Re-saving or editing a submission must not overwrite later updates
            if (
                entity.deleted_at is None
                and entity.pk not in applied_entity_ids
                and entity_node.getAttribute("update") in mutation_success_checks
            ):
                # Update Entity
                _update_entity_from_instance(
                    entity, instance, registration_form, entity_node
                )


def adjust_elist_num_entities(entity_list: EntityList, delta: int) -> None:
    """Adjust EntityList `num_entities` counter

    :param entity_list: EntityList
    :param delta: Value to increment or decrement by
    """
    adjust_counter(
        pk=entity_list.pk,
        model=EntityList,
        field_name="num_entities",
        delta=delta,
        key_prefix=ELIST_NUM_ENTITIES,
        tracked_ids_key=ELIST_NUM_ENTITIES_IDS,
        created_at_key=ELIST_NUM_ENTITIES_CREATED_AT,
        lock_key=ELIST_NUM_ENTITIES_LOCK,
        failover_report_key=ELIST_FAILOVER_REPORT_SENT,
        task_name="onadata.apps.logger.tasks.commit_cached_elist_num_entities_async",
    )


def commit_cached_elist_num_entities() -> None:
    """Commit cached EntityList `num_entities` counter to the database

    Commit is successful if no other process holds the lock
    """
    commit_cached_counters(
        model=EntityList,
        field_name="num_entities",
        key_prefix=ELIST_NUM_ENTITIES,
        tracked_ids_key=ELIST_NUM_ENTITIES_IDS,
        lock_key=ELIST_NUM_ENTITIES_LOCK,
        created_at_key=ELIST_NUM_ENTITIES_CREATED_AT,
    )


@dataclass
class RowResult:
    index: int  # Row index
    status: str  # "created" | "updated" | "error"
    error: str | None = None  # error message if status == "error"


# pylint: disable=too-many-locals,too-many-positional-arguments
# pylint: disable=too-many-arguments,too-many-branches
def import_entities_from_csv(
    entity_list: EntityList,
    csv_file: TextIO,
    label_column: str = "label",
    uuid_column: str = "uuid",
    user: AbstractBaseUser | None = None,
    dry_run: bool = False,
) -> Iterator[RowResult]:
    """Import Entities from a CSV file

    :param entity_list: EntityList to import Entities to
    :param csv_file: CSV file to import Entities from
    :param label_column: Column name to use as Entity label
    :param uuid_column: Column name to use as Entity UUID
    :param user: User to attribute the Entities to
    :param dry_run: If True, do not save the Entities
    :return: tuple of created_count, updated_count, error_rows
    :raises ValueError: If CSV file is missing headers or label column is missing
    """
    entity_serializer_module = importlib.import_module(
        "onadata.libs.serializers.entity_serializer"
    )

    if not entity_list.properties:
        raise CSVImportError("EntityList has no properties defined.")

    reader = csv.DictReader(csv_file)
    # Normalize headers: strip whitespace
    headers = [h.strip() for h in reader.fieldnames]

    # Check if the specified label column exists
    if label_column.lower() not in [h.lower() for h in headers]:
        raise CSVImportError(_(f"CSV must include a '{label_column}' column."))

    # Map original header names to canonical keys
    # Preserve case for properties, but detect label/uuid case-insensitively
    def header_key(key: str) -> str:
        k = key.strip()
        lower = k.lower()

        if lower == label_column.lower():
            return "label"
        if lower == uuid_column.lower():
            return "uuid"
        return k

    for row_index, raw_row in enumerate(
        reader, start=2
    ):  # start=2 accounts for header row
        # Build normalized row dict
        row = {header_key(k): v for k, v in raw_row.items()}

        label = (row.get("label") or "").strip()
        uuid_value = (row.get("uuid") or "").strip() or None

        # Extract properties: everything except label/uuid
        # Only include properties that are valid for this EntityList
        valid_properties = set(entity_list.properties)
        properties = {}

        for k, v in row.items():
            if k in {"label", "uuid"}:
                continue

            # Skip unknown properties silently
            if k not in valid_properties:
                continue

            value = None if v is None else str(v).strip()

            if value == "":
                # Skip empty values; create() will drop falsy values anyway
                continue

            properties[k] = value

        data = {"label": label, "data": properties}

        if uuid_value:
            data["uuid"] = uuid_value

        existing_entity = None

        if uuid_value:
            # Check if Entity already exists with this uuid
            try:
                existing_entity = Entity.objects.get(
                    entity_list=entity_list,
                    uuid=uuid_value,
                    deleted_at__isnull=True,
                )
            except (Entity.DoesNotExist, ValidationError):
                # The serializer reports an invalid uuid
                pass

        if not existing_entity and not properties:
            yield RowResult(
                index=row_index,
                status="error",
                error="At least 1 property is required to create Entity",
            )
            continue

        serializer = entity_serializer_module.EntitySerializer(
            instance=existing_entity,
            data=data,
            context={
                "entity_list": entity_list,
                # Minimal request-like object
                "request": SimpleNamespace(user=user),
            },
        )

        try:
            serializer.is_valid(raise_exception=True)

            if not dry_run:
                serializer.save()

            yield RowResult(
                index=row_index,
                status="updated" if existing_entity else "created",
            )

        except Exception as exc:  # pylint: disable=broad-except
            yield RowResult(index=row_index, status="error", error=str(exc))

import csv
import hashlib
import importlib
import logging
from collections import defaultdict
from collections.abc import Iterable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Iterator, TextIO

from django.contrib.auth.models import AbstractBaseUser
from django.core.exceptions import ValidationError
from django.db import connection, transaction
from django.db.models import F, Q, QuerySet
from django.utils.translation import gettext as _, gettext_lazy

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
from onadata.libs.exceptions import ApprovalTargetChanged, CSVImportError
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
    :return: updated Entity if uuid valid, else None
    """
    patch_data = get_entity_json_from_instance(instance, registration_form, entity_node)
    updated_json = {**entity.json, **patch_data}

    for key, value in patch_data.items():
        if value == "":
            del updated_json[key]

    entity.json = updated_json
    entity.save()
    entity.history.create(
        registration_form=registration_form,
        xml=instance.xml,
        instance=instance,
        form_version=instance.version,
        json=entity.json,
        created_by=instance.user,
        mutation_type=EntityHistory.MutationType.UPDATE,
    )

    return entity


def soft_delete_entities_bulk(entity_qs: QuerySet[Entity], deleted_by=None) -> None:
    """Soft delete Entities in bulk

    :param entity_qs: Entity queryset
    :param deleted_by: User initiating the delete
    """
    for entity in queryset_iterator(entity_qs):
        entity.soft_delete(deleted_by)


_ENABLED = ("1", "true")


def _requests_mutation(node) -> bool:
    """Skip disabled entity actions before locking or validating the UUID."""
    return (
        node.getAttribute("create") in _ENABLED
        or node.getAttribute("update") in _ENABLED
    )


def _approval_targets(instance_ids, registrations):
    """Group UUIDs by registered dataset using the locked submissions' stored XML."""
    targets = defaultdict(set)
    uuid_field = Entity._meta.get_field("uuid")
    submissions = (
        Instance.objects.using(connection.alias)
        .filter(pk__in=instance_ids, deleted_at__isnull=True)
        .values_list("xform_id", "xml")
    )
    for form_id, xml in submissions.iterator():
        for node in get_entity_nodes_from_xml(xml):
            if not _requests_mutation(node):
                continue
            matches = registrations.get((form_id, node.getAttribute("dataset")))
            raw_id = node.getAttribute("id")
            if not matches or not raw_id:
                continue
            try:
                entity_uuid = uuid_field.to_python(raw_id)
            except ValidationError:
                # Lock every matching list but leave validation to the signal.
                entity_uuid = None
            for list_id, _registration_id in matches:
                uuids = targets[list_id]
                if entity_uuid is not None:
                    uuids.add(entity_uuid)
    return targets


def _advisory_lock_key(name: str) -> int:
    """Return the signed 64-bit PostgreSQL advisory lock key for a name."""
    digest = hashlib.blake2b(name.encode(), digest_size=8)
    return int.from_bytes(digest.digest(), "big", signed=True)


def _lock_entity_lists(list_ids: Iterable[int], *, shared: bool) -> None:
    """Coordinate writers in a fixed order, including creates with no row to lock."""
    keys = {_advisory_lock_key(f"entity_list:{pk}") for pk in list_ids}
    sql = (
        "SELECT pg_advisory_xact_lock_shared(%s)"
        if shared
        else "SELECT pg_advisory_xact_lock(%s)"
    )
    with connection.cursor() as cursor:
        for key in sorted(keys):
            cursor.execute(sql, [key])


_bulk_registrations = ContextVar("bulk_registrations", default=None)


@contextmanager
def lock_bulk_approval_entities(approved_forms: dict[int, int]):
    """Lock targets before any approval writes, after locking submission rows.

    :param approved_forms: Mapping of submission IDs to form IDs
    """
    # A form can be republished between reviews, reactivating a registration
    # whose list sorts before one already locked by this transaction.
    registrations = (
        RegistrationForm.objects.using(connection.alias)
        .filter(
            Q(is_active=True) | Q(entity_list__project=F("xform__project")),
            xform_id__in=set(approved_forms.values()),
        )
        .values_list("xform_id", "entity_list__name", "entity_list_id", "pk")
    )
    # List names are unique within a project, not across registrations.
    datasets = defaultdict(list)
    for form, name, list_id, pk in registrations:
        datasets[form, name].append((list_id, pk))
    forms = {form for form, _ in datasets}
    ids = [pk for pk, form in approved_forms.items() if form in forms]
    _lock_approval_targets(_approval_targets(ids, datasets))

    # Scope the snapshot to these reviews, including forms with no registrations.
    token = _bulk_registrations.set((approved_forms, datasets))
    try:
        yield
    finally:
        _bulk_registrations.reset(token)


def _lock_approval_targets(targets):
    """Lock each target list and its existing entities in a fixed order.

    :param targets: Mapping of entity list IDs to sets of entity UUIDs
    """
    if not targets:
        return

    # Locking EntityList rows here would invert the entity-then-list save order.
    _lock_entity_lists(targets, shared=False)
    condition = Q()
    for list_id, uuids in targets.items():
        condition |= Q(entity_list_id=list_id, uuid__in=uuids)

    # Other writers can hold an entity row while waiting on its list.
    list(
        Entity.objects.select_for_update()
        .filter(condition, deleted_at__isnull=True)
        .order_by("pk")
        .values_list("pk", flat=True)
    )


def _get_entity_mutations(
    entity_nodes, registration_form_qs, form_id, datasets
) -> list:
    """Resolve each active dataset once per submission and check its locks."""
    mutations = []
    registrations = {}
    for entity_node in entity_nodes:
        entity_uuid = entity_node.getAttribute("id")
        if not entity_uuid or not _requests_mutation(entity_node):
            continue

        dataset = entity_node.getAttribute("dataset")
        if dataset not in registrations:
            registrations[dataset] = registration_form_qs.filter(
                entity_list__name=dataset
            ).first()
        form = registrations[dataset]
        if form is None:
            continue

        if datasets is not None and (form.entity_list_id, form.pk) not in datasets.get(
            (form_id, dataset), ()
        ):
            # A late lock could reverse the acquisition order. Retry the batch
            # rather than silently approving without the requested mutation.
            raise ApprovalTargetChanged()
        mutations.append((entity_node, entity_uuid, form))

    return mutations


class InvalidEntityID(InstanceFormatError):
    """An entity action supplied a malformed UUID."""

    default_message = gettext_lazy("Entity ID must be a valid UUID.")


@use_master
@transaction.atomic()
def create_or_update_entity_from_instance(instance: Instance) -> None:
    """Create or Update Entity from Instance

    :param instance: Instance to create/update Entity from
    """
    registration_form_qs = RegistrationForm.objects.filter(
        xform=instance.xform, is_active=True
    )

    batch = _bulk_registrations.get()
    datasets = batch[1] if batch is not None and instance.pk in batch[0] else None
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

    applied_entity_ids = set(
        EntityHistory.objects.filter(instance=instance).values_list(
            "entity_id", flat=True
        )
    )

    # Discover every list before writing the first repeat. Single submissions
    # can proceed together, but must wait for a batch touching any of the lists.
    mutations = _get_entity_mutations(
        entity_nodes, registration_form_qs, instance.xform_id, datasets
    )
    if datasets is None:
        _lock_entity_lists(
            (form.entity_list_id for _, _, form in mutations), shared=True
        )
    for entity_node, entity_uuid, registration_form in mutations:
        try:
            entity = Entity.objects.get(
                uuid=entity_uuid, entity_list=registration_form.entity_list
            )
        except ValidationError as exc:
            logger.warning("Invalid entity ID for submission %s", instance.pk)
            raise InvalidEntityID(InvalidEntityID.default_message) from exc
        except Entity.DoesNotExist:
            if entity_node.getAttribute("create") in _ENABLED:
                # Create Entity
                _create_entity_from_instance(instance, registration_form, entity_node)

        else:
            # Re-saving or editing a submission must not overwrite later updates
            if (
                entity.deleted_at is None
                and entity.pk not in applied_entity_ids
                and entity_node.getAttribute("update") in _ENABLED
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
            except Entity.DoesNotExist:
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

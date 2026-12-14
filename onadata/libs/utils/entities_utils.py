import csv
import importlib
import json
import logging
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any, Iterator, TextIO
from uuid import UUID

from django.contrib.auth.models import AbstractBaseUser
from django.db import transaction
from django.db.models import OuterRef, QuerySet, Subquery
from django.utils.translation import gettext as _

from multidb.pinning import use_master

from onadata.apps.logger.models import (
    Entity,
    EntityHistory,
    EntityList,
    Instance,
    RegistrationForm,
    XForm,
    XFormVersion,
)
from onadata.apps.logger.xform_instance_parser import (
    get_entity_group_data,
    get_entity_label_from_node,
    get_entity_nodes_from_xml,
)
from onadata.libs.data.query import get_numeric_fields
from onadata.libs.exceptions import CSVImportError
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


def _get_numeric_fields(xform: XForm, version: str | None) -> list[str]:
    """Return the xpaths of the numeric fields in a version of a form

    :param xform: The form
    :param version: The form version, defaults to the current version
    :return: Numeric field xpaths
    """
    if not version or version == xform.version:
        return get_numeric_fields(xform)

    # An archived version may not build with the installed pyxform, so its
    # fields are read from the stored JSON
    xform_version = XFormVersion.objects.get(version=version, xform=xform)
    numeric_fields = []

    def collect(form_fields, xpath_prefix=""):
        for field in form_fields:
            if field.get("type") in ("decimal", "integer"):
                numeric_fields.append(f"{xpath_prefix}{field['name']}")
            elif field.get("children"):
                collect(field["children"], f"{xpath_prefix}{field['name']}/")

    collect(json.loads(xform_version.json).get("children", []))

    return numeric_fields


def get_entity_json_from_instance(
    instance: Instance,
    registration_form: RegistrationForm,
    entity_node,
    mutation_cache: "_MutationCache",
    version: str | None = None,
) -> dict:
    """Parses Instance data and returns Entity json for a single entity node

    A submission can create more than one Entity when the entity is defined
    within a repeat, so the Entity json is built from the fields belonging to
    the entity node's group.

    :param instance: Instance to create Entity from
    :param registration_form: RegistrationForm to create Entity from
    :param entity_node: The submission's entity XML node
    :param mutation_cache: Lookups shared by the submission's entity nodes
    :param version: Form version the entity node's XML was submitted with,
        defaults to the submission's version
    :return: Entity properties
    """
    version = version or instance.version
    # Getting a mapping of save_to field to the field xpath
    mapped_properties, numeric_fields = mutation_cache.get_form_fields(
        registration_form, version
    )
    # Field xpaths with an alias defined mapped to the alias
    field_alias = {field: alias for alias, field in mapped_properties.items()}
    # Field values are read from the submission XML and numeric fields
    # converted to match the parsed submission dictionary
    group_data = instance.numeric_converter(
        get_entity_group_data(entity_node),
        numeric_fields,
    )
    entity_json: dict[str, Any] = {}

    for field_xpath, field_data in group_data.items():
        if field_xpath in field_alias:
            entity_json[field_alias[field_xpath]] = field_data

    label = get_entity_label_from_node(entity_node)

    # An update submission may omit the label, leaving it unchanged
    if label is not None:
        entity_json["label"] = label

    return entity_json


def _create_entity_from_instance(
    instance: Instance,
    registration_form: RegistrationForm,
    entity_node,
    mutation_cache: "_MutationCache",
) -> Entity:
    """Create an Entity

    :param instance: Submission from which the Entity is created from
    :param registration_form: RegistrationForm creating the Entity
    :param entity_node: The submission's entity XML node
    :param mutation_cache: Lookups shared by the submission's entity nodes
    :return: A newly created Entity
    """
    entity_json = get_entity_json_from_instance(
        instance, registration_form, entity_node, mutation_cache
    )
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


def _parse_entity_uuid(value: str) -> UUID | None:
    """Return the UUID an entity node's id holds, None if invalid"""
    try:
        return UUID(value)
    except ValueError:
        return None


def _is_mutation(entity_node, mutation: str) -> bool:
    """Return True if an entity node requests a create or update"""
    return entity_node.getAttribute(mutation) in ("1", "true")


def _get_entity_patch(
    instance: Instance,
    registration_form: RegistrationForm,
    entity_nodes: list,
    mutation_cache: "_MutationCache",
    version: str | None = None,
) -> dict:
    """Return the Entity json of entity nodes updating the same Entity

    Repeat rows can update the same Entity, so their values are merged in
    document order.

    :param instance: The submission
    :param registration_form: RegistrationForm updating the Entity
    :param entity_nodes: The entity XML nodes updating the Entity
    :param mutation_cache: Lookups shared by the submission's entity nodes
    :param version: Form version the entity nodes' XML was submitted with
    :return: Entity json
    """
    patch_data: dict[str, Any] = {}

    for entity_node in entity_nodes:
        patch_data.update(
            get_entity_json_from_instance(
                instance, registration_form, entity_node, mutation_cache, version
            )
        )

    return patch_data


def _index_update_nodes(xml: str) -> dict[tuple[str, UUID], list]:
    """Return a submission's update entity nodes keyed by dataset and Entity UUID

    :param xml: The submission XML
    :return: Entity XML nodes in document order, keyed by dataset and Entity UUID
    """
    update_node_index: dict[tuple[str, UUID], list] = {}

    for entity_node in get_entity_nodes_from_xml(xml):
        entity_uuid = _parse_entity_uuid(entity_node.getAttribute("id"))

        if entity_uuid is not None and _is_mutation(entity_node, "update"):
            update_node_index.setdefault(
                (entity_node.getAttribute("dataset"), entity_uuid), []
            ).append(entity_node)

    return update_node_index


class _MutationCache:
    """Lookups shared by the entity nodes of one submission"""

    def __init__(self) -> None:
        self._update_nodes: dict[str, dict[tuple[str, UUID], list]] = {}
        self._form_fields: dict[
            tuple[int, str | None], tuple[dict[str, str], list[str]]
        ] = {}

    def get_update_nodes(
        self, xml: str | None, dataset: str, entity_uuid: UUID
    ) -> list:
        """Return the entity nodes of a submission's XML that update an Entity

        :param xml: The submission XML
        :param dataset: The name of the Entity's EntityList
        :param entity_uuid: The Entity's UUID
        :return: Entity XML nodes in document order
        """
        if not xml:
            return []

        if xml not in self._update_nodes:
            self._update_nodes[xml] = _index_update_nodes(xml)

        return self._update_nodes[xml].get((dataset, entity_uuid), [])

    def get_form_fields(
        self, registration_form: RegistrationForm, version: str | None
    ) -> tuple[dict[str, str], list[str]]:
        """Return the save_to mapping and numeric fields of a form version

        :param registration_form: The RegistrationForm
        :param version: The form version, defaults to the current version
        :return: save_to values mapped to field xpaths, and numeric field xpaths
        """
        key = (registration_form.pk, version)

        if key not in self._form_fields:
            self._form_fields[key] = (
                registration_form.get_save_to(version),
                _get_numeric_fields(registration_form.xform, version),
            )

        return self._form_fields[key]


def _get_applied_entity_json(
    instance: Instance,
    registration_form: RegistrationForm,
    entity: Entity,
    mutation_cache: _MutationCache,
) -> dict | None:
    """Return the Entity json from the earlier applied version of a submission

    :param instance: The submission
    :param registration_form: RegistrationForm updating the Entity
    :param entity: The Entity being updated
    :param mutation_cache: Lookups shared by the submission's entity nodes
    :return: Entity json from the applied entity nodes, empty if none match,
        None if the submission has not updated the Entity before
    """
    applied_history = entity.history.filter(instance=instance).order_by("-pk").first()

    if applied_history is None:
        return None

    return _get_entity_patch(
        instance,
        registration_form,
        mutation_cache.get_update_nodes(
            applied_history.xml, registration_form.entity_list.name, entity.uuid
        ),
        mutation_cache,
        applied_history.form_version,
    )


def _update_entity_from_instance(
    entity: Entity,
    instance: Instance,
    registration_form: RegistrationForm,
    patch_data: dict,
    applied_data: dict | None = None,
) -> Entity:
    """Updates Entity

    :param entity: Entity to be updated
    :param instance: Submission that updates an Entity
    :param registration_form: RegistrationForm updating the Entity
    :param patch_data: Entity json from the submission
    :param applied_data: Entity json from the submission's earlier applied
        version, None if the submission has not updated the Entity before
    :return: updated Entity
    """
    # An edited submission changes only the values its edit changed, so it
    # does not overwrite newer updates from other sources
    if applied_data is not None:
        if patch_data == applied_data:
            return entity

        # An edit that only clears answers is still recorded, so a later edit
        # is compared with the cleared answers
        patch_data = {
            key: value
            for key, value in patch_data.items()
            if applied_data.get(key) != value
        }

    entity.json = {**entity.json, **patch_data}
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


def _latest_history_pk(instance: Instance) -> Subquery:
    """Return the pk of each Entity's latest history from a submission"""
    return Subquery(
        EntityHistory.objects.filter(instance=instance, entity_id=OuterRef("entity_id"))
        .order_by("-pk")
        .values("pk")[:1]
    )


def _group_entity_nodes(
    instance: Instance, registration_form_qs: QuerySet[RegistrationForm]
) -> dict[tuple[RegistrationForm, UUID], list]:
    """Group a submission's entity nodes by the Entity they target

    A repeat can create multiple Entities or update the same Entity more than
    once.

    :param instance: The submission
    :param registration_form_qs: The form's active RegistrationForms
    :return: Entity XML nodes in document order, keyed by RegistrationForm
        and Entity UUID
    """
    entity_node_groups: dict[tuple[RegistrationForm, UUID], list] = {}

    for entity_node in get_entity_nodes_from_xml(instance.xml):
        entity_id = entity_node.getAttribute("id")

        if not entity_id:
            continue

        registration_form = registration_form_qs.filter(
            entity_list__name=entity_node.getAttribute("dataset")
        ).first()

        if registration_form is None:
            continue

        # An invalid id raises ValidationError, rolling back the submission's
        # other Entity mutations
        entity_uuid = Entity._meta.get_field("uuid").to_python(entity_id)

        entity_node_groups.setdefault((registration_form, entity_uuid), []).append(
            entity_node
        )

    return entity_node_groups


def _record_dropped_updates(
    instance: Instance,
    updated_entity_ids: set[int],
    mutation_cache: _MutationCache,
) -> None:
    """Record an edit that no longer updates Entities the submission updated

    The Entities are left unchanged, so restoring the update in a later edit
    applies it.

    :param instance: The edited submission
    :param updated_entity_ids: Ids of the Entities the edit updates
    :param mutation_cache: Lookups shared by the submission's entity nodes
    """
    dropped_history_qs = (
        EntityHistory.objects.filter(
            instance=instance,
            pk=_latest_history_pk(instance),
            entity__deleted_at__isnull=True,
        )
        .exclude(xml=instance.xml)
        .exclude(entity_id__in=updated_entity_ids)
        .select_related("entity__entity_list", "registration_form")
    )

    for history in dropped_history_qs:
        entity_key = (history.entity.entity_list.name, history.entity.uuid)

        # An inactive registration ignores an update the edit still requests.
        # Its answers stay pending against the last applied version.
        if mutation_cache.get_update_nodes(instance.xml, *entity_key):
            continue

        if mutation_cache.get_update_nodes(history.xml, *entity_key):
            history.entity.history.create(
                registration_form=history.registration_form,
                xml=instance.xml,
                instance=instance,
                form_version=instance.version,
                json=history.entity.json,
                created_by=instance.user,
                mutation_type=EntityHistory.MutationType.UPDATE,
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
    registration_form_qs = RegistrationForm.objects.filter(xform=instance.xform)

    # A form with only inactive registrations can still drop earlier updates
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

    # An edit can restore an earlier version's XML, so only each Entity's
    # latest update from this submission counts as already applied
    applied_entity_ids = set(
        EntityHistory.objects.filter(
            instance=instance, xml=instance.xml, pk=_latest_history_pk(instance)
        ).values_list("entity_id", flat=True)
    )
    updated_entity_ids = set()
    mutation_cache = _MutationCache()
    entity_node_groups = _group_entity_nodes(
        instance, registration_form_qs.filter(is_active=True)
    )

    for (registration_form, entity_uuid), group_nodes in entity_node_groups.items():
        created = False

        try:
            entity = Entity.objects.get(
                uuid=entity_uuid, entity_list=registration_form.entity_list
            )
        except Entity.DoesNotExist:
            create_index = next(
                (
                    index
                    for index, entity_node in enumerate(group_nodes)
                    if _is_mutation(entity_node, "create")
                ),
                None,
            )

            if create_index is None:
                continue

            entity = _create_entity_from_instance(
                instance,
                registration_form,
                group_nodes[create_index],
                mutation_cache,
            )
            group_nodes = group_nodes[create_index + 1 :]
            created = True

        update_nodes = [
            entity_node
            for entity_node in group_nodes
            if _is_mutation(entity_node, "update")
        ]

        if update_nodes:
            updated_entity_ids.add(entity.pk)

        # Re-saving an unchanged submission must not overwrite later updates
        if (
            update_nodes
            and entity.deleted_at is None
            and entity.pk not in applied_entity_ids
        ):
            applied_data = (
                None
                if created
                else _get_applied_entity_json(
                    instance, registration_form, entity, mutation_cache
                )
            )
            _update_entity_from_instance(
                entity,
                instance,
                registration_form,
                _get_entity_patch(
                    instance, registration_form, update_nodes, mutation_cache
                ),
                applied_data,
            )

    _record_dropped_updates(instance, updated_entity_ids, mutation_cache)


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

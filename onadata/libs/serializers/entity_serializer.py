# -*- coding: utf-8 -*-
"""
Entities serializer module.
"""

from django.db import transaction
from django.http import Http404
from django.utils.translation import gettext as _

from multidb.pinning import pin_this_thread, this_thread_is_pinned, unpin_this_thread
from pyxform.constants import ENTITIES_RESERVED_PREFIX, LABEL, NAME
from rest_framework import serializers
from rest_framework.reverse import reverse
from rest_framework.validators import UniqueTogetherValidator

from onadata.apps.logger.models import (
    Entity,
    EntityHistory,
    EntityList,
    EntityListProperty,
    FollowUpForm,
    Project,
    RegistrationForm,
    XForm,
)
from onadata.apps.logger.tasks import delete_entities_bulk_async
from onadata.libs.permissions import CAN_VIEW_PROJECT
from onadata.libs.utils.cache_tools import ELIST_NUM_ENTITIES, safe_cache_get
from onadata.libs.utils.entities_utils import lock_entity_ids, update_entity


class EntityListSerializer(serializers.ModelSerializer):
    """Default Serializer for EntityList"""

    def validate_name(self, value: str) -> str:
        """Validate `name` field

        Uses the same validation rules as PyXForm rules for dataset name
        """
        if value.startswith(ENTITIES_RESERVED_PREFIX):
            err_msg = f"May not start with reserved prefix {ENTITIES_RESERVED_PREFIX}."
            raise serializers.ValidationError(_(err_msg))

        if "." in value:
            raise serializers.ValidationError("May not include periods.")

        return value

    def validate_project(self, value: Project) -> Project:
        """Validate `project` field"""
        user = self.context["request"].user

        if not value.shared and not user.has_perm(CAN_VIEW_PROJECT, value):
            raise serializers.ValidationError(
                f'Invalid pk "{value.pk}" - object does not exist.',
                code="does_not_exist",
            )

        return value

    class Meta:
        model = EntityList
        fields = (
            "id",
            "name",
            "project",
            "date_created",
            "date_modified",
        )
        read_only_fields = (
            "date_created",
            "date_modified",
        )
        validators = [
            UniqueTogetherValidator(
                queryset=EntityList.objects.filter(deleted_at__isnull=True),
                fields=["name", "project"],
            )
        ]


class EntityListArraySerializer(serializers.HyperlinkedModelSerializer):
    """Serializer for an array of EntityList"""

    url = serializers.HyperlinkedIdentityField(
        view_name="entity_list-detail", lookup_field="pk"
    )
    project = serializers.HyperlinkedRelatedField(
        view_name="project-detail",
        lookup_field="pk",
        queryset=Project.objects.all(),
    )
    public = serializers.BooleanField(source="project.shared")
    num_registration_forms = serializers.SerializerMethodField()
    num_follow_up_forms = serializers.SerializerMethodField()
    num_entities = serializers.SerializerMethodField()

    def get_num_registration_forms(self, obj: EntityList) -> int:
        """Returns number of RegistrationForms for EntityList object"""
        return obj.registration_forms.count()

    def get_num_follow_up_forms(self, obj: EntityList) -> int:
        """Returns number of FollowUpForms consuming Entities from dataset"""
        return obj.follow_up_forms.count()

    def get_num_entities(self, obj: EntityList) -> int:
        """Returns number of Entities in the dataset

        Adds cached counter to database counter
        """
        cached_counter = safe_cache_get(f"{ELIST_NUM_ENTITIES}{obj.pk}", 0)

        return obj.num_entities + cached_counter

    class Meta:
        model = EntityList
        fields = (
            "url",
            "id",
            "name",
            "project",
            "public",
            "date_created",
            "date_modified",
            "num_registration_forms",
            "num_follow_up_forms",
            "num_entities",
        )


class RegistrationFormInlineSerializer(serializers.HyperlinkedModelSerializer):
    """Inline serializer for RegistrationForm"""

    title = serializers.CharField(source="xform.title")
    xform = serializers.HyperlinkedRelatedField(
        view_name="xform-detail",
        lookup_field="pk",
        queryset=XForm.objects.all(),
    )
    id_string = serializers.CharField(source="xform.id_string")
    save_to = serializers.SerializerMethodField()

    def get_save_to(self, obj: RegistrationForm) -> list[str]:
        """Returns the save_to fields defined in the XLSForm"""
        return list(obj.get_save_to().keys())

    class Meta:
        model = RegistrationForm
        fields = (
            "title",
            "xform",
            "id_string",
            "save_to",
        )


class FollowUpFormInlineSerializer(serializers.HyperlinkedModelSerializer):
    """Inline serializer for FollowUpForm"""

    title = serializers.CharField(source="xform.title")
    xform = serializers.HyperlinkedRelatedField(
        view_name="xform-detail",
        lookup_field="pk",
        queryset=XForm.objects.all(),
    )
    id_string = serializers.CharField(source="xform.id_string")

    class Meta:
        model = FollowUpForm
        fields = (
            "title",
            "xform",
            "id_string",
        )


class EntityListDetailSerializer(EntityListArraySerializer):
    """Serializer for EntityList detail"""

    registration_forms = RegistrationFormInlineSerializer(many=True, read_only=True)
    follow_up_forms = FollowUpFormInlineSerializer(many=True, read_only=True)

    class Meta:
        model = EntityList
        fields = (
            "id",
            "name",
            "project",
            "public",
            "date_created",
            "date_modified",
            "num_registration_forms",
            "num_follow_up_forms",
            "num_entities",
            "registration_forms",
            "follow_up_forms",
        )


class EntitySerializer(serializers.ModelSerializer):
    """Serializer for Entity"""

    label = serializers.CharField(write_only=True, required=False)
    data = serializers.JSONField(write_only=True, required=False)
    # pylint: disable-next=invalid-name
    baseVersion = serializers.IntegerField(  # noqa: N815
        source="base_version", write_only=True, required=False
    )

    def validate_data(self, value):
        """Validate and cast `data` field values to strings"""
        allowed_properties = set(self.context["entity_list"].properties)
        invalid_properties = [
            key for key in value.keys() if key not in allowed_properties
        ]

        if invalid_properties:
            invalid_properties_str = ", ".join(invalid_properties)

            raise serializers.ValidationError(
                _(
                    f"Invalid dataset properties: {invalid_properties_str}. "
                    f"Allowed properties are: {', '.join(allowed_properties)}."
                )
            )

        parsed_value = {}
        invalid_properties = []

        for key, val in value.items():
            if val is None:
                invalid_properties.append(key)

            else:
                parsed_value[key] = str(val)

        if invalid_properties:
            invalid_properties_str = ", ".join(invalid_properties)

            raise serializers.ValidationError(
                _(
                    f"Invalid dataset properties: {invalid_properties_str}. "
                    f"Nulls are not allowed"
                )
            )

        return parsed_value

    def validate_uuid(self, value):
        """Validate `uuid` field"""
        if self.instance is not None:
            if value != self.instance.uuid:
                raise serializers.ValidationError(
                    _("An Entity's uuid can't be changed.")
                )

            return value

        if value.version != 4:
            raise serializers.ValidationError(_("Must be a version 4 UUID."))

        if Entity.objects.filter(
            entity_list=self.context["entity_list"], uuid=value
        ).exists():
            raise serializers.ValidationError(
                _("An Entity with that uuid already exists.")
            )

        return value

    def validate(self, attrs):
        """Override `validate`"""
        if self.instance is None:
            # Create operation
            data = attrs.get("data")
            label = attrs.get("label")

            if data is None:
                raise serializers.ValidationError(
                    {"data": _("This field is required.")}
                )

            if not data:
                raise serializers.ValidationError(
                    {"data": _("This field may not be empty.")}
                )

            if label is None:
                raise serializers.ValidationError(
                    {"label": _("This field is required.")}
                )

        return super().validate(attrs)

    def _lock_uuid(self, entity_uuid):
        """Lock `entity_uuid` in the Entity List and check that it is still free

        A submission creating the same Entity holds these locks, so the caller
        waits for it instead of deadlocking on the unique uuid.
        """
        lock_entity_ids({(self.context["entity_list"].pk, str(entity_uuid))})
        # use_master keeps one entry state per thread, which nested calls overwrite
        was_pinned = this_thread_is_pinned()
        pin_this_thread()

        try:
            self.validate_uuid(entity_uuid)
        except serializers.ValidationError as exc:
            raise serializers.ValidationError({"uuid": exc.detail}) from exc
        finally:
            if not was_pinned:
                unpin_this_thread()

    @transaction.atomic()
    def create(self, validated_data):
        """Override `create`"""
        data = {key: val for key, val in validated_data.pop("data").items() if val}
        label = validated_data.pop("label")
        validated_data.pop("base_version", None)
        entity_list = self.context["entity_list"]
        entity_uuid = validated_data.get("uuid")

        if entity_uuid is not None:
            self._lock_uuid(entity_uuid)

        entity = super().create(
            {
                **validated_data,
                "json": {"label": label, **data},
                "entity_list": entity_list,
            }
        )
        entity.history.create(
            json=entity.json,
            created_by=self.context["request"].user,
            mutation_type=EntityHistory.MutationType.CREATE,
            version=entity.version,
        )

        return entity

    @transaction.atomic()
    def update(self, instance, validated_data):
        """Override `update`"""
        data = validated_data.pop("data", {})
        label = validated_data.pop("label", None)

        def merge(entity_json):
            updated_json = {**entity_json}

            if label:
                updated_json["label"] = label

            for key, value in data.items():
                if value:
                    updated_json[key] = value
                else:
                    # Unset property
                    updated_json.pop(key, None)

            return updated_json

        entity = update_entity(
            instance,
            merge,
            base_version=validated_data.get("base_version"),
            created_by=self.context["request"].user,
        )

        if entity is None:
            raise Http404(_("Entity not found."))

        return entity

    def to_representation(self, instance):
        data = super().to_representation(instance)
        instance_json = data.pop("json")

        return {**data, "data": instance_json}

    class Meta:
        model = Entity
        fields = (
            "id",
            "uuid",
            "version",
            "date_created",
            "date_modified",
            "json",
            "label",
            "data",
            "baseVersion",
        )
        read_only_fields = ("json", "version")


class EntityArraySerializer(EntitySerializer):
    """Serializer for a list of Entities"""

    url = serializers.SerializerMethodField()

    def get_url(self, obj):
        """Returns the URL to an Entity list."""
        entity_list = self.context["entity_list"]
        request = self.context["request"]
        response_format = self.context.get("format")
        kwargs = {"pk": entity_list.pk, "entity_pk": obj.pk}

        return reverse(
            "entity_list-entities",
            kwargs=kwargs,
            request=request,
            format=response_format,
        )

    class Meta:
        model = Entity
        fields = (
            "url",
            "id",
            "uuid",
            "version",
            "date_created",
            "json",
            "label",
            "data",
        )


# pylint: disable=abstract-method
class EntityDeleteSerializer(serializers.Serializer):
    """Serializer for deleting Entities"""

    entity_ids = serializers.ListField(child=serializers.IntegerField())

    def validate_entity_ids(self, ids):
        entities = Entity.objects.filter(
            pk__in=ids, deleted_at__isnull=True, entity_list=self.context["entity_list"]
        )

        if entities.count() != len(ids):
            raise serializers.ValidationError(
                "One or more entities does not exist.", code="does_not_exist"
            )

        return ids

    def save(self, **kwargs):
        entity_ids = self.validated_data["entity_ids"]

        delete_entities_bulk_async.delay(
            entity_ids, self.context["request"].user.username
        )


class ImportEntitiesSerializer(serializers.Serializer):
    """Serializer for importing entities"""

    csv_file = serializers.FileField()
    label_column = serializers.CharField(required=False)
    uuid_column = serializers.CharField(required=False)

    def validate_csv_file(self, value):
        """Validate `csv_file` field"""
        if not value.name.lower().endswith(".csv"):
            raise serializers.ValidationError("CSV file is required.")
        return value


class PropertySerializer(serializers.ModelSerializer):
    """Serializer for EntityList property"""

    def validate_name(self, value: str) -> str:
        """Validate `name` field

        Uses the same validation rules as PyXForm rules for field name
        """
        if value.startswith(ENTITIES_RESERVED_PREFIX):
            err_msg = f"May not start with reserved prefix {ENTITIES_RESERVED_PREFIX}."
            raise serializers.ValidationError(_(err_msg))

        if value in {NAME, LABEL}:
            err_msg = f"{value} is reserved."
            raise serializers.ValidationError(_(err_msg))

        return value

    def validate(self, attrs):
        # Properties should be case-senstive
        exists = EntityListProperty.objects.filter(
            name__iexact=attrs["name"], entity_list=attrs["entity_list"]
        ).exists()

        if exists:
            raise serializers.ValidationError(_("Property already exists."))

        return super().validate(attrs)

    def create(self, validated_data):
        data = {
            **validated_data,
            "source": EntityListProperty.Source.API,
            "created_by": self.context["request"].user,
        }
        return super().create(data)

    class Meta:
        model = EntityListProperty
        fields = (
            "name",
            "entity_list",
        )
        validators = [
            UniqueTogetherValidator(
                queryset=EntityListProperty.objects.all(),
                fields=["name", "entity_list"],
                message=_("Property already exists."),
            )
        ]

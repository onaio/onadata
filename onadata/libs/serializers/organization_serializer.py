# -*- coding: utf-8 -*-
"""
Organization Serializer
"""

from django.contrib.auth import get_user_model
from django.contrib.contenttypes.models import ContentType
from django.db.models.query import QuerySet
from django.utils.translation import gettext as _

from rest_framework import serializers

from onadata.apps.api import tools
from onadata.apps.api.models import OrganizationProfile
from onadata.apps.api.tools import (
    _get_first_last_names,
    get_organization_members,
    get_organization_owners,
)
from onadata.apps.logger.models import KMSKey
from onadata.apps.main.forms import RegistrationFormUserProfile
from onadata.apps.main.models.user_profile import UserProfile
from onadata.libs.exceptions import EncryptionError
from onadata.libs.kms.tools import rotate_key
from onadata.libs.permissions import CAN_ADD_ORGANIZATION_PROJECT, get_role_in_org
from onadata.libs.serializers.fields.json_field import JsonField
from onadata.libs.serializers.user_profile_serializer import (
    get_audit_values,
    send_profile_updated_message,
)
from onadata.libs.stepup.capabilities import onadata_manages_second_factor
from onadata.libs.stepup.policy import (
    ALL_ORG_ACTIONS,
    ORG_SCOPED_ACTIONS,
    org_two_factor_action_choices,
)

# pylint: disable=invalid-name
User = get_user_model()

# Organization profile attributes whose changes are audit logged.
ORGANIZATION_AUDIT_FIELDS = (
    "name",
    "email",
    "city",
    "country",
    "home_page",
    "twitter",
    "description",
    "require_auth",
    "address",
    "phonenumber",
    "two_factor_required_actions",
)


class KMSKeyInlineSerializer(serializers.ModelSerializer):
    """Serializer for KMSKey model."""

    is_automatic = serializers.SerializerMethodField()

    def get_is_automatic(self, obj):
        """Whether the key was created automatically."""
        if obj.created_by is None:
            return True

        return False

    class Meta:
        model = KMSKey
        fields = (
            "id",
            "description",
            "date_created",
            "is_active",
            "is_expired",
            "expiry_date",
            "grace_end_date",
            "is_automatic",
        )


class OrganizationSerializer(serializers.HyperlinkedModelSerializer):
    """
    Organization profile serializer
    """

    url = serializers.HyperlinkedIdentityField(
        view_name="organizationprofile-detail", lookup_field="user"
    )
    org = serializers.CharField(source="user.username", max_length=30)
    user = serializers.HyperlinkedRelatedField(
        view_name="user-detail", lookup_field="username", read_only=True
    )
    email = serializers.EmailField(allow_blank=True)
    creator = serializers.HyperlinkedRelatedField(
        view_name="user-detail", lookup_field="username", read_only=True
    )
    users = serializers.SerializerMethodField()
    metadata = JsonField(required=False)
    name = serializers.CharField(max_length=30)
    encryption_keys = serializers.SerializerMethodField()
    # Every action, plus "all", each no longer than the longest action, so a
    # long list or entry is refused before each entry is checked and echoed
    # back.
    two_factor_required_actions = serializers.ListField(
        child=serializers.CharField(max_length=max(map(len, ORG_SCOPED_ACTIONS))),
        required=False,
        max_length=len(ORG_SCOPED_ACTIONS) + 1,
        help_text=(
            "The gated actions for which a member needs a second factor on "
            'what the organisation owns, or ["all"]. A list that is not empty '
            "also covers org-two-factor-policy, remove-org-admin, "
            "transfer-project, grant-org-admin, share-project-admin, "
            "share-form-admin, share-team-admin and invite-project-admin, "
            "though the list does not show them."
        ),
    )
    two_factor_action_choices = serializers.SerializerMethodField()

    class Meta:
        model = OrganizationProfile
        exclude = ("created_by", "is_organization", "organization")
        owner_only_fields = (
            "metadata",
            "email",
            "encryption_keys",
            "two_factor_required_actions",
            "two_factor_action_choices",
        )

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)

        if self.instance and hasattr(self.Meta, "owner_only_fields"):
            request = self.context.get("request")
            is_owner = (
                request
                and request.user
                and request.user.has_perm(CAN_ADD_ORGANIZATION_PROJECT, self.instance)
            )
            if isinstance(self.instance, QuerySet) or not is_owner or not request:
                for field in getattr(self.Meta, "owner_only_fields"):
                    self.fields.pop(field)

    def update(self, instance, validated_data):
        """Update organization profile properties."""
        old_values = get_audit_values(instance, ORGANIZATION_AUDIT_FIELDS)
        # update the user model
        if "name" in validated_data:
            first_name, last_name = _get_first_last_names(validated_data.get("name"))
            instance.user.first_name = first_name
            instance.user.last_name = last_name

        if "email" in validated_data:
            instance.email = validated_data.pop("email")

        instance.user.save()
        instance = super().update(instance, validated_data)
        send_profile_updated_message(
            instance,
            old_values,
            ORGANIZATION_AUDIT_FIELDS,
            self.context["request"].user,
        )

        return instance

    def create(self, validated_data):
        """Create an organization profile."""
        org = validated_data.get("user")
        if org:
            org = org.get("username")

        org_name = validated_data.get("name", None)
        creator = None

        if "request" in self.context:
            creator = self.context["request"].user
            validated_data["host"] = self.context["request"].get_host()

        validated_data["organization"] = org_name

        profile = tools.create_organization_object(org, creator, validated_data)
        # Setting this on a new organisation needs no grant, unlike changing
        # it later. The organisation owns nothing yet, so a requirement can
        # only add protection.
        if "two_factor_required_actions" in validated_data:
            profile.two_factor_required_actions = validated_data[
                "two_factor_required_actions"
            ]
        profile.save()

        return profile

    def get_encryption_keys(self, obj):
        """Get the encryption keys for organization."""
        content_type = ContentType.objects.get_for_model(OrganizationProfile)
        kms_key_qs = KMSKey.objects.filter(
            content_type=content_type, object_id=obj.pk, disabled_at__isnull=True
        ).order_by("-date_created")

        return KMSKeyInlineSerializer(kms_key_qs, many=True).data

    def get_two_factor_action_choices(self, obj):  # pylint: disable=unused-argument
        """The actions this deployment gates that an organisation can require
        two-factor for. An empty list where OnaData does not own the second
        factor."""
        if not onadata_manages_second_factor():
            return []
        return org_two_factor_action_choices()

    def validate_two_factor_required_actions(self, value):
        """Return the actions deduplicated and sorted. Each must be one an
        organisation can require two-factor for, or the list must be exactly
        ``["all"]``.

        Where OnaData does not own the second factor, the requirement has no
        effect, so only an empty list is valid. An owner can then still clear
        a requirement."""
        actions = sorted(set(value))
        if actions and not onadata_manages_second_factor():
            raise serializers.ValidationError(
                _(
                    "This server does not manage two-factor authentication. An "
                    "organisation cannot require it here."
                )
            )
        if ALL_ORG_ACTIONS in actions and len(actions) > 1:
            raise serializers.ValidationError(
                _('"%(all)s" cannot be combined with other actions.')
                % {"all": ALL_ORG_ACTIONS}
            )
        unknown = [
            action
            for action in actions
            if action != ALL_ORG_ACTIONS and action not in ORG_SCOPED_ACTIONS
        ]
        if unknown:
            raise serializers.ValidationError(
                _("An organisation cannot require two-factor for: %(actions)s.")
                % {"actions": ", ".join(unknown)}
            )
        return actions

    def validate_org(self, value):
        """
        Validate organization name.
        """
        org = value.lower() if isinstance(value, str) else value

        if org in RegistrationFormUserProfile.RESERVED_USERNAMES:
            raise serializers.ValidationError(
                _(f"{org} is a reserved name, please choose another")
            )
        if not RegistrationFormUserProfile.legal_usernames_re.search(org):
            raise serializers.ValidationError(
                _(
                    "Organization may only contain alpha-numeric characters and "
                    "underscores"
                )
            )
        if User.objects.filter(username__iexact=org).exists():
            raise serializers.ValidationError(_(f"Organization {org} already exists."))

        return org

    def get_users(self, obj):
        """
        Return organization members.
        """

        def _create_user_list(user_list):
            users_list = []
            for u in user_list:
                try:
                    profile = u.profile
                except UserProfile.DoesNotExist:
                    profile = UserProfile.objects.create(user=u)

                users_list.append(
                    {
                        "user": u.username,
                        "role": get_role_in_org(u, obj),
                        "first_name": u.first_name,
                        "last_name": u.last_name,
                        "gravatar": profile.gravatar,
                    }
                )
            return users_list

        members = get_organization_members(obj) if obj else []
        owners = get_organization_owners(obj) if obj else []

        if owners and members:
            members = members.exclude(username__in=[user.username for user in owners])

        members_list = _create_user_list(members)
        owners_list = _create_user_list(owners)

        return owners_list + members_list


# pylint: disable=abstract-method
class RotateOrganizationKeySerializer(serializers.Serializer):
    """Serializer for manual key rotation."""

    user = serializers.HyperlinkedRelatedField(
        view_name="user-detail", lookup_field="username", read_only=True
    )
    id = serializers.IntegerField()
    rotation_reason = serializers.CharField(required=False, max_length=255)

    def validate_id(self, value):
        """Resolve the id to one of the organization's own keys."""
        organization = self.context["organization"]

        try:
            kms_key = KMSKey.objects.get(
                id=value,
                content_type=ContentType.objects.get_for_model(OrganizationProfile),
                object_id=organization.pk,
            )

        except KMSKey.DoesNotExist as exc:
            raise serializers.ValidationError(
                _("Key does not exist."), code="does_not_exist"
            ) from exc

        if kms_key.disabled_at:
            raise serializers.ValidationError(_("Key is inactive."))

        if kms_key.rotated_at:
            raise serializers.ValidationError(_("Key already rotated."))

        return kms_key

    def save(self, **kwargs):
        try:
            return rotate_key(
                self.validated_data["id"],
                rotated_by=self.context["request"].user,
                rotation_reason=self.validated_data.get("rotation_reason"),
            )
        except EncryptionError as exc:
            raise serializers.ValidationError({"id": f"{exc}"})

# -*- coding: utf-8 -*-
"""
The /api/v1/orgs API implementation

List, Retrieve, Update, Create/Register Organizations.
"""

import json
from functools import cached_property

from django.conf import settings
from django.contrib.auth import get_user_model
from django.db import transaction
from django.utils.module_loading import import_string

from rest_framework import status
from rest_framework.decorators import action
from rest_framework.response import Response
from rest_framework.viewsets import ModelViewSet
from reversion.views import RevisionMixin

from onadata.apps.api import permissions
from onadata.apps.api.models.organization_profile import (
    OrganizationProfile,
    get_organization_members_team,
)
from onadata.apps.api.models.team import Team
from onadata.apps.api.tools import (
    get_baseviewset_class,
    get_org_profile_cache_key,
    invalidate_organization_cache,
)
from onadata.apps.messaging.constants import KMS_KEY, KMS_KEY_ROTATED
from onadata.apps.messaging.serializers import send_message
from onadata.libs.filters import (
    OrganizationPermissionFilter,
    OrganizationsSharedWithUserFilter,
)
from onadata.libs.mixins.authenticate_header_mixin import AuthenticateHeaderMixin
from onadata.libs.mixins.cache_control_mixin import CacheControlMixin
from onadata.libs.mixins.etags_mixin import ETagsMixin
from onadata.libs.mixins.object_lookup_mixin import ObjectLookupMixin
from onadata.libs.permissions import ManagerRole, OwnerRole
from onadata.libs.serializers.organization_member_serializer import (
    OrganizationMemberListSerializer,
    OrganizationMemberSerializer,
)
from onadata.libs.serializers.organization_serializer import (
    KMSKeyInlineSerializer,
    OrganizationSerializer,
    RotateOrganizationKeySerializer,
)
from onadata.libs.stepup import RequiresStepUp
from onadata.libs.stepup.drf import gated_section, lock_rows, locked
from onadata.libs.stepup.gate import changed_gated_actions
from onadata.libs.stepup.owners import new_role_owners, team_holding_owners
from onadata.libs.stepup.policy import (
    GATE_GRANT_ORG_ADMIN,
    GATE_ORG_TWO_FACTOR_POLICY,
    GATE_REMOVE_ORG_ADMIN,
    GATE_REQUIRE_AUTH,
    GATE_ROTATE_ORG_KEY,
    GATE_SHARE_TEAM_ADMIN,
    gated_actions,
    is_gated,
)
from onadata.libs.stepup.sharing import (
    admin_role,
    holds_roles,
    member_admin_roles,
    team_reaches_admin_role,
)
from onadata.libs.utils.cache_tools import (
    safe_cache_delete,
    safe_cache_get,
    safe_cache_set,
)
from onadata.libs.utils.common_tags import MEMBERS
from onadata.libs.utils.common_tools import merge_dicts

BaseViewset = get_baseviewset_class()
User = get_user_model()


def _changes(organization, validated_data, field):
    current = getattr(organization, field)
    return validated_data.get(field, current) != current


#: Organisation roles that control it, highest first.
_ORG_ADMIN_RANKS = {OwnerRole.name: 2, ManagerRole.name: 1}


def _org_admin_rank(user, organization) -> int:
    """How much control ``user`` holds over ``organization``, 0 for none."""
    if organization.is_organization_owner(user) or OwnerRole.user_has_role(
        user, organization
    ):
        return _ORG_ADMIN_RANKS[OwnerRole.name]
    if ManagerRole.user_has_role(user, organization):
        return _ORG_ADMIN_RANKS[ManagerRole.name]
    return 0


def _removes_org_admin(organization, member, validated_data) -> bool:
    """Whether the member change removes the member that ``member()`` returns
    from an owner or manager role, or moves them to a lower one. Adding a
    member with no role leaves their organisation role as it is, so the
    member is not read."""
    removes = bool(validated_data.get("remove"))
    role_name = validated_data.get("role")
    if not removes and role_name is None:
        return False
    current = _org_admin_rank(member(), organization)
    if not current:
        return False
    return removes or _ORG_ADMIN_RANKS.get(role_name, 0) < current


def _removal_change(organization, member, validated_data):
    """The ``(action, changed)`` pair for removing an owner or manager.
    ``member`` returns the member, and is called only when the action is
    gated."""
    return (
        GATE_REMOVE_ORG_ADMIN,
        lambda: _removes_org_admin(organization, member, validated_data),
    )


def _teams_joined(organization, members_team, user, role_name):
    """The teams that adding ``user`` as ``role_name`` puts them in and that
    they are not in yet."""
    teams = [members_team]
    if role_name == OwnerRole.name:
        teams.extend(
            Team.objects.filter(
                organization=organization.user,
                name=f"{organization.user.username}#{Team.OWNER_TEAM_NAME}",
            )
        )
    return [team for team in teams if not team.user_set.filter(pk=user.pk).exists()]


#: The actions a member change can make.
_MEMBER_GATES = (GATE_GRANT_ORG_ADMIN, GATE_SHARE_TEAM_ADMIN, GATE_REMOVE_ORG_ADMIN)


class _MemberChange:
    """The member change that ``validated_data`` makes in ``organization``.

    Each row is read once, and only for a gate that needs it."""

    def __init__(self, organization, validated_data):
        self.organization = organization
        self.validated_data = validated_data

    @property
    def _role_name(self):
        return self.validated_data.get("role")

    @cached_property
    def member(self):
        """The user the change names, read when a gate first needs them."""
        return User.objects.get(username=self.validated_data["username"])

    @cached_property
    def _members_team(self):
        return get_organization_members_team(self.organization)

    @cached_property
    def _new_teams(self):
        return _teams_joined(
            self.organization, self._members_team, self.member, self._role_name
        )

    @cached_property
    def _project_roles(self):
        return member_admin_roles(
            self.organization.user.project_org.all(),
            self._members_team,
            self.member,
            self._role_name,
        )

    def _appoints_org_admin(self):
        role = admin_role(self._role_name)
        return role is not None and not role.user_has_role(
            self.member, self.organization
        )

    def _appoints_project_or_form_admin(self):
        return any(
            team_reaches_admin_role(team) for team in self._new_teams
        ) or not holds_roles(self.member, self._project_roles)

    def removal_change(self):
        """The ``(action, changed)`` pair for removing an owner or manager."""
        return _removal_change(
            self.organization, lambda: self.member, self.validated_data
        )

    def gated_changes(self):
        """The ``(action, changed)`` pairs of a change that removes nobody."""
        return (
            (GATE_GRANT_ORG_ADMIN, self._appoints_org_admin),
            (GATE_SHARE_TEAM_ADMIN, self._appoints_project_or_form_admin),
            self.removal_change(),
        )

    def _project_and_form_owners(self):
        yield self.organization.user_id
        if self._new_teams:
            yield from team_holding_owners(self._new_teams)
        yield from new_role_owners(self._project_roles, (self.member,))

    def owners(self):
        """The owners of what each gated action of the change touches."""
        return {
            GATE_GRANT_ORG_ADMIN: (self.organization.user_id,),
            GATE_SHARE_TEAM_ADMIN: self._project_and_form_owners(),
            GATE_REMOVE_ORG_ADMIN: (self.organization.user_id,),
        }


def serializer_from_settings():
    """Return the OrganizationSerializer either from settings or the default."""
    if settings.ORG_PROFILE_SERIALIZER:
        return import_string(settings.ORG_PROFILE_SERIALIZER)

    return OrganizationSerializer


# pylint: disable=too-many-ancestors
class OrganizationProfileViewSet(
    AuthenticateHeaderMixin,
    CacheControlMixin,
    ETagsMixin,
    ObjectLookupMixin,
    RevisionMixin,
    RequiresStepUp,
    BaseViewset,
    ModelViewSet,
):
    """
    List, Retrieve, Update, Create/Register Organizations.
    """

    queryset = OrganizationProfile.objects.filter(user__is_active=True)
    serializer_class = serializer_from_settings()
    lookup_field = "user"
    permission_classes = [permissions.OrganizationProfilePermissions]
    filter_backends = (OrganizationPermissionFilter, OrganizationsSharedWithUserFilter)
    api_version = "v1"

    def get_serializer_class(self):
        """Override `get_serializer_class` method"""
        if self.action == "rotate_key":
            return RotateOrganizationKeySerializer

        return super().get_serializer_class()

    def retrieve(self, request, *args, **kwargs):
        """Get organization from cache or db"""
        organization = self.get_object()
        cache_key = get_org_profile_cache_key(
            request.user, organization, self.api_version
        )
        cached_org = safe_cache_get(cache_key)

        if cached_org:
            return Response(cached_org)

        response = super().retrieve(request, *args, **kwargs)
        safe_cache_set(cache_key, response.data)
        return response

    def create(self, request, *args, **kwargs):
        """Create and cache organization"""
        response = super().create(request, *args, **kwargs)
        organization = response.data
        username = organization.get("org")
        organization_profile = OrganizationProfile.objects.get(user__username=username)
        cache_key = get_org_profile_cache_key(
            request.user, organization_profile, self.api_version
        )
        safe_cache_set(cache_key, organization)
        return response

    def destroy(self, request, *args, **kwargs):
        """Clear cache and destroy organization"""
        organization = self.get_object()
        refusal = self.check_step_up(
            request, GATE_REMOVE_ORG_ADMIN, owners=(organization.user_id,)
        )
        if refusal is not None:
            return refusal
        cache_key = get_org_profile_cache_key(
            request.user, organization, self.api_version
        )
        safe_cache_delete(cache_key)
        return super().destroy(request, *args, **kwargs)

    def _settings_refusal(self, request, organization, validated_data):
        """Refuse a gated change to the organisation's settings, or None.

        An organisation's profile is a UserProfile, so toggling its
        require_auth needs the same proof as on a personal profile.
        """
        return self.gated_change_refusal(
            request,
            (
                (
                    GATE_REQUIRE_AUTH,
                    _changes(organization, validated_data, "require_auth"),
                ),
                (
                    GATE_ORG_TWO_FACTOR_POLICY,
                    _changes(
                        organization, validated_data, "two_factor_required_actions"
                    ),
                ),
            ),
            owners=(organization.user_id,),
        )

    @staticmethod
    def _lock_member_teams(organization):
        """Lock the members and Owners teams of ``organization`` where an action
        is gated. Call it in a gated section, before the member check.

        A team join locks its team row before it checks and writes too, so the
        two cannot deadlock. After the lock, the check reads the members that a
        concurrent change committed."""
        if gated_actions():
            username = organization.user.username
            names = (f"{username}#{MEMBERS}", f"{username}#{Team.OWNER_TEAM_NAME}")
            lock_rows(Team, name__in=names)

    def member_role_refusal(self, request, organization, validated_data):
        """Refuse a member change that appoints an admin without a grant.

        An organisation owner or manager can change every gated setting with
        their own factor. Adding a member, even one already added, also shares
        every organisation project with them and puts them in the members
        team, and an owner in the Owners team. That can make them an owner or
        manager of a project or form. One grant covers both, under the first
        audience the deployment gates.

        A member who already holds every role the shares grant needs no
        grant. Where ``share-team-admin`` is gated, those shares are then
        marked ``repeat_only`` in ``validated_data``, as for a project share,
        also when a grant covers another change of the request.

        Removing or demoting an owner or manager is gated too.

        Call it in a gated section, after ``_lock_member_teams``."""
        username = validated_data.get("username")
        if not username or not any(map(is_gated, _MEMBER_GATES)):
            return None
        change = _MemberChange(organization, validated_data)
        if validated_data.get("remove"):
            return self.gated_change_refusal(
                request, (change.removal_change(),), owners=(organization.user_id,)
            )
        gated = changed_gated_actions(change.gated_changes())
        refusal = None
        if gated:
            refusal = self.check_step_up(
                request,
                gated[0],
                owners=change.owners(),
                covers=((action, True) for action in gated[1:]),
            )
        if (
            refusal is None
            and is_gated(GATE_SHARE_TEAM_ADMIN)
            and GATE_SHARE_TEAM_ADMIN not in gated
        ):
            validated_data["repeat_only"] = True
        return refusal

    def _locked_for_update(self, request, instance):
        # A requirement set while nothing is gated takes effect once gating
        # starts, so a concurrent save must not write an old one back.
        # ``gated_update`` opens a transaction only where an action is gated,
        # so ``update`` opens it.
        return locked(instance)

    def update(self, request, *args, **kwargs):  # pylint: disable=unused-argument
        """Update org in cache and db"""
        with transaction.atomic():
            response = self.gated_update(
                request,
                lambda organization, data: self._settings_refusal(
                    request, organization, data
                ),
                partial=kwargs.get("partial", False),
            )
        if not status.is_success(response.status_code):
            return response
        organization = self.get_object()
        invalidate_organization_cache(organization.user.username)
        cache_key = get_org_profile_cache_key(
            request.user, organization, self.api_version
        )
        safe_cache_set(cache_key, response.data)
        return response

    @action(methods=["DELETE", "GET", "POST", "PUT"], detail=True)
    def members(self, request, *args, **kwargs):
        """Return organization members."""
        organization = self.get_object()

        if request.method == "GET":
            data = self.serializer_class(
                organization, context={"request": request}
            ).data
            # pylint: disable=attribute-defined-outside-init
            self.etag_data = json.dumps(data)

            return Response(OrganizationMemberListSerializer(organization).data)

        # Writes take their input from the request body; DELETE also accepts
        # the query string because clients cannot reliably send a DELETE body.
        # The body takes precedence so the username the permission check
        # authorized is the one acted on.
        query_params = request.query_params.dict() if request.method == "DELETE" else {}
        data = merge_dicts(
            query_params, request.data, {"organization": organization.pk}
        )

        if request.method == "POST" and "username" not in data:
            data["username"] = None

        if request.method == "DELETE":
            data["remove"] = True

        if request.method == "PUT" and "role" not in data:
            data["role"] = None

        serializer = OrganizationMemberSerializer(data=data)

        if not serializer.is_valid():
            return Response(data=serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        with gated_section():
            self._lock_member_teams(organization)
            refusal = self.member_role_refusal(
                request, organization, serializer.validated_data
            )
            if refusal is not None:
                return refusal
            serializer.save()

        data = self.serializer_class(organization, context={"request": request}).data
        # pylint: disable=attribute-defined-outside-init
        self.etag_data = json.dumps(data)
        resp_status = (
            status.HTTP_201_CREATED if request.method == "POST" else status.HTTP_200_OK
        )

        return Response(status=resp_status, data=serializer.data)

    @action(methods=["POST"], detail=True, url_path="rotate-key")
    def rotate_key(self, request, *args, **kwargs):
        """Manually rotate KMS key."""
        # Checks if user has permission to rotate key
        organization = self.get_object()
        serializer = self.get_serializer(
            data=request.data,
            context={**self.get_serializer_context(), "organization": organization},
        )
        serializer.is_valid(raise_exception=True)
        refusal = self.check_step_up(
            request, GATE_ROTATE_ORG_KEY, owners=(organization.user_id,)
        )
        if refusal is not None:
            return refusal
        old_key = serializer.validated_data["id"]
        new_key = serializer.save()
        # Capture audit log
        send_message(
            instance_id=old_key.id,
            target_id=old_key.id,
            target_type=KMS_KEY,
            user=request.user,
            message_verb=KMS_KEY_ROTATED,
        )
        data = KMSKeyInlineSerializer(new_key).data
        return Response(data, status=status.HTTP_200_OK)

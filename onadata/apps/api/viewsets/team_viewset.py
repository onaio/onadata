# -*- coding: utf-8 -*-
"""
The /teams API endpoint implementation.
"""
from itertools import chain

from django.contrib.auth import get_user_model
from django.db import DEFAULT_DB_ALIAS
from django.utils.translation import gettext as _

from rest_framework import status
from rest_framework.decorators import action
from rest_framework.exceptions import PermissionDenied
from rest_framework.permissions import DjangoObjectPermissions
from rest_framework.response import Response
from rest_framework.viewsets import ModelViewSet
from rest_framework_guardian.filters import ObjectPermissionsFilter

from onadata.apps.api.models import OrganizationProfile, Team
from onadata.apps.api.models.organization_profile import is_organization_owners_team
from onadata.apps.api.tools import (
    add_user_to_team,
    get_baseviewset_class,
    remove_user_from_team,
)
from onadata.libs.data import strtobool
from onadata.libs.filters import TeamOrgFilter
from onadata.libs.mixins.authenticate_header_mixin import AuthenticateHeaderMixin
from onadata.libs.mixins.cache_control_mixin import CacheControlMixin
from onadata.libs.mixins.etags_mixin import ETagsMixin
from onadata.libs.permissions import (
    ROLES,
    ManagerRole,
    is_anonymous_username,
    is_organization_admin,
)
from onadata.libs.serializers.share_team_project_serializer import (
    RemoveTeamFromProjectSerializer,
    ShareTeamProjectSerializer,
)
from onadata.libs.serializers.team_serializer import TeamSerializer
from onadata.libs.stepup import RequiresStepUp
from onadata.libs.stepup.drf import (
    gated_section,
    lock_project_shares_for_gates,
    locked_for_gates,
)
from onadata.libs.stepup.gate import changed_gated_actions
from onadata.libs.stepup.owners import form_owners, team_owners
from onadata.libs.stepup.policy import (
    ADMIN_ROLE_NAMES,
    GATE_GRANT_ORG_ADMIN,
    GATE_REMOVE_ORG_ADMIN,
    GATE_SHARE_TEAM_ADMIN,
    is_gated,
)
from onadata.libs.stepup.sharing import (
    grants_admin_role,
    holds_roles,
    reapplying_appoints_admins,
    team_reaches_admin_role,
    team_share_admin_forms,
)
from onadata.libs.utils.common_tools import merge_dicts

# pylint: disable=invalid-name
BaseViewset = get_baseviewset_class()
# pylint: disable=invalid-name
User = get_user_model()


def _team_holds_role(team, project, role):
    """Whether sharing ``project`` with ``team`` as ``role`` would grant
    nothing new. A share also applies the role to every form in the project,
    so the forms are checked as well."""
    return holds_roles(
        team, [(obj, role) for obj in chain([project], project.xform_set.all())]
    )


def _stored_name(team, validated_data):
    """The name ``team`` is stored under once the update is applied. The model
    prefixes a name with its organisation's username, as ``Team.save`` does."""
    organization = validated_data.get("organization") or team.organization
    name = validated_data.get("team_name") or team.name
    if not name.startswith(organization.username):
        name = f"{organization.username}#{name}"
    return name


def _takes_the_owners_name(team, validated_data):
    """Whether the update gives ``team``, which has members, the name of the
    Owners team of the organisation it ends up in."""
    organization = validated_data.get("organization") or team.organization
    owners_name = f"{organization.username}#{Team.OWNER_TEAM_NAME}"
    return (
        _stored_name(team, validated_data) == owners_name
        and team.name != owners_name
        and team.user_set.exists()
    )


def _share_owners(team, project, role_name, grants_new_admin):
    """The accounts owning the team, the project, and each form of the project
    that the share makes someone an owner or manager of, as
    :func:`form_owners` counts them.

    A form on which the team holds the role already counts only when the
    form's meta permissions, applied again, promote one of its users. Reads
    the forms from the primary, as the requirement lookup does."""
    yield team.organization_id
    yield project.organization_id
    for xform in team_share_admin_forms(
        team,
        project.xform_set.using(DEFAULT_DB_ALIAS),
        role_name,
        grants_new_admin,
        using=DEFAULT_DB_ALIAS,
    ):
        yield from form_owners(xform)


def _share_appoints_admins(team, project, role_name):
    """``(appoints, grants_new_admin)`` for sharing ``project`` with ``team``
    as ``role_name``. ``appoints`` is whether the share makes someone an owner
    or manager. ``grants_new_admin`` is whether it gives the team an admin
    role that it does not hold yet."""
    xforms = project.xform_set.all()
    grants_new_admin = grants_admin_role(
        xforms, role_name
    ) and not _team_holds_role(team, project, ROLES[role_name])
    # A share re-applies each form's meta permissions to all its users,
    # whatever role it names.
    return grants_new_admin or reapplying_appoints_admins(xforms), grants_new_admin


def _demoted_organizations(team, project, role_name):
    """The organisations whose owners lose the owner or manager role on
    ``project`` when it is shared with ``team`` as ``role_name``. A share
    replaces the roles that the team holds, so a lesser role takes the admin
    role of an Owners team away."""
    if role_name in ADMIN_ROLE_NAMES:
        return []
    owned = _owned_organizations(team)
    if owned and holds_roles(team, [(project, ManagerRole)]):
        return owned
    return []


def _owned_organizations(team):
    """The organisations whose owners the members of ``team`` are.

    Ownership follows the group name alone. ``Team.save`` keeps the name of a
    team moved to an organisation whose username starts that name. So a moved
    Owners team can make its members owners of the organisation it left."""
    username, _sep, name = team.name.rpartition("#")
    if name != Team.OWNER_TEAM_NAME:
        return []
    return list(
        OrganizationProfile.objects.filter(user__username=username).values_list(
            "user_id", flat=True
        )
    )


def _renames_or_moves(team, validated_data) -> bool:
    """Whether the update changes the stored name of ``team``."""
    return _stored_name(team, validated_data) != team.name


# pylint: disable=too-many-ancestors
class TeamViewSet(
    AuthenticateHeaderMixin,
    CacheControlMixin,
    ETagsMixin,
    RequiresStepUp,
    BaseViewset,
    ModelViewSet,
):
    """
    This endpoint allows you to create, update and view team information.
    """

    queryset = Team.objects.all()
    serializer_class = TeamSerializer
    lookup_field = "pk"
    extra_lookup_fields = None
    permission_classes = [DjangoObjectPermissions]
    filter_backends = (ObjectPermissionsFilter, TeamOrgFilter)

    def _check_organization_admin(self, request, team):
        """Rejects requesters who do not administer the team's organization."""
        organization = OrganizationProfile.objects.get(user=team.organization)

        if not is_organization_admin(request.user, organization):
            raise PermissionDenied(
                _("You must be an owner or manager of the organization.")
            )

    def _join_refusal(self, request, team, user):
        """Joining a team hands the new member every role the team holds.
        Joining the Owners team makes someone an organisation owner. Joining
        any team that owns or manages a project or form makes them an admin
        of it.

        The Owners team is both, and one grant covers it, under the first
        audience the deployment gates.

        Call it in a gated section, after the team row is locked."""
        join_audiences = (GATE_GRANT_ORG_ADMIN, GATE_SHARE_TEAM_ADMIN)
        if request.method != "POST" or not any(map(is_gated, join_audiences)):
            return None
        if team.user_set.filter(pk=user.pk).exists():
            return None
        owned = _owned_organizations(team) if is_gated(GATE_GRANT_ORG_ADMIN) else []
        gated = changed_gated_actions(
            (
                (GATE_GRANT_ORG_ADMIN, bool(owned)),
                (GATE_SHARE_TEAM_ADMIN, lambda: team_reaches_admin_role(team)),
            )
        )
        if not gated:
            return None
        return self.check_step_up(
            request,
            gated[0],
            owners={
                GATE_GRANT_ORG_ADMIN: owned,
                GATE_SHARE_TEAM_ADMIN: team_owners(team),
            },
            covers=((action, True) for action in gated[1:]),
        )

    def _owner_removal_refusal(self, request, team, user=None):
        """Leaving or deleting the Owners team, or removing it from a
        project, removes organisation owners. ``user`` is the member who
        leaves, or None when the whole team goes.

        Call it in a gated section, with ``team`` from ``locked_for_gates``."""
        if not is_gated(GATE_REMOVE_ORG_ADMIN):
            return None
        leaves = user is None or team.user_set.filter(pk=user.pk).exists()
        owned = _owned_organizations(team) if leaves else []
        if not owned:
            return None
        return self.check_step_up(request, GATE_REMOVE_ORG_ADMIN, owners=owned)

    def _share_refusal(self, request, validated_data):
        """Refuse a share that gives a team an owner or manager role, or that
        takes it away from the Owners team, without a grant.

        The role may be named outright or reached on a form through its meta
        permissions. One grant covers both changes, under the first audience
        the deployment gates. Call it in a gated section."""
        share_audiences = (GATE_REMOVE_ORG_ADMIN, GATE_SHARE_TEAM_ADMIN)
        if not any(map(is_gated, share_audiences)):
            return None
        role_name = validated_data["role"]
        team, project = validated_data["team"], validated_data["project"]
        # A transfer can have changed the owner just now. Each form read
        # through the project takes this instance as its project.
        project.refresh_from_db()
        demoted = (
            _demoted_organizations(team, project, role_name)
            if is_gated(GATE_REMOVE_ORG_ADMIN)
            else []
        )
        appoints, grants_new_admin = (
            _share_appoints_admins(team, project, role_name)
            if is_gated(GATE_SHARE_TEAM_ADMIN)
            else (False, False)
        )
        gated = changed_gated_actions(
            ((GATE_REMOVE_ORG_ADMIN, bool(demoted)), (GATE_SHARE_TEAM_ADMIN, appoints))
        )
        if not gated:
            return None
        return self.check_step_up(
            request,
            gated[0],
            owners={
                GATE_REMOVE_ORG_ADMIN: demoted,
                GATE_SHARE_TEAM_ADMIN: _share_owners(
                    team, project, role_name, grants_new_admin
                ),
            },
            covers=((action, True) for action in gated[1:]),
        )

    def _update_refusal(self, request, team, validated_data):
        """The members of a team with the Owners name are organisation owners,
        so a team that takes that name makes them owners, and a renamed or
        moved Owners team no longer does. A moved team keeps its roles on the
        old organisation's projects and forms, so moving it hands them to the
        new organisation's admins.

        One grant covers every change the update makes, under the first
        audience the deployment gates."""
        organization = validated_data.get("organization")
        gated = changed_gated_actions(
            (
                (
                    GATE_GRANT_ORG_ADMIN,
                    lambda: _takes_the_owners_name(team, validated_data),
                ),
                (
                    GATE_REMOVE_ORG_ADMIN,
                    lambda: is_organization_owners_team(team)
                    and _renames_or_moves(team, validated_data),
                ),
                (
                    GATE_SHARE_TEAM_ADMIN,
                    organization not in (None, team.organization),
                ),
            )
        )
        if not gated:
            return None
        return self.check_step_up(
            request,
            gated[0],
            owners={
                GATE_GRANT_ORG_ADMIN: (organization or team.organization,),
                GATE_REMOVE_ORG_ADMIN: (team.organization_id,),
                GATE_SHARE_TEAM_ADMIN: chain((organization,), team_owners(team)),
            },
            covers=((action, True) for action in gated[1:]),
        )

    def update(self, request, *args, **kwargs):
        return self.gated_update(
            request,
            lambda team, data: self._update_refusal(request, team, data),
            partial=kwargs.pop("partial", False),
        )

    def destroy(self, request, *args, **kwargs):
        """Deletes a team."""
        team = self.get_object()
        self._check_organization_admin(request, team)
        with gated_section():
            refusal = self._owner_removal_refusal(request, locked_for_gates(team))
            if refusal is not None:
                return refusal
            return super().destroy(request, *args, **kwargs)

    def _change_membership(self, request, team, user):
        """Add ``user`` to ``team`` or remove them, or return a refusal.

        Where an action is gated, a rename locks the team row before it checks
        the members. A join holds the same lock, so it sees the stored name."""
        with gated_section():
            team = locked_for_gates(team)
            if request.method == "DELETE":
                refusal = self._owner_removal_refusal(request, team, user)
            else:
                refusal = self._join_refusal(request, team, user)
            if refusal is not None:
                return refusal
            if request.method == "POST":
                add_user_to_team(team, user)
            elif request.method == "DELETE":
                remove_user_from_team(team, user)
        return None

    @action(methods=["DELETE", "GET", "POST"], detail=True)
    def members(self, request, *args, **kwargs):
        """
        Returns members of an organization.
        """
        team = self.get_object()
        data = {}
        status_code = status.HTTP_200_OK

        if request.method in ["DELETE", "POST"]:
            self._check_organization_admin(request, team)

            username = request.data.get("username") or request.query_params.get(
                "username"
            )

            if request.method == "POST" and is_anonymous_username(username):
                status_code = status.HTTP_400_BAD_REQUEST
                data["username"] = [_("Cannot add the anonymous user to a team.")]
            elif username:
                try:
                    user = User.objects.get(username__iexact=username)
                except User.DoesNotExist:
                    status_code = status.HTTP_400_BAD_REQUEST
                    data["username"] = [_(f"User `{username}` does not exist.")]
                else:
                    refusal = self._change_membership(request, team, user)
                    if refusal is not None:
                        return refusal
                    status_code = status.HTTP_201_CREATED
            else:
                status_code = status.HTTP_400_BAD_REQUEST
                data["username"] = [_("This field is required.")]

        if status_code in [status.HTTP_200_OK, status.HTTP_201_CREATED]:
            data = [u.username for u in team.user_set.all()]

        return Response(data, status=status_code)

    @action(methods=["POST"], detail=True)
    def share(self, request, *args, **kwargs):
        """
        Performs sharing a team project operations.
        """
        # pylint: disable=attribute-defined-outside-init
        self.object = self.get_object()
        data = merge_dicts(request.data.items(), {"team": self.object.pk})

        remove = data.get("remove")
        if remove and remove is not isinstance(remove, bool):
            remove = strtobool(remove)

        context = {"request": request}
        if remove:
            serializer = RemoveTeamFromProjectSerializer(data=data, context=context)
        else:
            serializer = ShareTeamProjectSerializer(data=data, context=context)

        if not serializer.is_valid():
            return Response(data=serializer.errors, status=status.HTTP_400_BAD_REQUEST)

        with gated_section():
            self.object = locked_for_gates(self.object)
            lock_project_shares_for_gates(serializer.validated_data["project"].pk)
            refusal = (
                self._owner_removal_refusal(request, self.object)
                if remove
                else self._share_refusal(
                    request, {**serializer.validated_data, "team": self.object}
                )
            )
            if refusal is not None:
                return refusal
            serializer.save()

        return Response(status=status.HTTP_204_NO_CONTENT)

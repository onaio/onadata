# -*- coding: utf-8 -*-
"""
UserProfileViewSet module.
"""

import datetime
import json
from copy import deepcopy

from django.conf import settings
from django.contrib.auth.password_validation import validate_password
from django.core.validators import ValidationError
from django.db import DEFAULT_DB_ALIAS, transaction
from django.db.models import Count
from django.http import HttpResponseBadRequest, HttpResponseRedirect
from django.utils import timezone
from django.utils.module_loading import import_string
from django.utils.translation import gettext as _

from multidb.pinning import use_master
from registration.models import RegistrationProfile
from rest_framework import serializers, status
from rest_framework.decorators import action
from rest_framework.exceptions import ParseError, PermissionDenied
from rest_framework.filters import OrderingFilter
from rest_framework.generics import get_object_or_404
from rest_framework.response import Response
from rest_framework.viewsets import ModelViewSet
from reversion.views import RevisionMixin
from six.moves.urllib.parse import urlencode

from onadata.apps.api.constants import USERNAME_LOOKUP_REGEX
from onadata.apps.api.models.organization_profile import OrganizationProfile
from onadata.apps.api.permissions import UserProfilePermissions
from onadata.apps.api.tasks import send_verification_email
from onadata.apps.api.tools import get_baseviewset_class
from onadata.apps.logger.models.instance import Instance
from onadata.apps.main.models import UserProfile
from onadata.libs import filters
from onadata.libs.mixins.authenticate_header_mixin import AuthenticateHeaderMixin
from onadata.libs.mixins.cache_control_mixin import CacheControlMixin
from onadata.libs.mixins.etags_mixin import ETagsMixin
from onadata.libs.mixins.object_lookup_mixin import ObjectLookupMixin
from onadata.libs.serializers.monthly_submissions_serializer import (
    MonthlySubmissionsSerializer,
)
from onadata.libs.serializers.user_profile_serializer import UserProfileSerializer
from onadata.libs.stepup import RequiresStepUp
from onadata.libs.stepup.drf import locked
from onadata.libs.stepup.gate import changed_gated_actions
from onadata.libs.stepup.policy import (
    GATE_CHANGE_EMAIL,
    GATE_CHANGE_PASSWORD,
    GATE_CHANGE_USERNAME,
    GATE_PRIVACY_CONSENT,
    GATE_REMOVE_ORG_ADMIN,
    GATE_REQUIRE_AUTH,
    eu_consent_record,
)
from onadata.libs.utils.cache_tools import (
    CHANGE_PASSWORD_ATTEMPTS,
    LOCKOUT_CHANGE_PASSWORD_USER,
    USER_PROFILE_PREFIX,
    safe_cache_delete,
    safe_cache_get,
    safe_cache_incr,
    safe_cache_set,
)
from onadata.libs.utils.email import get_verification_email_data, get_verification_url
from onadata.libs.utils.user_auth import invalidate_and_regen_tokens

BaseViewset = get_baseviewset_class()  # pylint: disable=invalid-name
LOCKOUT_TIME = getattr(settings, "LOCKOUT_TIME", 1800)
MAX_CHANGE_PASSWORD_ATTEMPTS = getattr(settings, "MAX_CHANGE_PASSWORD_ATTEMPTS", 10)


def replace_key_value(lookup, new_value, expected_dict):
    """
    Replaces the value matching the key 'lookup' in the 'expected_dict' with
    the new value 'new_value'.
    """
    for key, value in expected_dict.items():
        if lookup == key:
            if isinstance(value, dict) and isinstance(new_value, dict):
                value.update(new_value)
            else:
                expected_dict[key] = new_value
        elif isinstance(value, dict):
            expected_dict[key] = replace_key_value(lookup, new_value, value)
    return expected_dict


def check_if_key_exists(a_key, expected_dict):
    """
    Return True or False if a_key exists in the expected_dict dictionary.
    """
    for key, value in expected_dict.items():
        if key == a_key:
            return True
        if isinstance(value, dict):
            return check_if_key_exists(a_key, value)
        if isinstance(value, list):
            for list_item in value:
                if isinstance(list_item, dict):
                    return check_if_key_exists(a_key, list_item)
    return False


def serializer_from_settings():
    """
    Return a serilizer class configured in settings.PROFILE_SERIALIZER or
    default to UserProfileSerializer.
    """
    if settings.PROFILE_SERIALIZER:
        return import_string(settings.PROFILE_SERIALIZER)

    return UserProfileSerializer


def set_is_email_verified(profile, is_email_verified):
    """Sets is_email_verified value in the profile's metadata object."""
    profile.metadata.update({"is_email_verified": is_email_verified})
    profile.save()


def check_user_lockout(request):
    """Returns the error object with lockout error message."""
    username = request.user.username
    lockout = safe_cache_get(f"{LOCKOUT_CHANGE_PASSWORD_USER}{username}")
    if lockout:
        time_locked_out = datetime.datetime.now() - datetime.datetime.strptime(
            lockout, "%Y-%m-%dT%H:%M:%S"
        )
        remaining_time = round((LOCKOUT_TIME - time_locked_out.seconds) / 60)
        response_obj = {
            "error": _(
                "Too many password reset attempts. "
                f"Try again in {remaining_time} minutes"
            )
        }
        return response_obj
    return None


def change_password_attempts(request):
    """Track number of login attempts made by user within a specified amount
    of time"""
    username = request.user.username
    password_attempts = f"{CHANGE_PASSWORD_ATTEMPTS}{username}"
    attempts = safe_cache_get(password_attempts)

    if attempts:
        safe_cache_incr(password_attempts)
        attempts = safe_cache_get(password_attempts)
        if attempts >= MAX_CHANGE_PASSWORD_ATTEMPTS:
            safe_cache_set(
                f"{LOCKOUT_CHANGE_PASSWORD_USER}{username}",
                datetime.datetime.now().strftime("%Y-%m-%dT%H:%M:%S"),
                LOCKOUT_TIME,
            )
            if check_user_lockout(request):
                return check_user_lockout(request)

        return attempts

    safe_cache_set(password_attempts, 1)

    return 1


def _parsed_metadata(data):
    """The request's metadata, which clients send as a dict or a JSON string.

    ``None`` when it is absent or not valid JSON.
    """
    raw = data.get("metadata")
    if isinstance(raw, str):
        try:
            return json.loads(raw)
        except ValueError:
            return None
    return raw


def _stored_eu_consent(profile):
    return eu_consent_record(profile.metadata or {})


def _changes_email(validated_data, profile) -> bool:
    new_email = (validated_data.get("email") or "").strip()
    return bool(new_email) and new_email.lower() != (profile.user.email or "").lower()


def _changes_require_auth(validated_data, profile) -> bool:
    return (
        validated_data.get("require_auth", profile.require_auth) != profile.require_auth
    )


def _changes_username(validated_data, profile) -> bool:
    current = profile.user.username
    return validated_data.get("username", current) != current


def _is_organization(profile) -> bool:
    """Whether ``profile`` is an organisation's. Reads the primary, as the
    requirement lookup does."""
    return (
        OrganizationProfile.objects.using(DEFAULT_DB_ALIAS)
        .filter(pk=profile.pk)
        .exists()
    )


def _rename_audiences(validated_data, profile) -> list:
    """The gated audiences renaming ``profile``'s account needs, the one its
    grant is for first. Empty when the username stays.

    An organisation's Owners team keeps the old name, so it no longer makes
    its members owners. Renaming an organisation removes them."""
    renames = _changes_username(validated_data, profile)
    return changed_gated_actions(
        (
            (GATE_CHANGE_USERNAME, renames),
            (GATE_REMOVE_ORG_ADMIN, lambda: renames and _is_organization(profile)),
        )
    )


def _changes_consent(validated_data, profile) -> bool:
    """Whether a wholesale metadata write changes the consent record.

    Compared on the effective value, so a payload that omits the record drops
    it and counts as a change. The merge path is checked after merging
    instead, since it preserves absent keys.
    """
    if "metadata" not in validated_data:
        return False
    return eu_consent_record(validated_data["metadata"]) != _stored_eu_consent(profile)


def _merged_metadata(stored, incoming):
    merged = deepcopy(stored or {})
    for key, value in incoming.items():
        if check_if_key_exists(key, merged):
            merged = replace_key_value(key, value, merged)
        else:
            merged[key] = value
    return merged


@transaction.atomic
def _save_new_password(user_profile, new_password):
    """Save ``new_password`` and when it was set, and nothing else.

    A request that carries only a password grant must not write back a stale
    email, require_auth or consent record. The profile row is locked and read
    again before the edit time is merged into its metadata. It is locked
    before the user row, in the order a profile update takes them."""
    profile = UserProfile.objects.select_for_update().get(pk=user_profile.pk)
    user = user_profile.user
    user.set_password(new_password)
    user.save(update_fields=["password"])
    profile.metadata = {
        **(profile.metadata or {}),
        "last_password_edit": timezone.now().isoformat(),
    }
    profile.save(update_fields=["metadata", "date_modified"])


# pylint: disable=too-many-ancestors
class UserProfileViewSet(
    RequiresStepUp,
    AuthenticateHeaderMixin,
    CacheControlMixin,
    ETagsMixin,
    ObjectLookupMixin,
    RevisionMixin,
    BaseViewset,
    ModelViewSet,
):
    """
    List, Retrieve, Update, Create/Register users.
    """

    queryset = (
        UserProfile.objects.select_related()
        .filter(user__is_active=True)
        .exclude(user__username__iexact=settings.ANONYMOUS_DEFAULT_USERNAME)
    )
    serializer_class = serializer_from_settings()
    lookup_field = "user"
    permission_classes = [UserProfilePermissions]
    filter_backends = (filters.UserProfileFilter, OrderingFilter)
    lookup_value_regex = USERNAME_LOOKUP_REGEX
    ordering = ("user__username",)

    def get_object(self, queryset=None):
        """Lookup user profile by pk or username"""
        if self.kwargs.get(self.lookup_field, None) is None:
            raise ParseError(_(f"Expected URL keyword argument `{self.lookup_field}`."))

        if queryset is None:
            queryset = self.filter_queryset(self.get_queryset())

        serializer = self.get_serializer()
        lookup_field = self.lookup_field

        if self.lookup_field in serializer.get_fields():
            k = serializer.get_fields()[self.lookup_field]
            if isinstance(k, serializers.HyperlinkedRelatedField):
                lookup_field = f"{self.lookup_field}__{k.lookup_field}"

        lookup = self.kwargs[self.lookup_field]
        filter_kwargs = {lookup_field: lookup}

        try:
            user_pk = int(lookup)
        except (TypeError, ValueError):
            filter_kwargs = {f"{lookup_field}__iexact": lookup}
        else:
            filter_kwargs = {"user__pk": user_pk}

        obj = get_object_or_404(queryset, **filter_kwargs)

        # May raise a permission denied
        self.check_object_permissions(self.request, obj)

        return obj

    def update(self, request, *args, **kwargs):  # pylint: disable=unused-argument
        """Update user in cache and db"""
        username = kwargs.get("user")
        request_username = request.user.username if request.user else ""
        safe_cache_delete(f"{USER_PROFILE_PREFIX}{username}{request_username}")
        with transaction.atomic():
            return self.gated_update(
                request,
                lambda profile, data: self._step_up_refusal(request, profile, data),
                partial=kwargs.get("partial", False),
            )

    def _locked_for_update(self, request, instance):
        # An organisation update locks an organisation's row before it saves
        # the user row. Lock it first here too, gated or not, so the two
        # cannot deadlock. A person's settings page and digest login save the
        # user row first, so a person's row keeps the gated-only lock.
        if _is_organization(instance):
            return locked(instance)
        return super()._locked_for_update(request, instance)

    def destroy(self, request, *args, **kwargs):
        """Deleting an organisation's profile deletes the organisation."""
        profile = self.get_object()
        if _is_organization(profile):
            refusal = self.check_step_up(
                request, GATE_REMOVE_ORG_ADMIN, owners=(profile.user_id,)
            )
            if refusal is not None:
                return refusal
        return super().destroy(request, *args, **kwargs)

    def retrieve(self, request, *args, **kwargs):
        """Get user profile from cache or db"""
        username = kwargs.get("user")
        request_username = request.user.username
        cached_user = safe_cache_get(
            f"{USER_PROFILE_PREFIX}{username}{request_username}"
        )
        if cached_user:
            return Response(cached_user)
        response = super().retrieve(request, *args, **kwargs)
        safe_cache_set(
            f"{USER_PROFILE_PREFIX}{username}{request_username}", response.data
        )
        return response

    def create(self, request, *args, **kwargs):
        """Create and cache user profile"""
        disable_user_creation = getattr(settings, "DISABLE_CREATING_USERS", False)
        if disable_user_creation:
            raise PermissionDenied(_("You do not have permission to create user."))

        return super().create(request, *args, **kwargs)

    @action(methods=["POST"], detail=True)
    def change_password(self, request, *args, **kwargs):  # noqa
        """
        Change user's password.
        """
        # clear cache
        safe_cache_delete(f"{USER_PROFILE_PREFIX}{request.user.username}")
        user_profile = self.get_object()
        current_password = request.data.get("current_password", None)
        new_password = request.data.get("new_password", None)
        lock_out = check_user_lockout(request)

        if not current_password or not new_password:
            return Response(
                data={
                    "error": _(
                        "current_password and new_password fields cannot be blank"
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        if lock_out:
            return Response(data=lock_out, status=status.HTTP_400_BAD_REQUEST)

        if not user_profile.user.check_password(current_password):
            response = change_password_attempts(request)
            if isinstance(response, int):
                limits_remaining = MAX_CHANGE_PASSWORD_ATTEMPTS - response
                response = {
                    "error": _(
                        f"Invalid password. You have {limits_remaining} attempts left."
                    )
                }
            return Response(data=response, status=status.HTTP_400_BAD_REQUEST)

        try:
            validate_password(new_password, user=user_profile.user)
        except ValidationError as error:
            return Response(
                data={"errors": error.messages}, status=status.HTTP_400_BAD_REQUEST
            )

        # Spend the grant last, so a mistyped or refused password keeps it.
        refusal = self.check_step_up(request, GATE_CHANGE_PASSWORD)
        if refusal is not None:
            return refusal

        data = {"username": user_profile.user.username}
        _save_new_password(user_profile, new_password)
        data.update(invalidate_and_regen_tokens(user=user_profile.user))

        return Response(status=status.HTTP_200_OK, data=data)

    def _step_up_refusal(self, request, profile, validated_data):
        """Refuse whichever gated change this update would make, or None.

        Reads the validated data, which is what the serializer writes. A
        form-encoded PUT that leaves out the require_auth checkbox validates to
        False, so turning it off that way is gated too. Each value is gated
        only on an actual change, because a full-profile write echoes
        unchanged values back.
        """
        renames = _rename_audiences(validated_data, profile)
        return self.gated_change_refusal(
            request,
            (
                (GATE_REQUIRE_AUTH, _changes_require_auth(validated_data, profile)),
                (GATE_CHANGE_EMAIL, _changes_email(validated_data, profile)),
                (GATE_PRIVACY_CONSENT, _changes_consent(validated_data, profile)),
                *((action, True) for action in renames[:1]),
            ),
            owners=(profile.user_id,),
            covers=((action, True) for action in renames[1:]),
        )

    def _merge_metadata(self, request, username):
        """Merge the request's metadata into the stored metadata.

        Writes nothing else, so the consent record is the only gated value it
        can change. The profile row stays locked from the read to the save,
        so the merge cannot write back stale metadata over a concurrent
        change.
        """
        with transaction.atomic():
            profile = locked(self.get_object())
            incoming = _parsed_metadata(request.data)
            if not isinstance(incoming, dict):
                raise ParseError(_("metadata must be a JSON object."))
            # The merge matches keys by name anywhere in the tree, so it can
            # change a nested consent leaf the payload never named. Compare
            # the merged result for that reason.
            metadata = _merged_metadata(profile.metadata, incoming)
            if eu_consent_record(metadata) != _stored_eu_consent(profile):
                refusal = self.check_step_up(request, GATE_PRIVACY_CONSENT)
                if refusal is not None:
                    return refusal

            profile.metadata = metadata
            profile.save(update_fields=["metadata", "date_modified"])
        request_username = request.user.username if request.user else ""
        safe_cache_delete(f"{USER_PROFILE_PREFIX}{username}{request_username}")
        return Response(data=profile.metadata, status=status.HTTP_200_OK)

    def partial_update(self, request, *args, **kwargs):
        """Allows for partial update of the user profile data."""
        if request.data.get("overwrite") == "false":
            return self._merge_metadata(request, kwargs.get("user"))
        return super().partial_update(request, *args, **kwargs)

    @action(methods=["GET"], detail=True)
    def monthly_submissions(self, request, *args, **kwargs):
        """Get the total number of submissions for a user"""
        # clear cache
        safe_cache_delete(f"{USER_PROFILE_PREFIX}{request.user.username}")
        profile = self.get_object()
        month_param = self.request.query_params.get("month", None)
        year_param = self.request.query_params.get("year", None)

        # check if parameters are valid
        if month_param:
            if not month_param.isdigit() or int(month_param) not in range(1, 13):
                raise ValidationError("Invalid month provided as parameter")
        if year_param:
            if not year_param.isdigit() or len(year_param) != 4:
                raise ValidationError("Invalid year provided as parameter")

        # Use query parameter values for month and year
        # if none, use the current month and year
        now = datetime.datetime.now()
        month = month_param if month_param else now.month
        year = year_param if year_param else now.year

        instance_count = (
            Instance.objects.filter(
                xform__user=profile.user,
                xform__deleted_at__isnull=True,
                date_created__year=year,
                date_created__month=month,
            )
            .values("xform__shared")
            .annotate(num_instances=Count("id"))
        )

        serializer = MonthlySubmissionsSerializer(instance_count, many=True)
        return Response(serializer.data[0])

    @action(detail=False)
    def verify_email(self, request, *args, **kwargs):
        """Accepts email verification token and marks the profile as verified."""
        verified_key_text = getattr(settings, "VERIFIED_KEY_TEXT", None)

        if not verified_key_text:
            return Response(status=status.HTTP_204_NO_CONTENT)

        redirect_url = request.query_params.get("redirect_url")
        verification_key = request.query_params.get("verification_key")
        response_message = _("Missing or invalid verification key")
        if verification_key:
            registration_profile = None
            try:
                registration_profile = RegistrationProfile.objects.select_related(
                    "user", "user__profile"
                ).get(activation_key=verification_key)
            except RegistrationProfile.DoesNotExist:
                with use_master:
                    try:
                        registration_profile = (
                            RegistrationProfile.objects.select_related(
                                "user", "user__profile"
                            ).get(activation_key=verification_key)
                        )
                    except RegistrationProfile.DoesNotExist:
                        pass

            if registration_profile:
                registration_profile.activation_key = verified_key_text
                registration_profile.save()

                username = registration_profile.user.username
                set_is_email_verified(registration_profile.user.profile, True)
                # Clear profiles cache
                safe_cache_delete(f"{USER_PROFILE_PREFIX}{username}")

                response_data = {"username": username, "is_email_verified": True}

                if redirect_url:
                    query_params_string = urlencode(response_data)
                    redirect_url = f"{redirect_url}?{query_params_string}"

                    return HttpResponseRedirect(redirect_url)

                return Response(response_data)

        return HttpResponseBadRequest(response_message)

    @action(methods=["POST"], detail=False)
    def send_verification_email(self, request, *args, **kwargs):
        """Sends verification email on user profile registration."""
        verified_key_text = getattr(settings, "VERIFIED_KEY_TEXT", None)
        if not verified_key_text:
            return Response(status=status.HTTP_204_NO_CONTENT)

        username = request.data.get("username")
        redirect_url = request.data.get("redirect_url")
        response_message = _("Verification email has NOT been sent")

        if username:
            try:
                registration_profile = RegistrationProfile.objects.get(
                    user__username=username
                )
            except RegistrationProfile.DoesNotExist:
                pass
            else:
                user = registration_profile.user
                set_is_email_verified(user.profile, False)

                verification_key = registration_profile.activation_key
                if verification_key == verified_key_text:
                    verification_key = (
                        user.registrationprofile.create_new_activation_key()
                    )

                verification_url = get_verification_url(
                    redirect_url, request, verification_key
                )

                email_data = get_verification_email_data(
                    user.email,
                    user.username,
                    verification_url,
                    request,
                )

                send_verification_email.delay(**email_data)
                response_message = _("Verification email has been sent")

                return Response(response_message)

        return HttpResponseBadRequest(response_message)

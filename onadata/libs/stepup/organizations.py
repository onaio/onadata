# -*- coding: utf-8 -*-
"""Whether an organisation owning what a gated action touches requires
two-factor for it."""

from collections.abc import Mapping

from django.contrib.auth import get_user_model
from django.db import DEFAULT_DB_ALIAS

from onadata.libs.stepup.capabilities import onadata_manages_second_factor
from onadata.libs.stepup.policy import ORG_SCOPED_ACTIONS, requires_two_factor


def _owner_id(owner):
    """The primary key of ``owner``, a User or its primary key, or None.

    Anything else raises ``TypeError``. Read as a user id, the id of another
    model, such as an ``OrganizationProfile``, would match no organisation and
    let the request through."""
    if owner is None or isinstance(owner, get_user_model()):
        return getattr(owner, "pk", None)
    if isinstance(owner, int) and not isinstance(owner, bool):
        return owner
    raise TypeError(f"An owner is a User or its primary key, not {type(owner)!r}.")


def _owner_ids(owners) -> frozenset:
    """The primary keys of ``owners``, User accounts or their primary keys."""
    ids = (_owner_id(owner) for owner in owners)
    return frozenset(owner_id for owner_id in ids if owner_id is not None)


def _owner_ids_by_action(owners, scoped) -> dict:
    """The owner primary keys for each action in ``scoped``.

    ``owners`` is one set of owners for every action, or a mapping from an
    action to the owners of what that action touches. A mapping is read only
    for the actions in ``scoped``."""
    if isinstance(owners, Mapping):
        return {action: _owner_ids(owners.get(action, ())) for action in scoped}
    return dict.fromkeys(scoped, _owner_ids(owners))


def organization_requirement(owners, actions):
    """``(username, action)`` for an organisation among ``owners`` whose
    ``two_factor_required_actions`` covers ``action``, one of ``actions``, an
    action name or several, or None. ``action`` is the first of ``actions``
    that the organisation requires.

    ``owners`` is one set of owners for every action, or a mapping from an
    action to the owners of what that action touches. An organisation counts
    only for the actions whose owners include it. ``owners`` is read only for
    an organisation-scoped action, so a lazy iterable costs nothing elsewhere.
    Owners that are not organisations are skipped. One query covers every
    owner.

    Where OnaData does not manage the second factor, nobody can enrol one, so
    a stored requirement has no effect and nothing is read.

    The query reads the primary database. A lagging replica can miss a
    requirement that the organisation has set.
    """
    scoped = [
        action
        for action in dict.fromkeys((actions,) if isinstance(actions, str) else actions)
        if action in ORG_SCOPED_ACTIONS
    ]
    if not scoped or not onadata_manages_second_factor():
        return None
    ids_by_action = _owner_ids_by_action(owners, scoped)
    owner_ids = frozenset().union(*ids_by_action.values())
    if not owner_ids:
        return None
    # pylint: disable=import-outside-toplevel
    from onadata.apps.api.models.organization_profile import OrganizationProfile

    requirements = (
        OrganizationProfile.objects.using(DEFAULT_DB_ALIAS)
        .filter(user_id__in=owner_ids)
        .values_list("user_id", "user__username", "two_factor_required_actions")
    )
    return next(
        (
            (username, action)
            for user_id, username, required in requirements
            for action in scoped
            if user_id in ids_by_action[action]
            and requires_two_factor(required, action)
        ),
        None,
    )

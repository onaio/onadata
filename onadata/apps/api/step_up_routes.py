"""The routes that demand a step-up grant, and the audience each one spends.

A row names its viewset by dotted path, so this module imports no viewset and
the viewsets can import the mixin that reads it. A row matches the named class
and every subclass, so a v2 viewset that extends a v1 one is gated too.
"""

from dataclasses import dataclass
from functools import cache

from django.utils.module_loading import import_string

from rest_framework.permissions import SAFE_METHODS

#: Every method that reaches the action. DRF sends HEAD to the GET action;
#: OPTIONS goes to DRF's metadata action.
ALL = "ALL"
#: Every method that is not a safe one, so a PATCH added later is covered.
WRITES = "WRITES"


@cache
def _viewset_class(path: str) -> type:
    return import_string(path)


@dataclass(frozen=True)
class StepUpRoute:
    """One gated action. A gate never depends on the request's values."""

    viewset: str
    action: str
    audience: str
    methods: str = ALL

    def __post_init__(self):
        if self.methods not in (ALL, WRITES):
            raise ValueError(f"methods must be ALL or WRITES, not {self.methods!r}")

    def matches(self, viewset_class: type, action: str | None, method: str) -> bool:
        """Whether a request to ``action`` on ``viewset_class`` is this row's."""
        return (
            action == self.action
            and (self.methods == ALL or method not in SAFE_METHODS)
            and issubclass(viewset_class, _viewset_class(self.viewset))
        )


STEP_UP_ROUTES = (
    StepUpRoute(
        viewset="onadata.apps.api.viewsets.connect_viewset.ConnectViewSet",
        action="regenerate_auth_token",
        audience="regenerate-api-key",
    ),
)

ROUTE_AUDIENCES = frozenset(route.audience for route in STEP_UP_ROUTES)


def route_for(viewset_class: type, action: str | None, method: str):
    """The row a request matches, or None."""
    return next(
        (row for row in STEP_UP_ROUTES if row.matches(viewset_class, action, method)),
        None,
    )

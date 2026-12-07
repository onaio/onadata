# -*- coding: utf-8 -*-
"""
Helpers for tests of the step-up gates.
"""

import re
from contextlib import contextmanager
from importlib import import_module
from unittest.mock import patch

from django.db import connection
from django.test.utils import CaptureQueriesContext, override_settings

from django_otp.plugins.otp_totp.models import TOTPDevice
from oidc.stepup_grants import issue_grant, spend_grant

from onadata.apps.api.tests.viewsets.test_abstract_viewset import TestAbstractViewSet
from onadata.apps.main.models import MetaData
from onadata.libs.models.share_project import PROJECT_SHARES_LOCK_SPACE

#: ``xform_meta_perms`` values. The first slot replaces an editor's role.
EDITOR_BECOMES_OWNER = "owner|dataentry-only|readonly"
EDITOR_BECOMES_MANAGER = "manager|dataentry-only|readonly"
EDITOR_STAYS_BELOW_ADMIN = "editor-minor|dataentry-only|readonly"

_PROJECT_OR_FORM_LOCK = re.compile(
    r'FROM "(logger_project|logger_xform)" WHERE "\1"\."id" '
    r'(?:= (\d+) |IN \(([\d, ]+)\) ORDER BY (?:1|"\1"\."id") ASC ).*FOR UPDATE',
    re.S,
)


def _locked_pks(match):
    if match[2]:
        return [int(match[2])]
    return sorted(int(pk) for pk in match[3].split(", "))


def project_and_form_locks(queries):
    """``(table, pk)`` for each project or form row that ``queries``, a
    ``CaptureQueriesContext``, locked ``FOR UPDATE``, in order.

    A lock of several rows counts only if it orders them by primary key."""
    return [
        (match[1], pk)
        for match in (
            _PROJECT_OR_FORM_LOCK.search(query["sql"])
            for query in queries.captured_queries
        )
        if match
        for pk in _locked_pks(match)
    ]


def project_shares_lock(queries, project_pk):
    """The index in ``queries``, a ``CaptureQueriesContext``, of the first
    query that takes the share lock of project ``project_pk``, or None."""
    lock = f"pg_advisory_xact_lock({PROJECT_SHARES_LOCK_SPACE}, {project_pk})"
    return next(
        (
            index
            for index, query in enumerate(queries.captured_queries)
            if lock in query["sql"]
        ),
        None,
    )


@contextmanager
def queries_and_calls(target):
    """Capture the queries of the block, and patch ``target``, a dotted path,
    to record how many had run at each of its calls. Yield
    ``(queries, calls)``."""
    module_name, name = target.rsplit(".", 1)
    original = getattr(import_module(module_name), name)
    calls = []
    with CaptureQueriesContext(connection) as queries:

        def recording(*args, **kwargs):
            calls.append(len(queries.captured_queries))
            return original(*args, **kwargs)

        with patch(target, new=recording):
            yield queries, calls


def gating(*audiences, **settings):
    """Gate exactly ``audiences``, for a user with a confirmed factor."""
    return override_settings(
        STEP_UP={
            "MODE": "local",
            "ACTIONS": list(audiences),
            "NO_FACTOR_POLICY": "skip_gate",
        },
        **settings,
    )


class StepUpGateTestCase(TestAbstractViewSet):
    """Gives ``self.user`` a second factor. Without one, ``skip_gate`` lets
    every request through ungated."""

    audience = None

    def setUp(self):
        super().setUp()
        TOTPDevice.objects.create(user=self.user, name="default", confirmed=True)

    def _grant(self):
        return issue_grant(self.user.pk, self.audience)

    def _with_grant(self, grant):
        return {"HTTP_X_STEP_UP_GRANT": grant}

    def assert_challenged(self, response):
        """Refused with a challenge naming this test case's audience."""
        self.assertEqual(response.status_code, 401, response.data)
        self.assertEqual(response.data["audience"], self.audience)
        self.assertEqual(
            response["WWW-Authenticate"],
            f'StepUp error="step_up_required", audience="{self.audience}", '
            'dialect="local-totp"',
        )

    def assert_spent(self, grant):
        """The gate consumed ``grant``, so the request went through it."""
        self.assertFalse(spend_grant(self.user.pk, self.audience, grant))

    def _user(self, username):
        return self._create_user_profile(
            {"username": username, "email": f"{username}@localhost.com"}
        ).user

    def _set_meta_perms(self, value):
        MetaData.xform_meta_permission(self.xform, data_value=value)
        self.assertEqual(MetaData.xform_meta_permission(self.xform).data_value, value)

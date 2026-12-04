# -*- coding: utf-8 -*-
"""
Tests that a merge reads the project from its locked row.

Every refusal runs under ``skip_gate``, so the organisation's requirement is
the only reason for it.
"""

import re
from unittest.mock import patch

from django.db import connection
from django.test.utils import CaptureQueriesContext

from onadata.apps.api.tests.viewsets.test_merged_xform_viewset import MD
from onadata.apps.api.tests.viewsets.test_stepup_org_two_factor_wiring import (
    OrgWiringTestCase,
    _url,
)
from onadata.apps.api.viewsets.merged_xform_viewset import MergedXFormViewSet
from onadata.apps.logger.models import MergedXForm, Project
from onadata.libs.serializers.merged_xform_serializer import MergedXFormSerializer
from onadata.libs.stepup.policy import GATE_PUBLISH_DATA, gated_actions
from onadata.libs.test_utils.stepup import gating
from onadata.libs.utils.user_auth import get_user_default_project


@gating(GATE_PUBLISH_DATA)
class TestMergeLocksTheProject(OrgWiringTestCase):
    """Two private forms of ``self.user`` are merged into the private
    ``self.org_project``. A concurrent update can make that project public
    between the validation and the save. Its post-commit permissions task
    then makes the merged dataset public."""

    def setUp(self):
        super().setUp()
        project = get_user_default_project(self.user)
        self.forms = [
            self._publish_markdown(MD, self.user, project=project, id_string=name)
            for name in ("a", "b")
        ]
        for xform in self.forms:
            self.assertFalse(xform.shared_data)
        self.assertFalse(self.org_project.shared)
        self.assertTrue(gated_actions())

    def _merge(self):
        view = MergedXFormViewSet.as_view({"post": "create"})
        data = {
            "xforms": [_url("forms", xform.pk) for xform in self.forms],
            "name": "Merged Dataset",
            "project": _url("projects", self.org_project.pk),
        }
        return view(self.factory.post("/", data=data, **self.extra))

    def test_the_project_is_locked_and_read_before_the_insert(self):
        """``shared`` is read from the locked project row before the merged
        dataset is written."""
        self._require([])

        with CaptureQueriesContext(connection) as queries:
            response = self._merge()

        self.assertEqual(response.status_code, 201, response.data)
        statements = [query["sql"] for query in queries.captured_queries]
        locks = [
            index
            for index, sql in enumerate(statements)
            if sql.endswith("FOR UPDATE")
            and '"logger_project"."shared"' in sql
            and re.search(rf'"logger_project"\."id" = {self.org_project.pk}\b', sql)
        ]
        inserts = [
            index
            for index, sql in enumerate(statements)
            if sql.startswith('INSERT INTO "logger_mergedxform"')
        ]
        self.assertTrue(locks and inserts, statements)
        self.assertLess(locks[0], inserts[0])

    def test_a_project_made_public_after_validation_is_gated(self):
        """The project turns public after the serializer read it. The gate
        sees the new value, so the organisation's requirement refuses."""
        self._require([GATE_PUBLISH_DATA])
        validate_project = MergedXFormSerializer.validate_project

        def turn_public(serializer, value):
            value = validate_project(serializer, value)
            Project.objects.filter(pk=value.pk).update(shared=True)
            self.assertFalse(value.shared)
            return value

        with patch.object(
            MergedXFormSerializer,
            "validate_project",
            autospec=True,
            side_effect=turn_public,
        ) as validated:
            response = self._merge()

        validated.assert_called_once()
        self.assert_enrol_required(response)
        self.assertFalse(MergedXForm.objects.exists())

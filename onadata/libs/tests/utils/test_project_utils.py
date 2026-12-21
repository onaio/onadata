# -*- coding: utf-8 -*-
"""
Test onadata.libs.utils.project_utils
"""

from unittest.mock import MagicMock, call, patch

from django.test.utils import override_settings

from guardian.shortcuts import assign_perm, get_perms, get_user_perms, remove_perm
from kombu.exceptions import OperationalError
from requests import Response

from onadata.apps.api.models import Team
from onadata.apps.logger.models import Project, XForm
from onadata.apps.main.models import MetaData
from onadata.apps.main.tests.test_base import TestBase
from onadata.libs.models.share_project import ShareProject
from onadata.libs.permissions import (
    CAN_VIEW_PROJECT,
    CAN_VIEW_XFORM,
    DataEntryRole,
    ManagerRole,
    OwnerRole,
    ReadOnlyRole,
    get_object_users_with_permissions,
    get_role,
    set_project_perms_to_object,
)
from onadata.libs.utils.project_utils import (
    ExternalServiceRequestError,
    assign_change_asset_permission,
    get_kpi_asset_uid,
    propagate_project_permissions,
    propagate_project_permissions_async,
    retrieve_asset_permissions,
)
from onadata.libs.utils.xform_utils import (
    set_project_perms_to_xform,
    set_project_perms_to_xform_async,
)


class TestProjectUtils(TestBase):
    """
    Test project_utils module.
    """

    def setUp(self):
        super(TestProjectUtils, self).setUp()

        self._create_user("bob", "bob", create_profile=True)

    def test_set_project_perms_to_xform(self):
        """
        Test set_project_perms_to_xform(xform, project)
        """
        self._publish_transportation_form()
        # Alice has data entry role to default project
        alice = self._create_user("alice", "alice", create_profile=True)
        DataEntryRole.add(alice, self.project)
        set_project_perms_to_xform(self.xform, self.project)
        self.assertTrue(DataEntryRole.user_has_role(alice, self.xform))
        self.assertTrue(self.project.pk, self.xform.project_id)

        # Create other project and transfer xform to new project
        project_b = Project(
            name="Project B", created_by=self.user, organization=self.user
        )
        project_b.save()
        self.xform.project = project_b
        self.xform.save()
        self.xform.refresh_from_db()
        self.assertTrue(self.project.pk, self.xform.project_id)

        # set permissions for new project
        set_project_perms_to_xform(self.xform, project_b)

        # Alice should have no data entry role to transfered form
        self.assertFalse(DataEntryRole.user_has_role(alice, self.xform))

    def test_set_project_perms_to_xform_creator_keeps_access(self):
        """
        A form's creator who is a manager, not the project owner, keeps view
        access at every step while the project's permissions are applied.
        """
        self._publish_transportation_form()
        alice = self._create_user("alice", "alice", create_profile=True)
        ManagerRole.add(alice, self.project)
        self.xform.created_by = alice
        self.xform.save()
        ReadOnlyRole.add(alice, self.xform)
        self.assertNotEqual(alice, self.project.user)
        self.assertTrue(alice.has_perm(CAN_VIEW_XFORM, self.xform))

        trace = self._trace_view_access(alice)

        self.assertTrue(trace)
        self.assertNotIn(False, trace)
        self.assertTrue(OwnerRole.user_has_role(alice, self.xform))

    def _trace_view_access(self, user):
        """
        Run set_project_perms_to_xform and return whether the user can view
        the form after each permission write.
        """
        trace = []

        def assign_and_check(*args, **kwargs):
            result = assign_perm(*args, **kwargs)
            trace.append(user.has_perm(CAN_VIEW_XFORM, self.xform))
            return result

        def remove_and_check(*args, **kwargs):
            result = remove_perm(*args, **kwargs)
            trace.append(user.has_perm(CAN_VIEW_XFORM, self.xform))
            return result

        with (
            patch("onadata.libs.permissions.assign_perm", side_effect=assign_and_check),
            patch("onadata.libs.permissions.remove_perm", side_effect=remove_and_check),
        ):
            set_project_perms_to_xform(self.xform, self.project)

        return trace

    def test_set_project_perms_to_xform_member_keeps_access(self):
        """
        A project manager who did not create the form keeps view access at
        every step while the form takes the manager role.
        """
        self._publish_transportation_form()
        alice = self._create_user("alice", "alice", create_profile=True)
        ManagerRole.add(alice, self.project)
        ReadOnlyRole.add(alice, self.xform)
        self.assertNotEqual(alice, self.xform.created_by)
        self.assertNotIn(alice, (self.project.user, self.project.created_by))

        trace = self._trace_view_access(alice)

        self.assertTrue(trace)
        self.assertNotIn(False, trace)
        self.assertTrue(ManagerRole.user_has_role(alice, self.xform))

    def test_set_project_perms_to_xform_creator_without_role_keeps_access(self):
        """
        A form's creator whose project permissions match no role keeps view
        access at every step while the form takes the owner role.
        """
        self._publish_transportation_form()
        alice = self._create_user("alice", "alice", create_profile=True)
        assign_perm(CAN_VIEW_PROJECT, alice, self.project)
        self.assertIsNone(get_role(get_perms(alice, self.project), self.project))
        self.xform.created_by = alice
        self.xform.save()
        ReadOnlyRole.add(alice, self.xform)
        self.assertNotIn(alice, (self.project.user, self.project.created_by))

        trace = self._trace_view_access(alice)

        self.assertTrue(trace)
        self.assertNotIn(False, trace)
        self.assertTrue(OwnerRole.user_has_role(alice, self.xform))

    def test_set_project_perms_to_xform_downgrade_keeps_view(self):
        """
        A form manager who is read-only on the project ends with exactly the
        read-only role and keeps view access at every step.
        """
        self._publish_transportation_form()
        alice = self._create_user("alice", "alice", create_profile=True)
        ReadOnlyRole.add(alice, self.project)
        ManagerRole.add(alice, self.xform)
        self.assertNotEqual(alice, self.xform.created_by)

        trace = self._trace_view_access(alice)

        self.assertTrue(trace)
        self.assertNotIn(False, trace)
        self.assertEqual(
            set(get_user_perms(alice, self.xform)),
            set(ReadOnlyRole.class_to_permissions[type(self.xform)]),
        )

    def test_set_project_perms_to_xform_clears_users_without_a_project_role(self):
        """
        A user with a form role who gets no role from the project loses it,
        whether or not they created the form.
        """
        self._publish_transportation_form()
        alice = self._create_user("alice", "alice", create_profile=True)
        carol = self._create_user("carol", "carol", create_profile=True)
        self.xform.created_by = alice
        self.xform.save()
        ManagerRole.add(alice, self.xform)
        ReadOnlyRole.add(carol, self.xform)
        assign_perm(CAN_VIEW_PROJECT, carol, self.project)
        self.assertIsNone(get_role(get_perms(carol, self.project), self.project))
        self.assertEqual(get_perms(alice, self.project), [])
        self.assertNotIn(alice, (self.project.user, self.project.created_by))
        self.assertTrue(alice.has_perm(CAN_VIEW_XFORM, self.xform))
        self.assertTrue(carol.has_perm(CAN_VIEW_XFORM, self.xform))

        set_project_perms_to_xform(self.xform, self.project)

        self.assertEqual(list(get_user_perms(alice, self.xform)), [])
        self.assertEqual(list(get_user_perms(carol, self.xform)), [])

    def _change_project_after_its_read(self, change):
        """Run change once, right after set_project_perms_to_xform reads the
        project's users, and return whether it ran."""
        ran = []

        def read_then_change(obj, *args, **kwargs):
            users = get_object_users_with_permissions(obj, *args, **kwargs)
            if obj == self.project and not ran:
                ran.append(True)
                change()
            return users

        with patch(
            "onadata.libs.utils.xform_utils.get_object_users_with_permissions",
            side_effect=read_then_change,
        ):
            set_project_perms_to_xform(self.xform, self.project)
        return bool(ran)

    @patch(
        "onadata.libs.models.share_project.propagate_project_permissions_async"
        ".apply_async"
    )
    def test_set_project_perms_to_xform_keeps_share_made_during_task(self, _mock):
        """
        A project share that commits after the task reads the project's users
        still leaves the user with the role on the form.
        """
        self._publish_transportation_form()
        alice = self._create_user("alice", "alice", create_profile=True)
        ReadOnlyRole.add(alice, self.xform)
        self.assertEqual(get_perms(alice, self.project), [])

        def share():
            ShareProject(self.project, "alice", DataEntryRole.name).save()
            self.assertTrue(DataEntryRole.user_has_role(alice, self.xform))

        self.assertTrue(self._change_project_after_its_read(share))

        self.assertTrue(DataEntryRole.user_has_role(alice, self.project))
        self.assertEqual(
            set(get_user_perms(alice, self.xform)),
            set(DataEntryRole.class_to_permissions[XForm]),
        )

    @patch(
        "onadata.libs.models.share_project.propagate_project_permissions_async"
        ".apply_async"
    )
    def test_set_project_perms_to_xform_keeps_removal_made_during_task(self, _mock):
        """
        A removal from the project that commits after the task reads the
        project's users leaves the user with no role on the form.
        """
        self._publish_transportation_form()
        alice = self._create_user("alice", "alice", create_profile=True)
        DataEntryRole.add(alice, self.project)
        DataEntryRole.add(alice, self.xform)

        def remove():
            ShareProject(self.project, "alice", DataEntryRole.name, True).save()
            self.assertEqual(list(get_user_perms(alice, self.xform)), [])

        self.assertTrue(self._change_project_after_its_read(remove))

        self.assertEqual(list(get_user_perms(alice, self.project)), [])
        self.assertEqual(list(get_user_perms(alice, self.xform)), [])

    def test_set_project_perms_to_xform_reads_form_users_first(self):
        """
        set_project_perms_to_xform reads the form's users before the
        project's users.
        """
        self._publish_transportation_form()

        with patch(
            "onadata.libs.utils.xform_utils.get_object_users_with_permissions",
            wraps=get_object_users_with_permissions,
        ) as read:
            set_project_perms_to_xform(self.xform, self.project)

        read_objects = [read_call.args[0] for read_call in read.call_args_list]
        self.assertEqual(read_objects, [self.xform, self.project])

    # pylint: disable=invalid-name
    @override_settings(CELERY_TASK_ALWAYS_EAGER=True)
    @patch("onadata.libs.utils.xform_utils.set_project_perms_to_xform")
    def test_set_project_perms_to_xform_async(self, mock):
        """
        Test that the set_project_perms_to_xform_async task actually calls
        the set_project_perms_to_xform function
        """
        self._publish_transportation_form()
        set_project_perms_to_xform_async.delay(self.xform.pk, self.project.pk)
        self.assertTrue(mock.called)
        args, _kwargs = mock.call_args_list[0]
        self.assertEqual(args[0], self.xform)
        self.assertEqual(args[1], self.project)

    @patch("onadata.libs.utils.xform_utils.set_project_perms_to_xform")
    def test_set_project_perms_to_xform_async_mergedxform(self, mock):
        """set_project_perms_to_xform_async sets permissions for a MergedXForm"""
        merged_xf = self._create_merged_dataset()
        set_project_perms_to_xform_async.delay(merged_xf.pk, self.project.pk)
        expected_calls = [
            call(merged_xf.xform_ptr, self.project),
            call(merged_xf, self.project),
        ]
        mock.assert_has_calls(expected_calls, any_order=True)

    def test_assign_change_asset_permission(self):
        """
        Test that the `assign_change_asset_permission` function calls
        the External service with the correct payload
        """
        session_mock = MagicMock()
        asset_id = "some_id"
        usernames = ["bob", "john", "doe"]
        resp = Response()
        resp.status_code = 200
        session_mock.post.return_value = resp

        assign_change_asset_permission(
            "http://example.com", asset_id, usernames, session_mock
        )
        session_mock.post.assert_called()
        session_mock.post.assert_called_with(
            f"http://example.com/api/v2/assets/{asset_id}/permission-assignments/bulk/",
            json=[
                {
                    "user": "http://example.com/api/v2/users/bob/",
                    "permission": "http://example.com/api/v2/permissions/change_asset/",
                },
                {
                    "user": "http://example.com/api/v2/users/john/",
                    "permission": "http://example.com/api/v2/permissions/change_asset/",
                },
                {
                    "user": "http://example.com/api/v2/users/doe/",
                    "permission": "http://example.com/api/v2/permissions/change_asset/",
                },
            ],
        )

    def test_retrieve_asset_permission(self):
        """
        Test that the `retrieve_asset_permissions` function calls
        the External service with the correct payload
        """
        session_mock = MagicMock()
        asset_id = "some_id"
        service_url = "http://example.com"
        resp = Response()
        resp.status_code = 200
        # pylint: disable=protected-access
        resp._content = (
            b'[{"user": "http://example.com/api/v2/users/bob", "url": '
            b'"http://example.com/api/v2/permission-assignments/some_uuid"}]'
        )
        session_mock.get.return_value = resp

        ret = retrieve_asset_permissions(service_url, asset_id, session_mock)
        session_mock.get.assert_called()
        session_mock.get.assert_called_with(
            f"{service_url}/api/v2/assets/{asset_id}/permission-assignments/"
        )
        self.assertEqual(
            ret, {"bob": ["http://example.com/api/v2/permission-assignments/some_uuid"]}
        )

    def test_retrieve_asset_permission_special_usernames(self):
        """
        `retrieve_asset_permissions` returns full usernames for users
        whose names contain characters such as ., -, + and @
        """
        session_mock = MagicMock()
        asset_id = "some_id"
        service_url = "http://example.com"
        resp = Response()
        resp.status_code = 200
        # pylint: disable=protected-access
        resp._content = (
            b'[{"user": "http://example.com/api/v2/users/john.doe/", "url": '
            b'"http://example.com/api/v2/permission-assignments/uuid1/"},'
            b'{"user": "http://example.com/api/v2/users/mary-jane/", "url": '
            b'"http://example.com/api/v2/permission-assignments/uuid2/"},'
            b'{"user": "http://example.com/api/v2/users/user+1@example.com/", "url": '
            b'"http://example.com/api/v2/permission-assignments/uuid3/"}]'
        )
        session_mock.get.return_value = resp

        ret = retrieve_asset_permissions(service_url, asset_id, session_mock)

        self.assertEqual(
            ret,
            {
                "john.doe": ["http://example.com/api/v2/permission-assignments/uuid1/"],
                "mary-jane": [
                    "http://example.com/api/v2/permission-assignments/uuid2/"
                ],
                "user+1@example.com": [
                    "http://example.com/api/v2/permission-assignments/uuid3/"
                ],
            },
        )

    @override_settings(KPI_INTERNAL_SERVICE_URL="http://kpi.example.com")
    @patch("onadata.libs.utils.project_utils.requests.session")
    def test_propagate_project_permissions_full_admin_set(self, mock_session):
        """
        `propagate_project_permissions` sends the complete set of project
        admins (managers/owners) to the KPI bulk permission-assignments
        endpoint, including admins already assigned on KPI

        The bulk endpoint replaces the asset's assignments with the posted
        set; an admin left out of the payload loses their permissions.
        """
        self._publish_transportation_form()
        MetaData.published_by_formbuilder(self.xform, "True")
        alice = self._create_user("alice", "alice", create_profile=True)
        carol = self._create_user("carol", "carol", create_profile=True)
        ManagerRole.add(alice, self.project)
        ManagerRole.add(carol, self.project)

        session_mock = mock_session.return_value
        # On KPI, the asset owner and alice are already assigned
        get_resp = Response()
        get_resp.status_code = 200
        # pylint: disable=protected-access
        get_resp._content = (
            b'[{"user": "http://kpi.example.com/api/v2/users/bob/", "url": '
            b'"http://kpi.example.com/api/v2/permission-assignments/uuid1/"},'
            b'{"user": "http://kpi.example.com/api/v2/users/alice/", "url": '
            b'"http://kpi.example.com/api/v2/permission-assignments/uuid2/"}]'
        )
        session_mock.get.return_value = get_resp
        post_resp = Response()
        post_resp.status_code = 200
        session_mock.post.return_value = post_resp

        propagate_project_permissions(self.project)

        session_mock.post.assert_called_once()
        args, kwargs = session_mock.post.call_args
        self.assertEqual(
            args[0],
            f"http://kpi.example.com/api/v2/assets/{self.xform.id_string}"
            "/permission-assignments/bulk/",
        )
        self.assertCountEqual(
            kwargs["json"],
            [
                {
                    "user": "http://kpi.example.com/api/v2/users/alice/",
                    "permission": (
                        "http://kpi.example.com/api/v2/permissions/change_asset/"
                    ),
                },
                {
                    "user": "http://kpi.example.com/api/v2/users/carol/",
                    "permission": (
                        "http://kpi.example.com/api/v2/permissions/change_asset/"
                    ),
                },
            ],
        )

    @override_settings(KPI_INTERNAL_SERVICE_URL="http://kpi.example.com")
    @patch("onadata.libs.utils.project_utils.requests.session")
    def test_propagate_project_permissions_source_metadata(self, mock_session):
        """
        `propagate_project_permissions` propagates permissions for a form
        published on Onadata then edited on the Formbuilder

        Such forms have no `published_by_formbuilder` metadata; the link to
        the KPI asset is the `source` metadata and the asset uid is parsed
        from its URL instead of using the XForm `id_string`.
        """
        self._publish_transportation_form()
        MetaData.source(
            self.xform, "http://kpi.example.com/assets/aTestAssetUid123.json"
        )
        alice = self._create_user("alice", "alice", create_profile=True)
        ManagerRole.add(alice, self.project)

        session_mock = mock_session.return_value
        post_resp = Response()
        post_resp.status_code = 200
        session_mock.post.return_value = post_resp

        propagate_project_permissions(self.project)

        session_mock.post.assert_called_once()
        args, kwargs = session_mock.post.call_args
        self.assertEqual(
            args[0],
            "http://kpi.example.com/api/v2/assets/aTestAssetUid123"
            "/permission-assignments/bulk/",
        )
        self.assertCountEqual(
            kwargs["json"],
            [
                {
                    "user": "http://kpi.example.com/api/v2/users/alice/",
                    "permission": (
                        "http://kpi.example.com/api/v2/permissions/change_asset/"
                    ),
                },
            ],
        )

    @patch("onadata.libs.utils.project_utils.propagate_project_permissions")
    def test_propagate_project_permissions_async_retry(self, mock_propagate):
        """
        `propagate_project_permissions_async` retries when the KPI request
        fails with an `ExternalServiceRequestError`
        """
        self._publish_transportation_form()
        error = ExternalServiceRequestError("KPI is unreachable")
        mock_propagate.side_effect = error

        with patch.object(propagate_project_permissions_async, "retry") as mock_retry:
            propagate_project_permissions_async(self.project.pk)

        mock_retry.assert_called_once_with(exc=error, countdown=0)

    @override_settings(CELERY_TASK_ALWAYS_EAGER=True)
    @patch(
        "onadata.libs.utils.xform_utils.set_project_perms_to_xform_async.delay"  # noqa
    )
    @patch("onadata.libs.utils.xform_utils.set_project_perms_to_xform")
    def test_rabbitmq_connection_error(self, mock_set_perms_async, mock_set_perms):
        """
        Test rabbitmq connection error.
        """
        mock_set_perms_async.side_effect = OperationalError("connection error")
        self._publish_transportation_form()
        self.assertFalse(mock_set_perms_async.called)
        self.assertTrue(mock_set_perms.called)


class SetProjectPermsToObjectTestCase(TestBase):
    """Tests for set_project_perms_to_object"""

    def setUp(self):
        super().setUp()
        self._publish_transportation_form()
        self.alice = self._create_user(username="alice", password="abc123!!")
        ManagerRole.add(self.alice, self.project)

    def test_set_perms(self):
        """Project permissions are applied to object"""
        set_project_perms_to_object(self.xform, self.project)

        self.assertTrue(OwnerRole.user_has_role(self.user, self.xform))
        self.assertTrue(ManagerRole.user_has_role(self.alice, self.xform))

    def test_owners_team_permissions(self):
        """Object permissions for owners group are set"""
        team = Team.objects.create(
            name=f"{self.user.username}#Owners", organization=self.user
        )
        self.assertEqual(get_perms(team, self.xform), [])

        set_project_perms_to_object(self.xform, self.project)
        perms = get_perms(team, self.xform)

        self.assertTrue("add_xform" in perms)
        self.assertTrue("view_xform" in perms)
        self.assertTrue("change_xform" in perms)
        self.assertTrue("delete_xform" in perms)

    def test_xform_creator(self):
        """XForm creator is made owner"""
        self.xform.created_by = self.alice
        self.xform.save()

        self.assertFalse(OwnerRole.user_has_role(self.alice, self.xform))

        set_project_perms_to_object(self.xform, self.project)

        self.assertTrue(OwnerRole.user_has_role(self.alice, self.xform))


class GetKpiAssetUidTestCase(TestBase):
    """Tests for get_kpi_asset_uid"""

    def setUp(self):
        super().setUp()
        self._publish_transportation_form()

    def test_source_metadata(self):
        """Asset uid is parsed from the `source` metadata URL

        A form published on Onadata then edited on the Formbuilder keeps
        its original `id_string`; the KPI asset uid is only recorded in
        the URL of its `source` metadata.
        """
        MetaData.source(
            self.xform, "http://kpi.example.com/assets/aTestAssetUid123.json"
        )

        self.assertEqual(get_kpi_asset_uid(self.xform), "aTestAssetUid123")

    def test_published_by_formbuilder(self):
        """XForm `id_string` is returned for a form authored on the Formbuilder

        Such forms are marked with `published_by_formbuilder` metadata and
        their `id_string` matches the KPI asset uid.
        """
        MetaData.published_by_formbuilder(self.xform, "True")

        self.assertEqual(get_kpi_asset_uid(self.xform), self.xform.id_string)

    def test_source_metadata_priority(self):
        """Asset uid from the `source` metadata takes priority over the
        XForm `id_string` when a form has both `source` and
        `published_by_formbuilder` metadata
        """
        MetaData.source(
            self.xform, "http://kpi.example.com/assets/aTestAssetUid123.json"
        )
        MetaData.published_by_formbuilder(self.xform, "True")

        self.assertEqual(get_kpi_asset_uid(self.xform), "aTestAssetUid123")

    def test_source_metadata_not_kpi_asset_url(self):
        """XForm `id_string` is returned when the `source` metadata is not
        a KPI asset URL

        The `source` data_type is also used for source documents attached
        to a form; only a URL referencing a KPI asset records the uid.
        """
        MetaData.source(self.xform, "http://docs.example.com/manual.pdf")
        MetaData.published_by_formbuilder(self.xform, "True")

        self.assertEqual(get_kpi_asset_uid(self.xform), self.xform.id_string)

    def test_no_formbuilder_counterpart(self):
        """None is returned for a form that has no Formbuilder counterpart"""
        self.assertIsNone(get_kpi_asset_uid(self.xform))

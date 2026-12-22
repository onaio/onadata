# -*- coding: utf-8 -*-
"""Concurrency tests for role changes on one user.

TestBase is a TransactionTestCase: each thread has its own connection, and
the fixture must be committed for the other connections to see it.

The first change stops right after it reads the user's current permissions,
and the second change runs while it is held. The tests then check in
PostgreSQL that the second change waits for a lock the first one holds.
"""

import threading
import time
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.test.utils import CaptureQueriesContext

from guardian.shortcuts import get_user_perms

from onadata.apps.logger.models import merged_xform
from onadata.apps.logger.models.merged_xform import MergedXForm
from onadata.apps.logger.models.project import Project
from onadata.apps.logger.models.xform import XForm
from onadata.apps.main.tests.test_base import TestBase
from onadata.apps.viewer.models import data_dictionary
from onadata.libs import permissions
from onadata.libs.models.share_project import ShareProject
from onadata.libs.permissions import (
    DataEntryOnlyRole,
    DataEntryRole,
    OwnerRole,
    ReadOnlyRole,
    Role,
)
from onadata.libs.utils.user_auth import get_user_default_project

User = get_user_model()

WAIT = 10


def _backend_pid():
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_backend_pid()")
        return cursor.fetchone()[0]


def _form_perms(role):
    return set(role.class_to_permissions[XForm])


def _project_perms(role):
    return set(role.class_to_permissions[Project])


class TestRoleChangeConcurrency(TestBase):
    """Two changes to one user's role do not mix."""

    def setUp(self):
        super().setUp()
        self._publish_transportation_form()
        self.alice = self._create_user("alice", "alice")

    def _direct_perms(self, obj=None):
        return set(
            get_user_perms(User.objects.get(pk=self.alice.pk), obj or self.xform)
        )

    def _on_form(self, change):
        """Run change on objects loaded by the calling thread."""
        return lambda: change(
            User.objects.get(pk=self.alice.pk), XForm.objects.get(pk=self.xform.pk)
        )

    def _blocked_by(self, waiter, waiter_pid, holder_pid):
        """Return True once waiter_pid waits on a lock that holder_pid holds,
        or False if the waiter thread ends first."""
        deadline = time.monotonic() + WAIT
        while waiter.is_alive() and time.monotonic() < deadline:
            with connection.cursor() as cursor:
                cursor.execute(
                    "SELECT %s = ANY(pg_blocking_pids(%s))", [holder_pid, waiter_pid]
                )
                if cursor.fetchone()[0]:
                    return True
            time.sleep(0.01)
        return False

    def _race(self, first_change, second_change, second_waits=True):
        """Hold first_change after its read of the current perms, run
        second_change, then let first_change write. Return the errors.

        When second_waits is False, second_change must end while
        first_change is held."""
        # pylint: disable-next=protected-access
        real_get_direct_perms = permissions._get_direct_perms
        first_read = threading.Event()
        release = threading.Event()
        started = {"first": threading.Event(), "second": threading.Event()}
        pids = {}
        errors = []

        # Only the first change reads before first_read is set: the second
        # one starts after it.
        def hold_first_read(user_or_group, obj):
            perms = real_get_direct_perms(user_or_group, obj)
            if not first_read.is_set():
                first_read.set()
                release.wait(timeout=WAIT * 3)
            return perms

        def run(change, name):
            try:
                pids[name] = _backend_pid()
                started[name].set()
                change()
            except Exception as error:  # pylint: disable=broad-exception-caught
                errors.append(error)
            finally:
                connection.close()

        first = threading.Thread(target=run, args=(first_change, "first"))
        second = threading.Thread(target=run, args=(second_change, "second"))
        with patch(
            "onadata.libs.permissions._get_direct_perms", side_effect=hold_first_read
        ):
            try:
                first.start()
                self.assertTrue(
                    first_read.wait(timeout=WAIT), "the first change never read"
                )
                second.start()
                if second_waits:
                    self.assertTrue(started["second"].wait(timeout=WAIT))
                    self.assertTrue(
                        self._blocked_by(second, pids["second"], pids["first"]),
                        "the second change did not wait for the first one",
                    )
                else:
                    second.join(timeout=WAIT)
                    self.assertTrue(first.is_alive(), "the first change was not held")
                    self.assertFalse(
                        second.is_alive(), "the second change waited for the first one"
                    )
            finally:
                release.set()
                first.join(timeout=WAIT)
                if second.ident is not None:
                    second.join(timeout=WAIT)

        self.assertFalse(first.is_alive(), "the first change did not finish")
        self.assertFalse(second.is_alive(), "the second change did not finish")
        return errors

    def test_two_role_changes_leave_one_complete_role(self):
        """
        DataEntryOnlyRole drops export and data access; ReadOnlyRole drops
        submission access. Each must see the other's result, or the user is
        left with view access alone, which is no role.
        """
        DataEntryRole.add(self.alice, self.xform)
        self.assertEqual(self._direct_perms(), _form_perms(DataEntryRole))

        errors = self._race(
            self._on_form(ReadOnlyRole.add), self._on_form(DataEntryOnlyRole.add)
        )

        self.assertEqual(errors, [])
        self.assertIn(
            self._direct_perms(),
            [_form_perms(ReadOnlyRole), _form_perms(DataEntryOnlyRole)],
        )

    def test_role_change_and_removal_leave_no_partial_role(self):
        """
        A removal that runs while a role change is held must not leave the
        change to add only the perms it thought were missing.
        """
        ReadOnlyRole.add(self.alice, self.xform)
        self.assertEqual(self._direct_perms(), _form_perms(ReadOnlyRole))
        self.assertLess(_form_perms(ReadOnlyRole), _form_perms(DataEntryRole))

        errors = self._race(
            self._on_form(DataEntryRole.add),
            self._on_form(Role.remove_obj_permissions),
        )

        self.assertEqual(errors, [])
        self.assertIn(self._direct_perms(), [set(), _form_perms(DataEntryRole)])

    @patch(
        "onadata.libs.models.share_project.propagate_project_permissions_async"
        ".apply_async"
    )
    def test_project_share_and_removal_leave_one_state(self, _mock_propagate):
        """
        A share and a removal of one project for the same user leave the role
        on the project and its form, or no role on either.
        """
        DataEntryRole.add(self.alice, self.project)
        DataEntryRole.add(self.alice, self.xform)
        self.assertEqual(list(self.project.xform_set.all()), [self.xform])
        self.assertEqual(
            self._direct_perms(self.project), _project_perms(DataEntryRole)
        )
        self.assertEqual(self._direct_perms(), _form_perms(DataEntryRole))

        def share(remove):
            return lambda: ShareProject(
                Project.objects.get(pk=self.project.pk),
                self.alice.username,
                ReadOnlyRole.name,
                remove,
            ).save()

        # The share's first read is its project read, made under the user's
        # lock and before it touches the form.
        errors = self._race(share(False), share(True))

        self.assertEqual(errors, [])
        self.assertIn(
            (self._direct_perms(self.project), self._direct_perms()),
            [
                (set(), set()),
                (_project_perms(ReadOnlyRole), _form_perms(ReadOnlyRole)),
            ],
        )

    @patch(
        "onadata.libs.models.share_project.propagate_project_permissions_async"
        ".apply_async"
    )
    def test_share_does_not_hold_up_the_user_in_another_project(self, _mock):
        """
        While a share of one project to a user runs, a role change for that
        user in another project does not wait for it.
        """
        other_project = get_user_default_project(self.alice)
        self.assertNotEqual(other_project.pk, self.project.pk)

        errors = self._race(
            lambda: ShareProject(
                Project.objects.get(pk=self.project.pk),
                self.alice.username,
                ReadOnlyRole.name,
            ).save(),
            lambda: OwnerRole.add(
                User.objects.get(pk=self.alice.pk),
                Project.objects.get(pk=other_project.pk),
            ),
            second_waits=False,
        )

        self.assertEqual(errors, [])
        self.assertTrue(OwnerRole.user_has_role(self.alice, other_project))
        self.assertTrue(ReadOnlyRole.user_has_role(self.alice, self.project))

    @patch("onadata.libs.utils.xform_utils.set_project_perms_to_xform_async.delay")
    def test_publish_and_merged_dataset_in_one_project_do_not_deadlock(
        self, _mock_task
    ):
        """
        A form in bob's project, owned by bob and uploaded by alice, and a
        merged dataset in the same project, owned by alice and made by bob,
        are set up at the same time. Both succeed. Each handler changes the
        owner's role first, so their first role changes are for different
        users.
        """
        bob = self.user
        merged = self._create_merged_dataset()
        # pylint: disable-next=protected-access
        real_get_direct_perms = permissions._get_direct_perms
        barrier = threading.Barrier(2)
        seen = threading.local()
        first_changed = {}
        errors = []

        def meet_after_first_read(user_or_group, obj):
            perms = real_get_direct_perms(user_or_group, obj)
            if not getattr(seen, "done", False):
                seen.done = True
                first_changed[threading.get_ident()] = user_or_group.pk
                try:
                    barrier.wait(timeout=2)
                except threading.BrokenBarrierError:
                    # Expected with the lock: the other handler waits on it
                    # before its first read, so the barrier times out.
                    pass
            return perms

        def publish():
            form = XForm.objects.get(pk=self.xform.pk)
            form.user = User.objects.get(pk=bob.pk)
            form.created_by = User.objects.get(pk=self.alice.pk)
            data_dictionary.set_object_permissions(XForm, instance=form, created=True)

        def merge():
            dataset = MergedXForm.objects.get(pk=merged.pk)
            dataset.user = User.objects.get(pk=self.alice.pk)
            dataset.created_by = User.objects.get(pk=bob.pk)
            merged_xform.set_object_permissions(
                MergedXForm, instance=dataset, created=True
            )

        def run(handler):
            try:
                with transaction.atomic():
                    handler()
            except Exception as error:  # pylint: disable=broad-exception-caught
                errors.append(error)
            finally:
                connection.close()

        threads = [
            threading.Thread(target=run, args=(publish,)),
            threading.Thread(target=run, args=(merge,)),
        ]
        with patch(
            "onadata.libs.permissions._get_direct_perms",
            side_effect=meet_after_first_read,
        ):
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=WAIT * 3)

        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertEqual(set(first_changed.values()), {bob.pk, self.alice.pk})
        self.assertEqual(errors, [])
        self.assertTrue(OwnerRole.user_has_role(self.alice, self.xform))
        self.assertTrue(OwnerRole.user_has_role(self.alice, merged))

    def test_lock_role_changes_takes_the_locks_in_one_order(self):
        """
        lock_role_changes takes the same locks in the same order, whatever
        the order of the changes it is given.
        """
        bob = User.objects.get(pk=self.user.pk)
        alice = User.objects.get(pk=self.alice.pk)

        def locks_taken(*changes):
            with CaptureQueriesContext(connection) as queries:
                with permissions.lock_role_changes(*changes):
                    pass
            return [
                query["sql"]
                for query in queries
                if "pg_advisory_xact_lock" in query["sql"]
            ]

        bob_first = locks_taken((bob, self.project), (alice, self.project))
        alice_first = locks_taken((alice, self.project), (bob, self.project))

        self.assertEqual(len(bob_first), 2)
        self.assertEqual(bob_first, alice_first)

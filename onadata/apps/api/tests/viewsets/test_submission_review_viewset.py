"""
Submission Review ViewSet Tests Module
"""

from __future__ import unicode_literals

from concurrent.futures import ThreadPoolExecutor
from threading import Event
from time import monotonic, sleep
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection
from django.db.models.signals import post_save
from django.test.utils import CaptureQueriesContext

from rest_framework.test import APIRequestFactory, force_authenticate

from onadata.apps.api.viewsets.submission_review_viewset import SubmissionReviewViewSet
from onadata.apps.api.viewsets.xform_submission_viewset import XFormSubmissionViewSet
from onadata.apps.logger.models import (
    Entity,
    EntityHistory,
    EntityList,
    Instance,
    Note,
    Project,
    RegistrationForm,
    SubmissionReview,
    XForm,
)
from onadata.apps.logger.models.instance import _update_geopoints
from onadata.apps.main.models.meta_data import MetaData
from onadata.apps.main.tests.test_base import TestBase
from onadata.apps.messaging.constants import SUBMISSION_REVIEWED, XFORM
from onadata.libs.permissions import EditorRole, ManagerRole, OwnerRole, ReadOnlyRole
from onadata.libs.utils.common_tags import REVIEW_COMMENT, REVIEW_STATUS
from onadata.libs.utils.common_tools import get_uuid
from onadata.libs.utils.entities_utils import (
    MAX_ENTITY_LOCKS,
    _advisory_lock_key,
    _bulk_registrations,
)


class TestSubmissionReviewViewSet(TestBase):
    """
    Test SubmissionReviewViewset Class
    """

    def setUp(self):
        super(TestSubmissionReviewViewSet, self).setUp()
        self._create_user_and_login()
        self._publish_transportation_form()
        self._make_submissions()
        self.factory = APIRequestFactory()
        self.extra = {"HTTP_AUTHORIZATION": "Token %s" % self.user.auth_token}

    @property
    def _first_xform_instance(self):
        """
        Retuns the first instance for an xform
        """
        return self.xform.instances.all().order_by("pk")[0]

    def _create_submission_review(self):
        """
        Utility method creates Submission Review
        """
        instance_id = self._first_xform_instance.id
        # Ensure Managers can create a Submission Review
        self._create_user_and_login("bob", "1234")
        ManagerRole.add(self.user, self._first_xform_instance.xform)
        submission_data = {"note": "Supreme Overload!", "instance": instance_id}

        view = SubmissionReviewViewSet.as_view({"post": "create"})
        request = self.factory.post("/", data=submission_data, **self.extra)
        response = view(request=request)

        self.assertEqual(201, response.status_code)
        self.assertEqual("Supreme Overload!", response.data["note"])
        self.assertEqual(instance_id, response.data["instance"])

        return response.data

    @patch("onadata.apps.api.viewsets.submission_review_viewset.send_message")
    def test_submission_review_create(self, mock_send_message):
        """
        Test we can create a submission review
        """
        submission_review_data = self._create_submission_review()
        submission_review = SubmissionReview.objects.get(
            id=submission_review_data["id"]
        )
        # sends message upon saving the submission review
        self.assertTrue(mock_send_message.called)
        mock_send_message.assert_called_with(
            instance_id=submission_review.instance_id,
            target_id=submission_review.instance.xform.id,
            target_type=XFORM,
            user=submission_review.created_by,
            message_verb=SUBMISSION_REVIEWED,
        )

    @patch("onadata.apps.api.viewsets.submission_review_viewset.send_message")
    def test_bulk_create_submission_review(self, mock_send_message):
        """
        Test that we can bulk create submission reviews
        """
        instances = self.xform.instances.all()
        submission_data = [
            {
                "note": "This is not very good, is it?",
                "instance": _.id,
                "status": SubmissionReview.REJECTED,
            }
            for _ in instances
        ]
        view = SubmissionReviewViewSet.as_view({"post": "create"})

        # get DRF to use the JSON renderer as other renderes are likely to fail
        self.extra["format"] = "json"

        request = self.factory.post("/", data=submission_data, **self.extra)
        response = view(request=request)

        self.assertEqual(201, response.status_code)
        self.assertEqual(4, len(response.data))
        already_seen = []
        # sends message upon saving the submission review
        self.assertTrue(mock_send_message.called)
        mock_send_message.assert_called_with(
            instance_id=[s.id for s in self.xform.instances.all()],
            target_id=self.xform.id,
            target_type=XFORM,
            user=request.user,
            message_verb=SUBMISSION_REVIEWED,
        )
        for item in response.data:
            # the note should match what we provided
            self.assertEqual("This is not very good, is it?", item["note"])
            # the status should be rejected
            self.assertEqual(SubmissionReview.REJECTED, item["status"])
            # the instance id must be valid
            self.assertTrue(instances.filter(id=item["instance"]).exists())
            # all the submission reviews must have different instance fields
            self.assertFalse(item["instance"] in already_seen)
            already_seen.append(item["instance"])
            # ensure that the instance JSON has the submission fields
            instance = Instance.objects.get(pk=item["instance"])
            self.assertEqual(
                "This is not very good, is it?", instance.json[REVIEW_COMMENT]
            )
            self.assertEqual(SubmissionReview.REJECTED, instance.json[REVIEW_STATUS])

    def test_bulk_create_submission_review_permissions(self):
        """
        Test that bulk create fails when the user has no permission to
        any submission
        """
        instances = self.xform.instances.all()
        submission_data = [
            {"note": "Nope!!", "instance": _.id, "status": SubmissionReview.REJECTED}
            for _ in instances
        ]

        self._create_user_and_login("dave", "1234")
        extra = {
            "HTTP_AUTHORIZATION": "Token %s" % self.user.auth_token,
            "format": "json",
        }

        view = SubmissionReviewViewSet.as_view({"post": "create"})

        # dave should not be able to bulk create submission reviews
        request = self.factory.post("/", data=submission_data, **extra)
        response = view(request=request)

        self.assertEqual(403, response.status_code)

    def test_submission_review_list(self):
        """
        Test we can list submission reviews
        """
        submission_review_data = self._create_submission_review()
        self._create_submission_review()

        view = SubmissionReviewViewSet.as_view({"get": "list"})
        request = self.factory.get("/", **self.extra)

        response = view(request=request)

        self.assertEqual(200, response.status_code)
        self.assertEqual(2, len(response.data))
        self.assertEqual(submission_review_data["id"], response.data[0]["id"])

    def test_retrieve_submission_review(self):
        """
        Test we can retrieve a submission review
        """
        submission_review_data = self._create_submission_review()

        view = SubmissionReviewViewSet.as_view({"get": "retrieve"})
        request = self.factory.get("/", **self.extra)
        response = view(request=request, pk=submission_review_data["id"])

        self.assertEqual(response.status_code, 200)
        self.assertEqual(submission_review_data["id"], response.data["id"])

    def test_submission_review_anonymous_access(self):
        """
        Anonymous users cannot list or retrieve submission reviews
        """
        submission_review_data = self._create_submission_review()

        view = SubmissionReviewViewSet.as_view({"get": "list"})
        request = self.factory.get("/")
        response = view(request=request)

        self.assertEqual(401, response.status_code)

        view = SubmissionReviewViewSet.as_view({"get": "retrieve"})
        request = self.factory.get("/")
        response = view(request=request, pk=submission_review_data["id"])

        self.assertEqual(401, response.status_code)

    def test_submission_review_requires_form_role(self):
        """
        Users without a role on the form cannot read its
        submission reviews
        """
        submission_review_data = self._create_submission_review()

        self._create_user_and_login("dave", "1234")
        extra = {"HTTP_AUTHORIZATION": "Token %s" % self.user.auth_token}

        view = SubmissionReviewViewSet.as_view({"get": "list"})
        request = self.factory.get("/", **extra)
        response = view(request=request)

        self.assertEqual(200, response.status_code)
        self.assertEqual(0, len(response.data))

        # filtering by instance does not leak the reviews either
        request = self.factory.get(
            "/", {"instance": submission_review_data["instance"]}, **extra
        )
        response = view(request=request)

        self.assertEqual(200, response.status_code)
        self.assertEqual(0, len(response.data))

        view = SubmissionReviewViewSet.as_view({"get": "retrieve"})
        request = self.factory.get("/", **extra)
        response = view(request=request, pk=submission_review_data["id"])

        self.assertEqual(404, response.status_code)

    def test_submission_review_readable_with_form_role(self):
        """
        Any user with a role on the form can read its submission reviews
        """
        submission_review_data = self._create_submission_review()
        form = Instance.objects.get(id=submission_review_data["instance"]).xform

        self._create_user_and_login("dave", "1234")
        ReadOnlyRole.add(self.user, form)
        extra = {"HTTP_AUTHORIZATION": "Token %s" % self.user.auth_token}

        view = SubmissionReviewViewSet.as_view({"get": "list"})
        request = self.factory.get("/", **extra)
        response = view(request=request)

        self.assertEqual(200, response.status_code)
        self.assertEqual(1, len(response.data))
        self.assertEqual(submission_review_data["id"], response.data[0]["id"])

        view = SubmissionReviewViewSet.as_view({"get": "retrieve"})
        request = self.factory.get("/", **extra)
        response = view(request=request, pk=submission_review_data["id"])

        self.assertEqual(200, response.status_code)

    def test_submission_review_update(self):
        """
        Test that we can update submission_reviews
        """
        data = self._create_submission_review()

        new_data = {"note": "My name is Davis!", "status": SubmissionReview.APPROVED}

        view = SubmissionReviewViewSet.as_view({"patch": "partial_update"})
        request = self.factory.patch("/", data=new_data, **self.extra)
        response = view(request=request, pk=data["id"])

        self.assertEqual(200, response.status_code)

    def test_editing_approved_review_comment(self):
        """Editing an approved review's comment does not re-apply its Entity update"""
        xform = self._publish_entity_update_form(self.user)
        MetaData.submission_review(xform, "true")
        instance = self._create_entity_update_instance(
            xform, 30, "2024-05-28", "45d27780-48fd-4035-8655-9332649385bd"
        )
        note = Note.objects.create(instance=instance, note="Looks good")
        review = SubmissionReview.objects.create(
            instance=instance, note=note, status=SubmissionReview.APPROVED
        )
        self._simulate_existing_entity()
        view = SubmissionReviewViewSet.as_view({"patch": "partial_update"})
        request = self.factory.patch("/", data={"note": "Measured twice"}, **self.extra)

        response = view(request=request, pk=review.pk)

        self.assertEqual(response.status_code, 200)
        self.entity.refresh_from_db()
        self.assertEqual(self.entity.json["circumference_cm"], 300)
        self.assertEqual(self.entity.history.count(), 0)
        instance.refresh_from_db()
        self.assertEqual(instance.json[REVIEW_COMMENT], "Measured twice")

    def test_submission_review_permission(self):
        """
        Test that submission review access to unauthorized users
        """
        data = self._create_submission_review()
        form = Instance.objects.get(id=data["instance"]).xform
        self._create_user_and_login("dave", "1234")
        extra = {"HTTP_AUTHORIZATION": "Token %s" % self.user.auth_token}
        # Editors should not be able to create, update, delete
        # reviews. Only Admins and Managers should have these permissions
        EditorRole.add(self.user, form)

        view = SubmissionReviewViewSet.as_view(
            {
                "post": "create",
                "get": "list",
                "patch": "partial_update",
                "delete": "destroy",
            }
        )

        # `dave` user should not be able to create reviews on
        # an xform where he/she has no Admin privileges
        review = {
            "note": "Hey there!",
            "status": SubmissionReview.APPROVED,
            "instance": data["instance"],
        }

        request = self.factory.post("/", data=review, **extra)
        response = view(request=request)

        self.assertEqual(403, response.status_code)

        # `dave` user should not be able to update reviews on
        # an xform where he/she has no Admin privileges
        new_data = {"note": "Hey there!", "status": SubmissionReview.APPROVED}

        request = self.factory.patch("/", data=new_data, **extra)
        response = view(request=request, pk=data["id"])

        self.assertEqual(403, response.status_code)

        # `dave` user should not be able to delete reviews on
        # an xform they have no Admin Privileges on
        request = self.factory.delete("/", **extra)
        response = view(request=request, pk=data["id"])

        self.assertEqual(403, response.status_code)

    def test_delete_submission_review(self):
        """
        Test:
            - Soft-Deletes Submission Review
            - Deleted Submission Reviews Do not show up on
              on list
        """
        submission_review_data = self._create_submission_review()

        # Shows up on list
        view = SubmissionReviewViewSet.as_view({"get": "list", "delete": "destroy"})
        request = self.factory.get("/", **self.extra)

        response = view(request=request)

        self.assertEqual(200, response.status_code)
        self.assertEqual(1, len(response.data))

        request = self.factory.delete("/", **self.extra)
        response = view(request=request, pk=submission_review_data["id"])

        self.assertEqual(204, response.status_code)

        # Doesn't show up on list after deletion
        request = self.factory.get("/", **self.extra)
        response = view(request=request)

        self.assertEqual(200, response.status_code)
        self.assertEqual(0, len(response.data))

    def test_submission_review_instance_filter(self):
        """
        Test can filter Submission Reviews By Instance
        """
        review_one_data = self._create_submission_review()

        review_two_data = {
            "note": "Sup ?",
            "instance": self.xform.instances.all().order_by("pk")[1].id,
        }

        view = SubmissionReviewViewSet.as_view({"post": "create", "get": "list"})
        request = self.factory.post("/", data=review_two_data, **self.extra)
        response = view(request=request)

        self.assertEqual(201, response.status_code)
        self.assertEqual(2, len(SubmissionReview.objects.all()))

        # Can filter submission review list by instance
        request = self.factory.get(
            "/", {"instance": review_one_data["instance"]}, **self.extra
        )
        response = view(request=request)
        self.assertEqual(200, response.status_code)
        self.assertEqual(1, len(response.data))
        self.assertEqual(review_one_data["id"], response.data[0]["id"])

    def test_submission_review_status_filter(self):
        """
        Test can filter Submission Reviews By Status
        """
        review_one_data = self._create_submission_review()

        review_two_data = {
            "note": "Sup ?",
            "instance": review_one_data["instance"],
            "status": SubmissionReview.APPROVED,
        }

        view = SubmissionReviewViewSet.as_view({"post": "create", "get": "list"})
        request = self.factory.post("/", data=review_two_data, **self.extra)
        response = view(request=request)

        self.assertEqual(201, response.status_code)
        self.assertEqual(2, len(SubmissionReview.objects.all()))

        # Can filter submission review list by instance
        request = self.factory.get(
            "/", {"status": SubmissionReview.PENDING}, **self.extra
        )
        response = view(request=request)
        self.assertEqual(200, response.status_code)
        self.assertEqual(1, len(response.data))
        self.assertEqual(review_one_data["id"], response.data[0]["id"])

    def test_submission_review_created_by_filter(self):
        """
        Test we can filter by created_by
        """
        review_one_data = self._create_submission_review()
        submission_review = SubmissionReview.objects.get(id=review_one_data["id"])
        self._create_user_and_login("dave", "1234")
        extra = {"HTTP_AUTHORIZATION": "Token %s" % self.user.auth_token}

        # Ensure user is an Admin
        OwnerRole.add(self.user, submission_review.instance.xform)

        review_two_data = {
            "note": "Sup ?",
            "instance": review_one_data["instance"],
            "status": SubmissionReview.APPROVED,
        }

        view = SubmissionReviewViewSet.as_view({"post": "create", "get": "list"})
        request = self.factory.post("/", data=review_two_data, **extra)
        response = view(request=request)

        self.assertEqual(201, response.status_code)
        review_two_data = response.data
        self.assertEqual(2, len(SubmissionReview.objects.all()))

        # Can filter submission review list by created_by
        request = self.factory.get("/", {"created_by": self.user.id}, **self.extra)
        response = view(request=request)
        self.assertEqual(200, response.status_code)
        self.assertEqual(1, len(response.data))
        self.assertEqual(review_two_data["id"], response.data[0]["id"])

    def test_bulk_review_of_deleted_submissions_skips_form_saves(self):
        """Review metadata on deleted submissions must not lock their forms."""
        instances = list(self.xform.instances.order_by("pk")[:2])
        for instance in instances:
            instance.set_deleted(user=self.user)
        data = [
            {"instance": instance.pk, "status": SubmissionReview.APPROVED}
            for instance in instances
        ]
        request = self.factory.post("/", data, format="json", **self.extra)
        view = SubmissionReviewViewSet.as_view({"post": "create"})

        with (
            patch(
                "onadata.apps.logger.models.instance._update_geopoints",
                wraps=_update_geopoints,
            ) as update_geopoints,
            patch.object(XForm, "save", autospec=True, side_effect=XForm.save) as save,
        ):
            response = view(request=request)

        self.assertEqual(response.status_code, 201)
        for instance in instances:
            instance.refresh_from_db()
            self.assertIsNotNone(instance.deleted_at)
            self.assertTrue(instance.has_a_review)
            self.assertEqual(instance.reviews.get().status, SubmissionReview.APPROVED)
        update_geopoints.assert_not_called()
        save.assert_not_called()

    def test_bulk_create_approved_review_missiong_note(self):
        """
        Test that we can bulk create approved submission reviews without a note
        """
        instances = self.xform.instances.all()
        submission_data = [
            {"instance": _.id, "status": SubmissionReview.APPROVED} for _ in instances
        ]
        view = SubmissionReviewViewSet.as_view({"post": "create"})

        self.extra["format"] = "json"

        request = self.factory.post("/", data=submission_data, **self.extra)
        response = view(request=request)

        self.assertEqual(201, response.status_code)
        self.assertEqual(4, len(response.data))

        submission_data = [
            {"instance": _.id, "status": SubmissionReview.PENDING, "note": None}
            for _ in instances
        ]

        self.extra["format"] = "json"

        request = self.factory.post("/", data=submission_data, **self.extra)
        response = view(request=request)

        self.assertEqual(201, response.status_code)
        self.assertEqual(4, len(response.data))


class TestEntityApproval(TestBase):
    """Review-enabled forms process entities during approval."""

    def setUp(self):
        """Publish a review-enabled form targeting a stored tree."""
        super().setUp()
        self.factory = APIRequestFactory()
        messages = patch(
            "onadata.apps.api.viewsets.submission_review_viewset.send_message"
        )
        self.send_message = messages.start()
        self.addCleanup(messages.stop)
        self._simulate_existing_entity()
        self.xform = self._publish_entity_update_form(self.user, self.project)
        MetaData.submission_review(self.xform, "true")

    def _pending_entities(self):
        """Store submissions without processing their entities.

        This recreates updates received when review still held them back. They
        are waiting for approval.
        """
        return patch(
            "onadata.libs.utils.entities_utils.create_or_update_entity_from_instance"
        )

    def _submit(self, entity_id, *, dataset="trees", update="1"):
        """Submit an update that waits for approval."""
        trees = list(Entity.objects.filter(entity_list=self.entity_list))
        instance_uuid = get_uuid(hex_only=False)
        attribute = "" if entity_id is None else f'id="{entity_id}"'
        xml = (
            '<data id="trees_update" version="2024050801">'
            f"<tree>{self.entity.uuid}</tree><circumference>400</circumference>"
            f"<meta><instanceID>uuid:{instance_uuid}</instanceID>"
            f'<entity dataset="{dataset}" {attribute} update="{update}"/></meta></data>'
        )
        request = self.factory.post(
            f"/enketo/{self.xform.pk}/submission",
            {"xml_submission_file": SimpleUploadedFile("submission.xml", xml.encode())},
            HTTP_AUTHORIZATION=f"Token {self.user.auth_token}",
        )
        view = XFormSubmissionViewSet.as_view({"post": "create"})
        with self._pending_entities():
            response = view(request, xform_pk=self.xform.pk)
        self.assertEqual(response.status_code, 201)
        for tree in trees:
            tree.refresh_from_db()
            self.assertEqual(tree.json["circumference_cm"], 300)
            self.assertFalse(tree.history.exists())
        instance = self.xform.instances.get(uuid=instance_uuid)
        self.assertFalse(instance.has_a_review)
        return {
            "instance": instance.pk,
            "status": SubmissionReview.APPROVED,
            "note": "OK",
        }

    def _state(self):
        """Snapshot the persisted rows affected by approval."""
        return {
            model.__name__: list(model.objects.order_by("pk").values())
            for model in (
                Instance, SubmissionReview, Note, Entity, EntityList, EntityHistory
            )
        }

    def _review(self, request, **kwargs):
        """Dispatch an authenticated review request."""
        actions = {"post": "create", "patch": "partial_update", "put": "update"}
        view = SubmissionReviewViewSet.as_view(actions)
        force_authenticate(request, self.user)
        return view(request, **kwargs)

    def _assert_failed_approval(self, request, **kwargs):
        """Check for a 400 response, no saved changes and no notification."""
        before = self._state()
        response = self._review(request, **kwargs)

        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.data, ["Entity ID must be a valid UUID."])
        self.assertEqual(self._state(), before)
        self.send_message.assert_not_called()

    def test_invalid_entity_id(self):
        """Reject malformed IDs including nonempty whitespace."""
        for entity_id in ("987654321012345", " "):
            with self.subTest(entity_id=entity_id):
                data = self._submit(entity_id)
                request = self.factory.post("/", data, format="json")
                self._assert_failed_approval(request)

    def _assert_list_lock_only(self, queries):
        """Check that the only advisory lock is an exclusive one on the list."""
        key = _advisory_lock_key(f"entity_list:{self.entity_list.pk}")
        locks = [q["sql"] for q in queries if "pg_advisory_xact_lock" in q["sql"]]
        self.assertEqual(len(locks), 1)
        self.assertRegex(locks[0], rf"^SELECT pg_advisory_xact_lock\(\s*{key}\)$")

    def test_bulk_approval_with_only_malformed_target(self):
        """A batch locks the entity list even if the entity ID is malformed."""
        data = [self._submit("12345"), self._submit(None)]
        with CaptureQueriesContext(connection) as queries:
            self._assert_failed_approval(self.factory.post("/", data, format="json"))
        self._assert_list_lock_only(queries)
        self.assertIsNone(_bulk_registrations.get())

    def test_bulk_approval_rolls_back_first_update(self):
        """Roll back an earlier valid approval when the second one fails."""
        valid = self._submit(self.entity.uuid)
        invalid = self._submit("12345")
        request = self.factory.post("/", [valid, invalid], format="json")
        saved_history = []

        def record_history(instance, **kwargs):
            saved_history.append((instance.instance_id, instance.version))

        post_save.connect(record_history, sender=EntityHistory)
        try:
            with self.assertLogs(
                "onadata.libs.utils.entities_utils", level="WARNING"
            ) as logs:
                self._assert_failed_approval(request)
        finally:
            post_save.disconnect(record_history, sender=EntityHistory)

        self.assertEqual(saved_history, [(valid["instance"], 2)])
        self.assertEqual(
            [record.getMessage() for record in logs.records],
            [f"Invalid entity ID for submission {invalid['instance']}"],
        )

        self.entity.refresh_from_db()
        self.assertEqual(self.entity.version, 1)
        self.assertFalse(self.entity.history.exists())

        # Retry the same first item to prove it really updates this entity.
        request = self.factory.post("/", [valid], format="json")
        response = self._review(request)
        self.assertEqual(response.status_code, 201)
        self.entity.refresh_from_db()
        self.assertEqual(self.entity.json["circumference_cm"], 400)
        self.assertEqual(self.entity.version, 2)
        history = self.entity.history.get()
        self.assertEqual(history.instance_id, valid["instance"])
        self.assertEqual(history.version, self.entity.version)
        self.send_message.assert_called_once()

    def test_inactive_entity_node(self):
        """A disabled update neither validates its ID nor locks its list."""
        skipped = self._submit("N/A", update="false")
        empty = self._submit(None)
        valid = self._submit(self.entity.uuid)
        with CaptureQueriesContext(connection) as queries:
            response = self._review(
                self.factory.post("/", [skipped, empty], format="json")
            )
        self.assertEqual(response.status_code, 201)
        self.assertFalse(any("pg_advisory_xact_lock" in q["sql"] for q in queries))

        skipped = self._submit("N/A", update="false")
        response = self._review(self.factory.post("/", [valid, skipped], format="json"))
        self.assertEqual(response.status_code, 201)
        self.entity.refresh_from_db()
        self.assertEqual(self.entity.json["circumference_cm"], 400)
        self.assertEqual(self.entity.history.get().instance_id, valid["instance"])

    def _check_late_target(self, *, rename):
        """Change the registration after the first update, then retry both."""
        other = EntityList.objects.create(
            project=self.project, name="old" if rename else "shrubs"
        )
        if rename:
            RegistrationForm.objects.create(xform=self.xform, entity_list=other)
        shrub = Entity.objects.create(entity_list=other, json=self.entity.json)
        first = self._submit(self.entity.uuid)
        second = self._submit(shrub.uuid, dataset="shrubs")
        data = [first, second]

        def publish(instance=None, **kwargs):
            if instance is not None and instance.instance_id != first["instance"]:
                return
            if rename:
                EntityList.objects.filter(pk=other.pk).update(name="shrubs")
            else:
                RegistrationForm.objects.create(xform=self.xform, entity_list=other)

        before = self._state()
        post_save.connect(publish, sender=EntityHistory)
        try:
            response = self._review(self.factory.post("/", data, format="json"))
        finally:
            post_save.disconnect(publish, sender=EntityHistory)

        self.assertEqual(response.status_code, 409)
        self.assertIn("retry", response.data["detail"])
        self.assertEqual(self._state(), before)
        self.send_message.assert_not_called()
        self.assertIsNone(_bulk_registrations.get())

        # The simulated publish was in the rolled-back transaction too.
        publish()
        response = self._review(self.factory.post("/", data, format="json"))
        self.assertEqual(response.status_code, 201)
        self.assertIsNone(_bulk_registrations.get())
        self.entity.refresh_from_db()
        self.assertEqual(self.entity.json["circumference_cm"], 400)
        self.assertEqual(self.entity.history.get().instance_id, first["instance"])
        self.assertEqual(shrub.history.get().instance_id, second["instance"])
        self.send_message.assert_called_once()

    def test_registration_added_during_batch(self):
        """The API returns 409 if a new registration matches during the batch."""
        self._check_late_target(rename=False)

    def test_list_renamed_during_batch(self):
        """The API returns 409 if a list rename makes it match the dataset."""
        self._check_late_target(rename=True)

    def test_inactive_registration_with_same_dataset_name(self):
        """Inactive registrations in other projects are ignored and unlocked."""
        RegistrationForm.objects.filter(xform=self.xform).delete()
        for name in ("Before", None, "After"):
            entity_list = self.entity_list
            if name:
                project = Project.objects.create(
                    name=name, organization=self.user, created_by=self.user
                )
                entity_list = EntityList.objects.create(project=project, name="trees")
            RegistrationForm.objects.create(
                xform=self.xform, entity_list=entity_list, is_active=name is None
            )
        valid = self._submit(self.entity.uuid)
        invalid = self._submit("12345")
        request = self.factory.post("/", [valid, invalid], format="json")
        self._assert_failed_approval(request)

        skipped = self._submit(None)
        with CaptureQueriesContext(connection) as queries:
            response = self._review(
                self.factory.post("/", [valid, skipped], format="json")
            )
        self.assertEqual(response.status_code, 201)
        self._assert_list_lock_only(queries)
        self.entity.refresh_from_db()
        self.assertEqual(self.entity.json["circumference_cm"], 400)
        self.assertEqual(self.entity.history.get().instance_id, valid["instance"])
        self.send_message.assert_called_once()

    def test_bulk_locks_submissions_and_entities_before_writing(self):
        """Lock submissions and their target trees in PK order before inserting."""
        other = Entity.objects.create(
            entity_list=self.entity_list, json=self.entity.json
        )
        first = self._submit(self.entity.uuid)
        second = self._submit(other.uuid)
        request = self.factory.post("/", [second, first], format="json")
        with CaptureQueriesContext(connection) as queries:
            response = self._review(request)

        self.assertEqual(response.status_code, 201)
        statements = [q["sql"] for q in queries]
        insert = next(i for i, sql in enumerate(statements) if sql.startswith("INSERT"))
        before = statements[:insert]
        positions = {}
        for model in (Instance, Entity):
            table = model._meta.db_table
            locks = [
                i for i, sql in enumerate(before)
                if f'FROM "{table}"' in sql and "FOR UPDATE" in sql
            ]
            self.assertEqual(len(locks), 1)
            positions[model] = locks[0]
            sql = before[locks[0]]
            if "ORDER BY 1 ASC" in sql:
                self.assertTrue(sql.startswith(f'SELECT "{table}"."id"'), sql)
            else:
                self.assertIn(f'ORDER BY "{table}"."id" ASC', sql)
        self.assertLess(positions[Instance], positions[Entity])
        between = before[positions[Instance] + 1 : positions[Entity]]
        self.assertIn("pg_advisory_xact_lock(", " ".join(between))

    def test_large_bulk_approval_locks_list_once(self):
        """A large batch takes one list lock and no per-review savepoints."""
        data = [self._submit(self.entity.uuid)]
        for _ in range(MAX_ENTITY_LOCKS):
            tree = Entity.objects.create(
                entity_list=self.entity_list, json=self.entity.json
            )
            data.append(self._submit(tree.uuid))

        with CaptureQueriesContext(connection) as queries:
            response = self._review(self.factory.post("/", data, format="json"))

        self.assertEqual(response.status_code, 201)
        self._assert_list_lock_only(queries)
        self.assertEqual(sum(q["sql"].startswith("SAVEPOINT ") for q in queries), 0)
        self.assertEqual(self.entity_list.entities.filter(version=2).count(), len(data))
        self.assertCountEqual(
            EntityHistory.objects.filter(version=2).values_list(
                "instance_id", flat=True
            ),
            [item["instance"] for item in data],
        )

    def test_concurrent_bulk_approvals_in_reverse_entity_order(self):
        """Two batches updating the same trees in opposite orders both succeed."""
        a = self.entity
        b = Entity.objects.create(entity_list=self.entity_list, json=a.json)
        first = [self._submit(a.uuid), self._submit(b.uuid)]
        second = [self._submit(b.uuid), self._submit(a.uuid)]

        def approve_second():
            return self._review(self.factory.post("/", second, format="json"))

        self._race_batch(first, approve_second, "logger_entity")
        approvals = SubmissionReview.objects.filter(status=SubmissionReview.APPROVED)
        self.assertCountEqual(
            approvals.values_list("instance_id", flat=True),
            [item["instance"] for item in first + second],
        )
        for tree, items in ((a, (first[0], second[1])), (b, (first[1], second[0]))):
            tree.refresh_from_db()
            self.assertEqual(tree.json["circumference_cm"], 400)
            self.assertEqual(tree.version, 3)
            self.assertEqual(
                list(tree.history.order_by("pk").values_list("instance_id", "version")),
                [(items[0]["instance"], 2), (items[1]["instance"], 3)],
            )
        self.assertCountEqual(
            [call.kwargs["instance_id"] for call in self.send_message.call_args_list],
            [[item["instance"] for item in batch] for batch in (first, second)],
        )

    def test_registration_reactivated_during_bulk_approval(self):
        """Reactivating the earlier list must not reverse the batch lock order."""
        md = """
        | survey   |
        | | type                            | name          | label | save_to          |
        | | select_one_from_file shrubs.csv | tree          | Shrub |                  |
        | | integer                         | circumference | Width | circumference_cm |
        | settings | form_title                      | form_id       | version |
        |          | Shrubs update                   | shrubs_update | 2024050801 |
        | entities | list_name                       | entity_id     |
        |          | shrubs                          | ${tree}       |
        """
        shrubs = EntityList.objects.create(project=self.project, name="shrubs")
        shrub = Entity.objects.create(entity_list=shrubs, json=self.entity.json)
        form = self._publish_markdown(
            md, self.user, self.project, id_string="shrubs_update"
        )
        form = XForm.objects.get(pk=form.pk)
        MetaData.submission_review(form, "true")
        earlier, later = sorted(
            [(self.entity, self.xform), (shrub, form)],
            key=lambda row: _advisory_lock_key(f"entity_list:{row[0].entity_list_id}"),
        )

        def item(entity, xform):
            xml = (
                f'<data id="{xform.id_string}" version="2024050801">'
                f"<tree>{entity.uuid}</tree><circumference>400</circumference>"
                f"<meta><instanceID>uuid:{get_uuid(hex_only=False)}</instanceID>"
                f'<entity dataset="{entity.entity_list.name}" id="{entity.uuid}" '
                'update="1"/></meta></data>'
            )
            with self._pending_entities():
                instance = Instance.objects.create(user=self.user, xform=xform, xml=xml)
            return {"instance": instance.pk, "status": "1", "note": "OK"}

        first = [item(*later), item(*earlier)]
        second = [item(*earlier), item(*later)]
        registration = RegistrationForm.objects.get(xform=earlier[1])
        registration.is_active = False
        registration.save()

        def reactivate_and_approve():
            registration.is_active = True
            registration.save()
            return self._review(self.factory.post("/", second, format="json"))

        self._race_batch(first, reactivate_and_approve, "logger_entity")
        ids = [entry["instance"] for entry in first + second]
        self.assertCountEqual(
            SubmissionReview.objects.filter(status="1").values_list(
                "instance_id", flat=True
            ),
            ids,
        )
        self.assertCountEqual(
            EntityHistory.objects.values_list("instance_id", flat=True), ids
        )
        self.assertEqual(self.send_message.call_count, 2)

    def _race_batch(self, batch, submit, pause_table):
        """Resume the batch only once PostgreSQL sees the other writer waiting."""
        start = Event()
        writer_pid = []

        def writer():
            try:
                with connection.cursor() as cursor:
                    cursor.execute("SELECT pg_backend_pid()")
                    writer_pid.append(cursor.fetchone()[0])
                self.assertTrue(start.wait(10))
                return submit().status_code
            finally:
                connection.close()

        def synchronize(execute, sql, params, many, context):
            result = execute(sql, params, many, context)
            if not start.is_set() and sql.startswith(f'UPDATE "{pause_table}"'):
                start.set()
                deadline = monotonic() + 10
                with connection.cursor() as cursor:
                    while monotonic() < deadline:
                        if writer_pid:
                            cursor.execute(
                                "SELECT pg_backend_pid() = ANY(pg_blocking_pids(%s))",
                                writer_pid,
                            )
                            if cursor.fetchone()[0]:
                                break
                        sleep(0.01)
                    else:
                        self.fail("The competing writer never waited on this batch")
            return result

        request = self.factory.post("/", batch, format="json")
        with ThreadPoolExecutor(max_workers=1) as pool:
            other = pool.submit(writer)
            with connection.execute_wrapper(synchronize):
                response = self._review(request)
            self.assertTrue(start.is_set())
            self.assertEqual(other.result(timeout=15), 201)
        self.assertEqual(response.status_code, 201)

    def _check_competing_writer(self, *, create, review):
        """Race a bulk approval with an ordinary submission or a single approval."""
        md = """
        | survey   |
        |          | type         | name         | label        | save_to      |
        |          | begin_repeat | tree         | Tree         |              |
        |          | barcode      | tree_id      | Tree ID      |              |
        |          | text         | year_planted | Year planted | year_planted |
        |          | end_repeat   |              |              |              |
        | settings |              |              |              |              |
        |          | form_title   | form_id      | version      |              |
        |          | Tree repeats | tree_repeats | 202607241130 |              |
        | entities |              |              |              |              |
        |          | list_name    | label        |              |              |
        |          | trees        | ${tree_id}   |              |              |
        """
        form = self._publish_markdown(
            md, self.user, self.project, id_string="tree_repeats"
        )
        form = XForm.objects.get(pk=form.pk)
        if review:
            MetaData.submission_review(form, "true")

        def approval(xform, xml):
            with self._pending_entities():
                instance = Instance.objects.create(user=self.user, xform=xform, xml=xml)
            return {"instance": instance.pk, "status": "1", "note": "OK"}

        if create:
            # The batch holds the list when the single writer inserts a new UUID.
            target = get_uuid(hex_only=False)
            registration = self._publish_registration_form(self.user, self.project)
            MetaData.submission_review(registration, "true")
            xml = (
                '<data id="trees_registration" version="2022110901">'
                '<species>mora</species><circumference>45</circumference>'
                f'<meta><instanceID>uuid:{get_uuid(hex_only=False)}</instanceID>'
                f'<entity dataset="trees" id="{target}" create="1">'
                '<label>45cm mora</label></entity></meta></data>'
            )
            batch = [self._submit(self.entity.uuid), approval(registration, xml)]
            ids = [target]
            pause_table = "logger_entitylist"
        else:
            # The batch holds B and C when the single writer updates A then B.
            b, c = [
                Entity.objects.create(
                    entity_list=self.entity_list, json=self.entity.json
                )
                for _ in range(2)
            ]
            batch = [self._submit(c.uuid), self._submit(b.uuid)]
            ids = [self.entity.uuid, b.uuid]
            pause_table = "logger_entity"

        operation = "create" if create else "update"
        nodes = "".join(
            f"<tree><tree_id>{pk}</tree_id><year_planted>2016</year_planted>"
            f'<meta><entity dataset="trees" id="{pk}" {operation}="1">'
            f"<label>{pk}</label></entity></meta></tree>"
            for pk in ids
        )
        instance_uuid = get_uuid(hex_only=False)
        xml = (
            f'<data id="tree_repeats" version="202607241130">{nodes}'
            f"<meta><instanceID>uuid:{instance_uuid}</instanceID></meta></data>"
        )
        if review:
            item = approval(form, xml)

        def submit():
            if review:
                return self._review(self.factory.post("/", item, format="json"))
            request = self.factory.post(
                f"/enketo/{form.pk}/submission",
                {
                    "xml_submission_file": SimpleUploadedFile(
                        "submission.xml", xml.encode()
                    )
                },
                HTTP_AUTHORIZATION=f"Token {self.user.auth_token}",
            )
            view = XFormSubmissionViewSet.as_view({"post": "create"})
            return view(request, xform_pk=form.pk)

        self.assertFalse(EntityHistory.objects.exists())
        self._race_batch(batch, submit, pause_table)
        single = form.instances.get(uuid=instance_uuid)
        first, second = [entry["instance"] for entry in batch]
        expected = [first, second, single.pk] if review else [first, second]
        approved = SubmissionReview.objects.filter(status=SubmissionReview.APPROVED)
        reviewed = Instance.objects.filter(has_a_review=True)
        self.assertCountEqual(approved.values_list("instance_id", flat=True), expected)
        self.assertCountEqual(reviewed.values_list("pk", flat=True), expected)
        self.assertCountEqual(
            Note.objects.values_list("instance_id", flat=True), expected
        )
        self.assertEqual(self.send_message.call_count, 2 if review else 1)
        self.entity.refresh_from_db()
        if create:
            tree = self.entity_list.entities.get(uuid=target)
            self.assertEqual(tree.json["circumference_cm"], 45)
            self.assertEqual(tree.history.get().instance_id, second)
            self.assertEqual(self.entity.json["circumference_cm"], 400)
            self.assertEqual(self.entity.history.get().instance_id, first)
        else:
            b.refresh_from_db()
            c.refresh_from_db()
            self.assertEqual(self.entity.json["year_planted"], "2016")
            self.assertEqual(self.entity.history.get().instance_id, single.pk)
            self.assertEqual(b.json["year_planted"], "2016")
            self.assertEqual(b.json["circumference_cm"], 400)
            self.assertCountEqual(
                b.history.values_list("instance_id", flat=True), [second, single.pk]
            )
            self.assertEqual(c.json["circumference_cm"], 400)
            self.assertEqual(c.history.get().instance_id, first)

    def test_bulk_with_repeat_approval(self):
        """A batch and a single approval updating the same tree both succeed."""
        self._check_competing_writer(create=False, review=True)

    def test_bulk_with_repeat_submission(self):
        """A batch and a submission updating the same tree both succeed."""
        self._check_competing_writer(create=False, review=False)

    def test_bulk_with_create_approval(self):
        """A batch and a single approval both succeed and create the tree once."""
        self._check_competing_writer(create=True, review=True)

    def test_bulk_with_create_submission(self):
        """A batch and a submission both succeed and create the tree once."""
        self._check_competing_writer(create=True, review=False)

    def test_invalid_pending_approval(self):
        """PUT and PATCH preserve the original pending review and note."""
        data = self._submit("12345")
        note = Note.objects.create(instance_id=data["instance"], note="Pending")
        review = SubmissionReview.objects.create(
            instance_id=data["instance"], note=note
        )
        self.user.is_superuser = True  # PUT requires object permissions.
        for method in (self.factory.patch, self.factory.put):
            with self.subTest(method=method.__name__):
                request = method("/", data, format="json")
                self._assert_failed_approval(request, pk=review.pk)

    def test_absent_and_empty_entity_ids_are_skipped(self):
        """Omitted and empty IDs keep approval order and skip entity updates."""
        omitted = self._submit(None)
        empty = self._submit("")
        data = [empty, omitted]
        entities = list(Entity.objects.order_by("pk").values())
        request = self.factory.post("/", data, format="json")
        response = self._review(request)
        self.assertEqual(response.status_code, 201)
        self.assertEqual(
            [item["instance"] for item in response.data],
            [empty["instance"], omitted["instance"]],
        )
        approvals = SubmissionReview.objects.filter(status=SubmissionReview.APPROVED)
        self.assertEqual(approvals.count(), 2)
        self.assertEqual(list(Entity.objects.order_by("pk").values()), entities)
        self.assertFalse(self.entity.history.exists())

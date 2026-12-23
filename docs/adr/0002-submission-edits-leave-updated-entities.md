# 0002: Editing a submission doesn't change entities it already created or updated

- Status: Accepted
- Recorded date: 2026-12-16

## Context

A submission from a form with entity definitions can create an entity or update
one. Entities also change from other submissions, through the API and by CSV
import, so an entity's values often come from several sources over time.

A submission can be edited later, for example in Enketo. Each edit stores a new
version of the submission. Processing the new version applied all of its entity
values again, even when the edit changed only an unrelated answer. An edit to an
old submission could therefore overwrite newer values from any other source,
without anyone noticing.

ODK Collect does not update its local entities when a finalized submission is
edited.

## Decision

Once a submission has created or updated an entity, later versions of that
submission leave that entity alone. To correct the entity, update it directly
through the API.

A version still creates or updates entities that no earlier version of the
submission changed, for example an entity in a repeat row the edit adds.

## Alternatives

- **Apply every value again on each edit.** This was the behaviour before. It
  overwrites newer values from other sources.
- **Apply only the values the edit changed.** The edited version is compared with
  the version that last updated the entity, and only differences are applied.
  Reading an earlier version correctly has to handle repeat rows that update the
  same entity, questions renamed in a newer form version, form versions the
  current form builder no longer accepts, registrations that were turned off, and
  edits that remove an update and later restore it. Each case that is missed
  either overwrites newer values or drops an intended change, and review kept
  finding more of them.

## Consequences

Editing a submission no longer corrects an entity it already created or
updated. Someone has to update the entity through the API, which needs
permission to change the entity list, not only to edit submissions.

The server and Collect agree: neither applies a finalized submission's edits to
entities it already changed.

On forms with submission review, an entity is created or updated when the
submission is approved, from the version current at that time. Edits made before
approval are therefore still applied. Record
[0004](0004-submission-review-holds-back-only-creates.md) later limited this to
creates, and to updates of entities the submission hasn't changed yet.

## References

- [`docs/entities.rst`](../entities.rst), Update Entity
- [`onadata/libs/utils/entities_utils.py`](../../onadata/libs/utils/entities_utils.py),
  `create_or_update_entity_from_instance`
- [`onadata/apps/logger/tests/models/test_instance.py`](../../onadata/apps/logger/tests/models/test_instance.py),
  `test_instance_edit_does_not_update_entity_again` and
  `test_instance_edit_updates_entity_not_updated_before`

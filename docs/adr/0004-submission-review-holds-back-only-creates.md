# 0004: Submission review holds back entity creates, but not updates

- Status: Accepted
- Recorded date: 2026-12-23

## Context

On a form with submission review turned on, a submission used to create or
update entities only once it was approved.

ODK Collect can work with entities offline. On a list that needs approval, it
doesn't create entities on the device, but it applies updates to its local copy
straight away and raises the local version. If the server holds the update back,
the device is ahead of the server. If the submission is then rejected, the
device keeps its own values until another update overtakes them.

## Decision

Submission review holds back only creates. A submission updates existing
entities when it is received, whatever its review status. Rejecting it later
doesn't undo the update.

## Alternatives

- **Hold back updates too.** This was the behaviour before. Devices and the
  server disagree while an update waits, and stay that way if it is rejected.
- **Undo the update when the submission is rejected.** Other updates may have
  been applied since, and devices may already have downloaded the new values.
- **Apply all waiting updates at deploy.** They could overwrite newer values with
  old ones.

## Consequences

Reviewers can no longer stop a wrong update before it reaches the entity.
Someone has to correct the entity through the API.

Updates that were waiting for approval when this took effect still apply if
their submission is approved, edited or saved again in full. An update applied
this late can overwrite newer values, the same risk that ruled out applying them
all at deploy. Here it is limited to submissions that someone acts on.

Record [0002](0002-submission-edits-leave-updated-entities.md) says that with
review on, edits made before approval are still applied. That now holds only
for creates, and for updates to entities the submission hasn't changed yet.

## References

- [`docs/entities.rst`](../entities.rst), Update Entity
- [`docs/submission_review.rst`](../submission_review.rst)
- [`onadata/apps/logger/models/instance.py`](../../onadata/apps/logger/models/instance.py),
  `create_or_update_entity`
- [`onadata/apps/logger/tests/models/test_instance.py`](../../onadata/apps/logger/tests/models/test_instance.py),
  `test_submission_review_enabled_entity_update`

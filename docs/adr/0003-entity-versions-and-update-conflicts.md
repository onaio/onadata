# 0003: Entities have versions, and only API updates can be refused for a stale version

- Status: Accepted
- Recorded date: 2026-12-16

## Context

An entity changes from several sources: submissions that create or update it,
the API, CSV import and deletes. Until now each write loaded the entity, changed
its own copy and saved the whole row. Two writes at the same time could drop
one of the changes, and a write that loaded the entity just before a delete
could undo the delete.

ODK Collect can now work with entities offline. A device keeps a local copy of
each entity list, edits entities without a connection and sends the edits later
as submissions. For that, every entity needs a version that the server and the
device agree on. The ODK entities spec carries it in the `__version` column of
the entity list CSV, and a submission states the version its update was based
on.

The spec also says an entity's `id` is a version 4 UUID and can't change. Collect
skips entities with any other kind of id. The API accepted any UUID and let an
update change it.

## Decision

1. Every entity has an integer version. A create is version 1, and every applied
   update adds 1, even if no value changes. Each history entry records the
   version it produced. A delete does not change the version.
2. Updates to the same entity are applied one at a time. Each update works on the
   entity as it is stored at that moment. Concurrent updates to different
   properties all survive, and an update never undoes a delete.
3. A submission is never refused because its update is based on an older version.
   It is applied, and the last write wins. Detecting such conflicts and recording
   them is a separate step.
4. An API update may send `baseVersion`, the version it was based on. If the
   entity has moved on since then, the update is refused with 409 and the
   current entity. Without `baseVersion`, the last write wins.
5. An entity's id is a version 4 UUID and never changes. The API and CSV import
   refuse any other kind of new id, and an update can't change it. Existing ids
   that are not version 4 are left as they are.
6. The entity list CSV includes `__version`.

## Alternatives

- **Count history entries instead of storing the version.** The version is needed
  for every entity in each CSV export, and counting is slow on large lists.
- **Add 1 only when a value changes.** Every write path would have to compare
  values, and conflict detection would have to reason about updates that didn't
  count.
- **Refuse submissions based on an older version.** The device is often offline
  and can't fix the submission. Refusing it loses field work.
- **Require `baseVersion` on every API update.** This breaks existing API
  clients and CSV import updates.
- **Keep allowing id changes.** A device treats a renamed entity as a new one and
  keeps the old one forever, and the spec forbids it.

## Consequences

Every write path has to go through the same locked update. A new path that saves
an entity directly brings back lost updates.

A submission based on an older version still overwrites newer values until
conflicts are detected. Detection records the conflict, but doesn't change what
is applied.

API clients that changed entity ids get an error instead. Entities with ids that
are not version 4 UUIDs can't be used offline.

Stored entity list exports from before this change have no `__version` and must
be regenerated after rollout.

## References

- [`docs/entities.rst`](../entities.rst)
- [`onadata/apps/logger/models/entity.py`](../../onadata/apps/logger/models/entity.py),
  `Entity` and `EntityHistory`
- [`onadata/libs/utils/entities_utils.py`](../../onadata/libs/utils/entities_utils.py),
  `create_or_update_entity_from_instance`
- [`onadata/libs/serializers/entity_serializer.py`](../../onadata/libs/serializers/entity_serializer.py),
  `EntitySerializer`

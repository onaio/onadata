# 0003: Entities have versions, and the server refuses only API updates for a stale version

- Status: Accepted
- Recorded date: 2026-12-16
- Built so far: decisions 1 to 3. Decisions 4 to 6 are planned. Until they
  ship, the API still lets an update change an entity's id, and no response or
  entity list CSV shows the version.

## Context

An entity changes from several sources: submissions that create or update it,
the API, CSV import and deletes. Until now each write loaded the entity, changed
its own copy and saved the whole row. Two writes at the same time could drop
one of the changes, and a write that loaded the entity just before a delete
could undo the delete.

ODK Collect can now work with entities offline. A device keeps a local copy of
each entity list, edits entities without a connection and sends the edits later
as submissions. For that, every entity needs a version that the server and the
device agree on. The ODK entities spec puts it in the `__version` column of
the entity list CSV, and a submission states the version its update was based
on.

The spec also says an entity's `id` is a version 4 UUID. Collect doesn't apply
offline creates or updates to entities whose id is not a version 4 UUID. The API
accepts any UUID and lets an update change it.

## Decision

1. Every entity has an integer version. A create is version 1, and every applied
   update adds 1, even if no value changes. Each history entry records the
   version it produced. A delete does not change the version.
2. The server applies updates to the same entity one at a time. Each update
   works on the entity as stored at that moment. Concurrent updates to different
   properties keep all their changes, and an update never undoes a delete.
3. The server never refuses a submission because its update is based on an
   older version. It applies the update, and the last write wins. Detecting and
   recording such conflicts is a separate step.
4. An API update may send `baseVersion`, the version it was based on. If the
   entity's version has changed since then, the server refuses the update with
   409 and returns the current entity. Without `baseVersion`, the last write
   wins.
5. An entity's id is a version 4 UUID and never changes. The API and CSV import
   refuse any other kind of new id, and an update can't change it. Existing ids
   that are not version 4 stay as they are.
6. The entity list CSV includes `__version`.

## Alternatives

- **Count history entries instead of storing the version.** Each CSV export
  needs the version of every entity, and counting is slow on large lists.
- **Add 1 only when a value changes.** Every write path would have to compare
  values, and conflict detection would have to allow for updates that didn't
  count.
- **Refuse submissions based on an older version.** The device is often offline
  and can't fix the submission. Refusing it loses field work.
- **Require `baseVersion` on every API update.** This breaks existing API
  clients and CSV import updates.
- **Keep allowing id changes.** A device treats a renamed entity as a new one,
  and the offline updates it holds for the old id are lost.

## Consequences

Every write path has to go through the same locked update. A new path that saves
an entity directly can lose updates again.

Until conflict detection exists, a submission based on an older version still
overwrites newer values. Detection will only record the conflict. It won't
change which values the server applies.

Once decision 5 ships, API clients that change entity ids get an error instead.
Collect can't use an entity offline if its id is not a version 4 UUID.

A migration sets the versions of existing entities from their history. An
entity updated by a server still on older code during the deploy, or after a
rollback to it, gets a history entry without a new version. Its version stays
lower than its count of updates but keeps rising from then on, and its history
can repeat a version number.

## References

- [`docs/entities.rst`](../entities.rst)
- [`onadata/apps/logger/models/entity.py`](../../onadata/apps/logger/models/entity.py),
  `Entity` and `EntityHistory`
- [`onadata/libs/utils/entities_utils.py`](../../onadata/libs/utils/entities_utils.py),
  `create_or_update_entity_from_instance`
- [`onadata/libs/serializers/entity_serializer.py`](../../onadata/libs/serializers/entity_serializer.py),
  `EntitySerializer`

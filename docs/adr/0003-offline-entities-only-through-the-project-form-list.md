# 0003: Offline entities are served only through the project form list

- Status: Accepted
- Decided date: 2026-12-02
- Recorded date: 2026-12-16

## Context

ODK Collect can create and update entities on the device while offline. It does
so for an entity list that a form's manifest marks with `type="entityList"`.
Other CSV files are ordinary media: the form can read them, but the device
doesn't create or update entities in them.

Collect names each local entity list after its file, without the `.csv`
extension, and keeps one set of lists per Collect project. Two lists with the
same name in one Collect project are stored as one list.

In onadata an entity list's name is unique only within its project, and a form
refers to the list by that name. onadata serves form lists at several levels:
for an account, for a project and for a single form. An account's form list can
contain forms from several projects whose entity lists share a name, such as
`trees`. A device using that form list would merge them into one local list.

Offline entities are not served yet. This records the scope they will take.

## Decision

Only the project form list, `projects/<pk>/formList`, offers entity lists for
offline use. Its manifests mark an entity list with `type="entityList"` and give
its integrity URL, but only for lists in the form's own project.

Every other form list, and every list from another project, keeps serving entity
lists as ordinary CSV media.

To work with entities offline, a device needs a Collect project whose server URL
is `https://<host>/projects/<pk>`.

## Alternatives

- **Offline entity lists in every form list.** Lists from different projects
  with the same name would be merged on the device, so entities could be updated
  in the wrong list.
- **Entity list names unique per account.** Existing projects already reuse
  names, and forms refer to lists by name, so this would break published forms.
- **Serve each list under a file name that includes its project.** A form looks
  up the list by its name, so a renamed file no longer matches what the form asks
  for.

## Consequences

Devices set up with an account-level server URL keep working, but their entity
lists stay read-only. Moving to offline entities means setting up a Collect
project per onadata project.

The project form list needs its own manifest, separate from the other form lists,
and its own cache key. A change to a form's media clears both.

A form that uses an entity list from another project gets that list as read-only
media, even through the project form list.

## References

- [`docs/formlist.rst`](../formlist.rst)
- [`onadata/apps/main/urls.py`](../../onadata/apps/main/urls.py), the `formList`
  and `xformsManifest` routes

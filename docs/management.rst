Management Commands
===================

The following custom Django management commands are available:

Regenerate submission JSON
--------------------------

Regenerates the JSON for all submissions of a form.

This is useful in the case where the JSON was saved incorrectly due to some bug when parsing the XML or when saving metadata.

The form is identified by its ID.

.. code-block:: bash

    python manage.py regenerate_submission_json form_id1 form_id2


Restore soft deleted form
-------------------------

Restores a soft deleted form. The form is identified by its ID.

.. code-block:: bash

    python manage.py restore_form form_id

You can also restore a form in Django admin interface:

1. **Navigate to XForms**: Go to the XForm section in the Django admin interface.

2. **Select Forms**: Select the soft-deleted forms you want to restore.

3. **Run Action**: Choose the "Restore selected soft-deleted forms" action from the dropdown menu and click "Go".


Restore soft deleted EntityList
-------------------------------

Restores a soft deleted EntityList. The EntityList is identified by its ID or
by the ID of a registration form (XForm) that creates entities in it.

.. code-block:: bash

    python manage.py restore_entity_list entity_list_id

.. code-block:: bash

    python manage.py restore_entity_list --contributor xform_id


Refresh EntityList exports
--------------------------

Marks every EntityList as updated now. The server generates a new CSV for each
EntityList at its next download, and devices download the new CSV.

Run the command once after a release that changes the columns of the EntityList
CSV. Wait until all web servers and Celery workers are on the new version,
because one on the previous version can still store a CSV with the old columns.

Run it when traffic is low, because every device downloads all of its
EntityLists again.

The server caches form manifests for up to 10 minutes. After that, a device gets
the new CSV the next time it updates its forms.

.. code-block:: bash

    python manage.py refresh_entity_list_exports


Recover deleted attachments
---------------------------

Restores soft deleted attachments that a form's submissions still refer to.

For each file a submission refers to that has no attachment present, the most
recently deleted attachment with that file name is restored. Files that already
have an attachment present are left as they are, and attachments of deleted
submissions are not restored.

Usage
^^^^^

.. code-block:: bash

    python manage.py recover_deleted_attachments --form <id> [--name <file_name>]

Options
^^^^^^^

- ``--form``: Integer ID of the form whose submissions to recover attachments for. Required.
- ``--name``: Only recover attachments with this file name.

Examples
^^^^^^^^

Recover all missing attachments of a form:

.. code-block:: bash

    python manage.py recover_deleted_attachments --form 123

Recover only the audit logs of a form:

.. code-block:: bash

    python manage.py recover_deleted_attachments --form 123 --name audit.csv


Soft delete user
----------------

Softs deletes a user. The user is identified by their username and email

.. code-block:: bash

    python manage.py delete_users --user_details username1:email username2:email


Import Entities
---------------

Imports entities from a CSV file into an EntityList.

Usage
^^^^^

.. code-block:: bash

    python manage.py import_entities --entity-list <id> [--created-by <username>] [--dry-run] [--label-column <column_name>] [--uuid-column <column_name>] /path/to/entities.csv

Options
^^^^^^^

- ``--entity-list``: Integer ID of the target EntityList (dataset). Required.
- ``--created-by``: Optional username to attribute creation in Entity history. If omitted, history is attributed to no user.
- ``--dry-run``: Validate and report without creating Entities.
- ``--label-column``: Column name to use as Entity label (default: 'label').
- ``--uuid-column``: Column name to use as Entity UUID (default: 'uuid').

CSV format
^^^^^^^^^^

- A required column for the Entity label. By default, this should be named ``label``, but you can specify a different column name using ``--label-column``.
- An optional column for the Entity UUID. By default, this should be named ``uuid``, but you can specify a different column name using ``--uuid-column``. If provided, it must be unique per Entity within the EntityList, and a new Entity's uuid must be a version 4 UUID. If an Entity with the same uuid already exists, it will be updated instead of creating a new one.
- All other columns are treated as dataset properties and must be defined by forms that create the EntityList (see ``EntityList.properties``). Unknown property columns are silently ignored.
- Empty property values are ignored (not saved).

Example CSV:

.. code-block:: csv

    label,species,circumference_cm,uuid
    300cm purpleheart,purpleheart,300,dbee4c32-a922-451c-9df7-42f40bf78f48
    200cm mora,mora,200,

Examples
^^^^^^^^

Validate only (no writes):

.. code-block:: bash

    python manage.py import_entities --entity-list 123 --dry-run ./trees.csv

Create entities using custom column names:

.. code-block:: bash

    python manage.py import_entities --entity-list 123 --label-column tree_name --uuid-column entity_id ./trees.csv

Notes
^^^^^

- If the specified label column is missing, the command fails with an error.
- Unknown property columns are silently ignored (not saved to entities).
- If an Entity with the same uuid already exists, it will be updated instead of creating a new one.
- Errors are reported with row numbers; when any row fails, the command exits with a non-zero status.

"""Tasks for form media storage."""

import gzip
import logging
import shutil
from copy import copy
from datetime import timedelta
from itertools import islice
from tempfile import SpooledTemporaryFile

from django.conf import settings
from django.core.files import File
from django.core.files.storage import FileSystemStorage, default_storage
from django.db import DatabaseError, router
from django.utils import timezone

from botocore.exceptions import BotoCoreError, ClientError

try:
    from azure.core.exceptions import AzureError
except ImportError:
    AZURE_RETRY_ERRORS = ()
else:
    AZURE_RETRY_ERRORS = (AzureError,)

from onadata.apps.main.models.meta_data import (
    FORM_MEDIA_GZIP_URL_TTL,
    FormMediaGzipCleanup,
    MetaData,
)
from onadata.celeryapp import app

logger = logging.getLogger(__name__)
CLEANUP_BATCH_SIZE = 100
RETRY_ERRORS = (DatabaseError, OSError, BotoCoreError, ClientError, *AZURE_RETRY_ERRORS)


def _save_gzip_companion(storage, name, content):
    """Apply encoding metadata to this upload only."""
    # pylint: disable=import-outside-toplevel
    try:
        from storages.backends.s3 import S3Storage  # noqa: PLC0415
    except ImportError:
        S3Storage = ()  # pylint: disable=invalid-name

    try:
        from storages.backends.azure_storage import AzureStorage  # noqa: PLC0415
    except ImportError:
        AzureStorage = ()  # pylint: disable=invalid-name

    if isinstance(storage, S3Storage):
        headers = {"ContentType": "text/csv", "ContentEncoding": "gzip"}
    elif isinstance(storage, AzureStorage):
        headers = {"content_type": "text/csv", "content_encoding": "gzip"}
    else:
        return storage.save(name, content)

    companion_storage = copy(storage)
    companion_storage.get_object_parameters = lambda key: {
        **storage.get_object_parameters(key),
        **headers,
    }
    return companion_storage.save(name, content)


@app.task(
    ignore_result=True,
    autoretry_for=RETRY_ERRORS,
    max_retries=5,
    retry_backoff=True,
    retry_backoff_max=5,
)
def store_form_csv_gzip_async(metadata_id, name, using):
    """Publish a gzip companion for the current cloud CSV."""
    records = MetaData.objects.using(using)
    current = records.filter(pk=metadata_id, data_file=name)
    metadata = current.select_related("content_type").first()
    if metadata is None or not metadata.is_uploaded_form_csv:
        return
    storage = metadata.data_file.storage
    companion = f"{name}.gz"
    if isinstance(storage, FileSystemStorage) or storage.exists(companion):
        return

    with storage.open(name, "rb") as source, SpooledTemporaryFile(
        max_size=settings.FILE_UPLOAD_MAX_MEMORY_SIZE
    ) as output:
        with gzip.GzipFile(filename="", fileobj=output, mode="wb", mtime=0) as encoded:
            shutil.copyfileobj(source, encoded)
        output.seek(0)
        saved_name = _save_gzip_companion(storage, companion, File(output))
    if saved_name != companion:
        storage.delete(saved_name)
    elif not current.exists():
        pending = FormMediaGzipCleanup.objects.using(using)
        if (
            pending.filter(original_path=name).exists()
            or records.filter(pk=metadata_id).exists()
        ):
            pending.get_or_create(original_path=name)
        else:
            storage.delete(saved_name)


@app.task(ignore_result=True)
def delete_superseded_form_media_gzip_async():
    """Keep superseded gzip copies until their signed URLs have expired."""
    if isinstance(default_storage, FileSystemStorage):
        return

    using = router.db_for_write(FormMediaGzipCleanup)
    jobs = FormMediaGzipCleanup.objects.using(using)
    pending = jobs.filter(delete_after__isnull=True)
    pending_ids = pending.values_list("pk", flat=True).iterator()
    while pending_batch := list(islice(pending_ids, CLEANUP_BATCH_SIZE)):
        # Set the deadline after observing these committed jobs.
        pending.filter(pk__in=pending_batch).update(
            delete_after=timezone.now() + timedelta(seconds=FORM_MEDIA_GZIP_URL_TTL)
        )

    due = jobs.filter(delete_after__lte=timezone.now()).iterator()
    while due_batch := list(islice(due, CLEANUP_BATCH_SIZE)):
        referenced = set(
            MetaData.objects.using(using)
            .filter(data_file__in=[job.original_path for job in due_batch])
            .values_list("data_file", flat=True)
        )
        for job in due_batch:
            if job.original_path not in referenced:
                try:
                    default_storage.delete(f"{job.original_path}.gz")
                except Exception:  # pylint: disable=broad-exception-caught
                    logger.exception(
                        "Could not remove a superseded form media gzip copy."
                    )
                    continue
            job.delete(using=using)

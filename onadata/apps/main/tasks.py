"""Tasks for form media storage."""

import logging
from datetime import timedelta

from django.core.files.storage import FileSystemStorage, default_storage
from django.db import router
from django.utils import timezone

from onadata.apps.main.models.meta_data import (
    FORM_MEDIA_GZIP_URL_TTL,
    FormMediaGzipCleanup,
    MetaData,
)
from onadata.celeryapp import app

logger = logging.getLogger(__name__)


@app.task(ignore_result=True)
def delete_superseded_form_media_gzip():
    """Keep superseded gzip copies until their signed URLs have expired."""
    if isinstance(default_storage, FileSystemStorage):
        return

    using = router.db_for_write(FormMediaGzipCleanup)
    jobs = FormMediaGzipCleanup.objects.using(using)
    pending = jobs.filter(delete_after__isnull=True)
    for job_id in pending.values_list("pk", flat=True).iterator():
        # Start the clock after observing the committed replacement.
        pending.filter(pk=job_id).update(
            delete_after=timezone.now() + timedelta(seconds=FORM_MEDIA_GZIP_URL_TTL)
        )

    for job in jobs.filter(delete_after__lte=timezone.now()).iterator():
        if (
            not MetaData.objects.using(using)
            .filter(data_file=job.original_path)
            .exists()
        ):
            try:
                default_storage.delete(f"{job.original_path}.gz")
            except Exception:  # pylint: disable=broad-exception-caught
                logger.exception("Could not remove a superseded form media gzip copy.")
                continue
        job.delete(using=using)

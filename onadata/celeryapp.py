# -*- coding: utf-8 -*-
"""
Celery module for onadata.
"""

import os

from celery import Celery

# set the default Django settings module for the 'celery' program.
os.environ.setdefault("DJANGO_SETTINGS_MODULE", "onadata.settings.common")

app = Celery(__name__)  # pylint: disable=invalid-name

# Using a string here means the worker will not have to
# pickle the object when using Windows.
app.config_from_object("django.conf:settings", namespace="CELERY")
app.autodiscover_tasks()
app.conf.broker_transport_options = {"visibility_timeout": 10}


@app.on_after_finalize.connect
def schedule_form_media_cleanup(sender, **_kwargs):
    """Add form media cleanup to the configured Celery Beat schedule."""
    sender.add_periodic_task(
        300,
        sender.signature("onadata.apps.main.tasks.delete_superseded_form_media_gzip"),
        name="delete-superseded-form-media-gzip",
    )


@app.task
def debug_task():
    """A test task"""
    print("Hello!")
    return True

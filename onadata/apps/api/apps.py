# -*- coding: utf-8 -*-
"""API app configuration."""

from importlib import import_module

from django.apps import AppConfig


class ApiConfig(AppConfig):
    name = "onadata.apps.api"

    def ready(self):
        # Imported for the ``@register`` side effect that wires up the app's
        # system checks.
        import_module("onadata.apps.api.checks")

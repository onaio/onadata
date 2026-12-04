"""The WSGI application. It does not load if a step-up check reports an error."""

from django.core.wsgi import get_wsgi_application


def _application():
    wsgi_application = get_wsgi_application()
    # The step-up package loads models, so import it after the setup.
    # pylint: disable=import-outside-toplevel
    from onadata.libs.stepup.checks import require_valid_step_up_settings

    require_valid_step_up_settings()
    return wsgi_application


application = _application()

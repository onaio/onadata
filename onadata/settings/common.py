# vim: set fileencoding=utf-8
"""
Base Django settings module.
"""

# this system uses structured settings as defined in
# http://www.slideshare.net/jacobian/the-best-and-worst-of-django
#
# this is the base settings.py -- which contains settings common to all
# implementations of ona: edit it at last resort
#
# local customizations should be done in several files each of which in turn
# imports this one.
# The local files should be used as the value for your DJANGO_SETTINGS_MODULE
# environment variable as needed.
import logging
import os
import socket
import sys
from importlib import reload

from django.core.exceptions import SuspiciousOperation
from django.utils.log import AdminEmailHandler

from celery.signals import after_setup_logger
from corsheaders.defaults import default_headers

# setting default encoding to utf-8
if sys.version[0] == "2":
    reload(sys)
    sys.setdefaultencoding("utf-8")

CURRENT_FILE = os.path.abspath(__file__)
PROJECT_ROOT = os.path.realpath(os.path.join(os.path.dirname(CURRENT_FILE), "../"))
PRINT_EXCEPTION = False

TEMPLATED_EMAIL_TEMPLATE_DIR = "templated_email/"

ADMINS = (
    # ('Your Name', 'your_email@example.com'),
)
MANAGERS = ADMINS


DEFAULT_FROM_EMAIL = "noreply@ona.io"
SHARE_PROJECT_SUBJECT = "{} Ona Project has been shared with you."
SHARE_ORG_SUBJECT = "{}, You have been added to {} organisation."
DEFAULT_SESSION_EXPIRY_TIME = 21600  # 6 hours
DEFAULT_TEMP_TOKEN_EXPIRY_TIME = 21600  # 6 hours

# Local time zone for this installation. Choices can be found here:
# http://en.wikipedia.org/wiki/List_of_tz_zones_by_name
# although not all choices may be available on all operating systems.
# On Unix systems, a value of None will cause Django to use the same
# timezone as the operating system.
# If running in a Windows environment this must be set to the same as your
# system time zone.
TIME_ZONE = "America/New_York"

# Language code for this installation. All choices can be found here:
# http://www.i18nguy.com/unicode/language-identifiers.html
LANGUAGE_CODE = "en-us"

LANGUAGES = (
    ("fr", "Français"),
    ("en", "English"),
    ("es", "Español"),
    ("it", "Italiano"),
    ("km", "ភាសាខ្មែរ"),
    ("ne", "नेपाली"),
    ("nl", "Nederlands"),
    ("zh", "中文"),
)

SITE_ID = 1

# If you set this to False, Django will make some optimizations so as not
# to load the internationalization machinery.
USE_I18N = True

# If you set this to False, Django will not format dates, numbers and
# calendars according to the current locale
USE_L10N = True

# URL that handles the media served from MEDIA_ROOT. Make sure to use a
# trailing slash.
# Examples: "http://media.lawrence.com/media/", "http://example.com/media/"
MEDIA_URL = "http://localhost:8000/media/"

# Absolute path to the directory static files should be collected to.
# Don't put anything in this directory yourself; store your static files
# in apps' "static/" subdirectories and in STATICFILES_DIRS.
# Example: "/home/media/media.lawrence.com/static/"
STATIC_ROOT = os.path.join(PROJECT_ROOT, "static")

# URL prefix for static files.
# Example: "http://media.lawrence.com/static/"
STATIC_URL = "/static/"

# Enketo URL
ENKETO_PROTOCOL = "https"
ENKETO_URL = "https://enketo.ona.io/"
ENKETO_API_ALL_SURVEY_LINKS_PATH = "/api_v2/survey/all"
ENKETO_API_INSTANCE_PATH = "/api_v2/instance"
ENKETO_API_TOKEN = ""
# Seconds to wait for a response on requests to the Enketo API
ENKETO_API_REQUEST_TIMEOUT = 20
ENKETO_API_INSTANCE_IFRAME_URL = ENKETO_URL + "api_v2/instance/iframe"
ENKETO_API_SALT = "secretsalt"
VERIFY_SSL = True
ENKETO_AUTH_COOKIE = "__enketo"
ENKETO_META_UID_COOKIE = "__enketo_meta_uid"
ENKETO_META_USERNAME_COOKIE = "__enketo_meta_username"

# Cookie security — all cookies issued by the app (session, CSRF, Enketo)
# get Secure/HttpOnly/SameSite by default. Set DJANGO_*_SECURE=false in
# local dev if you need to test over plain HTTP.
SESSION_COOKIE_SECURE = (
    os.environ.get("DJANGO_SESSION_COOKIE_SECURE", "true").lower() == "true"
)
SESSION_COOKIE_HTTPONLY = True
SESSION_COOKIE_SAMESITE = os.environ.get("DJANGO_SESSION_COOKIE_SAMESITE", "Lax")
CSRF_COOKIE_SECURE = (
    os.environ.get("DJANGO_CSRF_COOKIE_SECURE", "true").lower() == "true"
)
CSRF_COOKIE_SAMESITE = os.environ.get("DJANGO_CSRF_COOKIE_SAMESITE", "Lax")
# CSRF_COOKIE_HTTPONLY is left at Django's default (False) because the
# JS client reads the CSRF token from the cookie to set the X-CSRFToken
# header on AJAX requests.
# Send a failed login POST back to a fresh login (new token) instead of the
# dead-end 403 page, so a stale/rotated CSRF token lets the user just retry.
CSRF_FAILURE_VIEW = "onadata.libs.csrf_failure.csrf_failure"

# Login URLs
# Covers the OIDC path too: django-oauth-toolkit's authorize view redirects
# here. /accounts/login/ is a redirect to it.
LOGIN_URL = "two_factor:login"

# Whether accounts may set up a second factor here. Gates enrolment, not
# enforcement: a factor already enrolled is still challenged, because ceasing
# to ask would silently weaken the accounts that opted in.
ENABLE_TWO_FACTOR = False

# Setting an age is what offers the user a "don't ask again on this device"
# choice at all; unset it to ask on every login. The library ships that field
# pre-ticked -- LockoutLoginView forces it off.
TWO_FACTOR_REMEMBER_COOKIE_AGE = int(
    os.environ.get("DJANGO_TWO_FACTOR_REMEMBER_COOKIE_AGE", str(60 * 60 * 24 * 30))
)
TWO_FACTOR_REMEMBER_COOKIE_SECURE = True
# Strict: the cookie is a second-factor bypass, and the only request that
# reads it is the wizard's own credentials POST -- same-site by construction.
TWO_FACTOR_REMEMBER_COOKIE_SAMESITE = "Strict"
# Authenticator app and recovery codes only; no phone or email factor.
TWO_FACTOR_CALL_GATEWAY = None
TWO_FACTOR_SMS_GATEWAY = None

# Operations a step-up grant may be minted for. /api/v1/totp/verify also
# knows the two-factor operations and every audience in
# onadata.apps.api.step_up_routes, and refuses anything else, so a client typo
# cannot spend a code on a grant nothing will honour. A deployment whose client
# gates other actions adds their audiences here. OnaData does not list actions
# it does not check.
TWO_FACTOR_STEP_UP_AUDIENCES = frozenset(
    {"enroll-start", "disable", "recovery-generate", "recovery-view"}
)

# The step-up audiences whose routes demand a grant, from
# onadata.apps.api.step_up_routes. While it is empty, no route is gated. It is a
# list and not a switch, so a route added later stays open until a deployment
# lists it.
TWO_FACTOR_STEP_UP_ENFORCED = frozenset()

# Demand the account password before a first authenticator enrolment, where
# there is no factor yet for ``_require_code`` to challenge.
#
# On by default: without it, an SSO credential alone can enrol an authenticator
# and lock the owner out of their own second factor, so the safe default is to
# require recent primary-credential proof. A deployment whose users hold no
# usable local password (identity lives entirely in an IdP) turns it off
# deliberately, accepting that trade -- or owns the factor federally, per
# ``STEP_UP``.
TWO_FACTOR_ENROLMENT_REQUIRES_PASSWORD = True

# Symmetric keys the authenticator seed and recovery codes are encrypted under
# at rest (Fernet, url-safe base64). Ordered: the first key encrypts, every key
# is tried for decryption, so a new key is rolled in at the front and the stored
# values re-encrypted with ``rotate_two_factor_encryption_key`` before the old
# key is dropped. Held in config, not the database, so a database-only leak
# cannot read them. Required when ENABLE_TWO_FACTOR is on.
TWO_FACTOR_FIELD_ENCRYPTION_KEYS = [
    key.strip()
    for key in os.environ.get("TWO_FACTOR_FIELD_ENCRYPTION_KEYS", "").split(",")
    if key.strip()
]

# Email the account owner after this many failed second-factor checks within
# TWO_FACTOR_FAILURE_ALERT_WINDOW seconds -- one email per window. 0 disables
# the alert.
TWO_FACTOR_FAILURE_ALERT_THRESHOLD = 10
TWO_FACTOR_FAILURE_ALERT_WINDOW = 1800

LOGIN_REDIRECT_URL = "/login_redirect/"

# URL prefix for admin static files -- CSS, JavaScript and images.
# Make sure to use a trailing slash.
# Examples: "http://foo.com/static/admin/", "/static/admin/".
ADMIN_MEDIA_PREFIX = "/static/admin/"

# Additional locations of static files
STATICFILES_DIRS = (
    # Put strings here, like "/home/html/static" or "C:/www/django/static".
    # Always use forward slashes, even on Windows.
    # Don't forget to use absolute paths, not relative paths.
)

# List of finder classes that know how to find static files in
# various locations.
STATICFILES_FINDERS = (
    "django.contrib.staticfiles.finders.FileSystemFinder",
    "django.contrib.staticfiles.finders.AppDirectoriesFinder",
    # 'django.contrib.staticfiles.finders.DefaultStorageFinder',
)

TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [
            os.path.join(PROJECT_ROOT, "libs/templates"),
        ],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "csp.context_processors.nonce",
                "django.contrib.auth.context_processors.auth",
                "django.template.context_processors.debug",
                "django.template.context_processors.i18n",
                "django.template.context_processors.media",
                "django.template.context_processors.static",
                "django.template.context_processors.tz",
                "django.template.context_processors.request",
                "django.contrib.messages.context_processors.messages",
                "onadata.apps.main.context_processors.google_analytics",
                "onadata.apps.main.context_processors.site_name",
            ],
        },
    },
]

DEFAULT_AUTO_FIELD = "django.db.models.AutoField"

MIDDLEWARE = (
    "corsheaders.middleware.CorsMiddleware",
    "django.middleware.security.SecurityMiddleware",
    "onadata.libs.profiling.sql.SqlTimingMiddleware",
    "django.middleware.http.ConditionalGetMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    # 'django.middleware.locale.LocaleMiddleware',
    "onadata.libs.utils.middleware.LocaleMiddlewareWithTweaks",
    "django.middleware.csrf.CsrfViewMiddleware",
    "csp.middleware.CSPMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # Must follow AuthenticationMiddleware: decorates request.user with
    # is_verified(). Annotates only; blocks nothing on its own.
    "django_otp.middleware.OTPMiddleware",
    "onadata.libs.utils.middleware.ActivityTrackingMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "onadata.libs.utils.middleware.HTTPResponseNotAllowedMiddleware",
    "onadata.libs.utils.middleware.OperationalErrorMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
)

X_FRAME_OPTIONS = "SAMEORIGIN"

LOCALE_PATHS = (os.path.join(PROJECT_ROOT, "onadata.apps.main", "locale"),)

ROOT_URLCONF = "onadata.apps.main.urls"
USE_TZ = True

# needed by guardian
ANONYMOUS_DEFAULT_USERNAME = "AnonymousUser"

# disable creating users
DISABLE_CREATING_USERS = False

INSTALLED_APPS = (
    "django.contrib.contenttypes",
    "django.contrib.auth",
    "django.contrib.sessions",
    "django.contrib.sites",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    # Django admin is optional. To enable it, add to INSTALLED_APPS in a
    # downstream settings module:
    #     "django.contrib.admin",
    #     "django.contrib.admindocs",
    #
    # /admin/login/ defers to LOGIN_URL (TWO_FACTOR_PATCH_ADMIN), so admin
    # shares the deployment's login. Reaching /admin/ still needs only staff
    # permission: enrolment is opt-in, so a staff user with no device gets in
    # on a password alone.
    "django.contrib.gis",
    "registration",
    # "django_nose",
    "django_digest",
    "corsheaders",
    "oauth2_provider",
    "rest_framework",
    "rest_framework.authtoken",
    "taggit",
    "onadata.apps.logger",
    "onadata.apps.viewer",
    "onadata.apps.main",
    "onadata.apps.restservice",
    "onadata.apps.api",
    "guardian",
    "onadata.apps.sms_support",
    "onadata.libs",
    "reversion",
    "actstream",
    "onadata.apps.messaging.apps.MessagingConfig",
    "django_filters",
    "oidc",
    "django_otp",
    "django_otp.plugins.otp_totp",
    "django_otp.plugins.otp_static",
    "two_factor",
)

OAUTH2_PROVIDER = {
    # this is the list of available scopes
    "SCOPES": {
        "read": "Read scope",
        "write": "Write scope",
        "groups": "Access to your groups",
    },
    "OAUTH2_VALIDATOR_CLASS": "onadata.libs.authentication.MasterReplicaOAuth2Validator",  # noqa
}

# Authorization Code and code-based OpenID Connect applications require PKCE
# S256 by default. The remaining settings support a bounded migration and
# should be empty in a fully migrated deployment.
OAUTH2_PKCE_S256_MODE = "enforce"
OAUTH2_PKCE_S256_MIGRATION_CUTOFF = None
OAUTH2_PKCE_S256_MIGRATION_EXPIRES_AT = None

# Whether OpenID Connect ``prompt=none`` (silent authentication) may sign in a
# user who already has an OnaData session. Only applications that skip the
# consent screen qualify. When off, every ``prompt=none`` request is answered
# with ``login_required``.
OIDC_PROMPT_NONE_ENABLED = False

OPENID_CONNECT_VIEWSET_CONFIG = {
    "REDIRECT_AFTER_AUTH": "http://localhost:3000",
    "USE_SSO_COOKIE": True,
    "SSO_COOKIE_DATA": "email",
    "JWT_SECRET_KEY": "thesecretkey",
    "JWT_ALGORITHM": "HS256",
    "SSO_COOKIE_MAX_AGE": None,
    "SSO_COOKIE_DOMAIN": "localhost",
    "USE_AUTH_BACKEND": False,
    "AUTH_BACKEND": "",  # Defaults to django.contrib.auth.backends.ModelBackend # noqa
    "USE_RAPIDPRO_VIEWSET": False,
}

MSFT_OAUTH_ENDPOINT = "https://login.microsoftonline.com/common/oauth2/v2.0/authorize"
OPENID_CONNECT_AUTH_SERVERS = {
    "microsoft": {
        "AUTHORIZATION_ENDPOINT": MSFT_OAUTH_ENDPOINT,
        "CLIENT_ID": "client_id",
        "JWKS_ENDPOINT": "https://login.microsoftonline.com/common/discovery/v2.0/keys",
        "SCOPE": "openid profile",
        "TOKEN_ENDPOINT": "https://login.microsoftonline.com/common/oauth2/v2.0/token",
        "END_SESSION_ENDPOINT": "http://localhost:3000",
        "REDIRECT_URI": "http://localhost:8000/oidc/msft/callback",
        "RESPONSE_TYPE": "id_token",
        "RESPONSE_MODE": "form_post",
        "USE_NONCES": True,
    }
}

DEFAULT_MODEL_SERIALIZER_CLASS = "rest_framework.serializers.HyperlinkedModelSerializer"
AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator",  # noqa
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {
            "min_length": 9,
        },
    },
    {
        "NAME": "django.contrib.auth.password_validation.CommonPasswordValidator",
    },
    {
        "NAME": "django.contrib.auth.password_validation.NumericPasswordValidator",
    },
    {
        "NAME": "onadata.libs.utils.validators.PreviousPasswordValidator",
    },
]
REST_FRAMEWORK = {
    # Use hyperlinked styles by default.
    # Only used if the `serializer_class` attribute is not set on a view.
    "DEFAULT_MODEL_SERIALIZER_CLASS": DEFAULT_MODEL_SERIALIZER_CLASS,
    # Use Django's standard `django.contrib.auth` permissions,
    # or allow read-only access for unauthenticated users.
    "DEFAULT_PERMISSION_CLASSES": [
        "rest_framework.permissions.AllowAny",
    ],
    "DEFAULT_AUTHENTICATION_CLASSES": (
        "onadata.libs.authentication.DigestAuthentication",
        "onadata.libs.authentication.TempTokenAuthentication",
        "onadata.libs.authentication.EnketoTokenAuthentication",
        "oauth2_provider.contrib.rest_framework.OAuth2Authentication",
        "rest_framework.authentication.SessionAuthentication",
        "rest_framework.authentication.TokenAuthentication",
    ),
    "DEFAULT_RENDERER_CLASSES": (
        "rest_framework.renderers.JSONRenderer",
        "rest_framework_jsonp.renderers.JSONPRenderer",
        "rest_framework_csv.renderers.CSVRenderer",
    ),
    "DEFAULT_THROTTLE_CLASSES": ["onadata.libs.throttle.RequestHeaderThrottle"],
    "DEFAULT_THROTTLE_RATES": {"header": "100/minute"},
}

SWAGGER_SETTINGS = {
    "exclude_namespaces": [],  # List URL namespaces to ignore
    "api_version": "1.0",  # Specify your API's version (optional)
    "enabled_methods": [  # Methods to enable in UI
        "get",
        "post",
        "put",
        "patch",
        "delete",
    ],
}

CORS_ORIGIN_ALLOW_ALL = False
CORS_ALLOW_CREDENTIALS = True
CORS_ORIGIN_WHITELIST = ("http://dev.ona.io",)
CORS_URLS_ALLOW_ALL_REGEX = (r"^/api/v1/osm/.*$",)
CORS_ALLOW_HEADERS = (*default_headers, "x-step-up-token")
CORS_EXPOSE_HEADERS = ("WWW-Authenticate",)

USE_THOUSAND_SEPARATOR = True

COMPRESS = True

# extra data stored with users
AUTH_PROFILE_MODULE = "onadata.apps.main.UserProfile"

# case insensitive usernames
AUTHENTICATION_BACKENDS = (
    "onadata.apps.main.backends.ModelBackend",
    "guardian.backends.ObjectPermissionBackend",
)

# Settings for Django Registration
ACCOUNT_ACTIVATION_DAYS = 1

# Inactive account deactivation defaults.
DEACTIVATION_INACTIVITY_DAYS = 365
DEACTIVATION_WARNING_DAYS = [30, 7]
DEACTIVATION_PERMISSION_POLICY = "revoke"
DEACTIVATION_EXCLUDED_USER_IDS = []
DEACTIVATION_EXCLUDED_USERNAMES = []


def skip_suspicious_operations(record):
    """Prevent django from sending 500 error
    email notifications for SuspiciousOperation
    events, since they are not true server errors,
    especially when related to the ALLOWED_HOSTS
    configuration

    background and more information:
    http://www.tiwoc.de/blog/2013/03/django-prevent-email-notification-on-susp\
    iciousoperation/
    """
    if record.exc_info:
        exc_value = record.exc_info[1]
        if isinstance(exc_value, SuspiciousOperation):
            return False
    return True


# A sample logging configuration. The only tangible logging
# performed by this configuration is to send an email to
# the site admins on every HTTP 500 error.
# See http://docs.djangoproject.com/en/dev/topics/logging for
# more details on how to customize your logging configuration.
LOGGING = {
    "version": 1,
    "disable_existing_loggers": False,
    "formatters": {
        "verbose": {
            "format": "%(levelname)s %(asctime)s %(module)s"
            + " %(process)d %(thread)d %(message)s"
        },
        "simple": {"format": "%(levelname)s %(message)s"},
        "profiler": {"format": "%(levelname)s %(asctime)s %(message)s"},
        "pkce_migration": {
            "format": (
                "%(message)s application_pk=%(application_pk)s "
                "client_type=%(client_type)s grant_type=%(grant_type)s "
                "challenge_absent=%(challenge_absent)s "
                "challenge_method_category=%(challenge_method_category)s"
            )
        },
        "account_lockout": {
            "format": (
                "%(message)s user_id=%(user_id)s ip_address=%(ip_address)s "
                "attempts=%(attempts)s email_status=%(email_status)s"
            )
        },
        "sql": {
            "format": "%(levelname)s %(process)d %(thread)d"
            + " %(time)s seconds %(message)s %(sql)s"
        },
        "sql_totals": {
            "format": "%(levelname)s %(process)d %(thread)d %(time)s seconds"
            + " %(message)s %(num_queries)s sql queries"
        },
    },
    "filters": {
        "require_debug_false": {"()": "django.utils.log.RequireDebugFalse"},
        # Define filter for suspicious urls
        "skip_suspicious_operations": {
            "()": "django.utils.log.CallbackFilter",
            "callback": skip_suspicious_operations,
        },
    },
    "handlers": {
        "mail_admins": {
            "level": "ERROR",
            "filters": ["require_debug_false", "skip_suspicious_operations"],
            "class": "django.utils.log.AdminEmailHandler",
        },
        "console": {
            "level": "DEBUG",
            "class": "logging.StreamHandler",
            "formatter": "verbose",
            "stream": sys.stdout,
        },
        "pkce_migration_console": {
            "level": "INFO",
            "class": "logging.StreamHandler",
            "formatter": "pkce_migration",
            "stream": sys.stdout,
        },
        "account_lockout_console": {
            "level": "INFO",
            "class": "logging.StreamHandler",
            "formatter": "account_lockout",
            "stream": sys.stdout,
        },
        "audit": {
            "level": "DEBUG",
            "class": "onadata.libs.utils.log.AuditLogHandler",
            "formatter": "verbose",
            "model": "onadata.apps.main.models.audit.AuditLog",
        },
        # 'sql_handler': {
        #     'level': 'DEBUG',
        #     'class': 'logging.StreamHandler',
        #     'formatter': 'sql',
        #     'stream': sys.stdout
        # },
        # 'sql_totals_handler': {
        #     'level': 'DEBUG',
        #     'class': 'logging.StreamHandler',
        #     'formatter': 'sql_totals',
        #     'stream': sys.stdout
        # }
    },
    "loggers": {
        "django.request": {
            "handlers": ["mail_admins", "console"],
            "level": "DEBUG",
            "propagate": True,
        },
        "console_logger": {
            "handlers": ["console"],
            "level": "DEBUG",
            "propagate": True,
        },
        "audit_logger": {"handlers": ["audit"], "level": "DEBUG", "propagate": True},
        "pkce_migration": {
            "handlers": ["pkce_migration_console"],
            "level": "INFO",
            "propagate": False,
        },
        "account_lockout": {
            "handlers": ["account_lockout_console"],
            "level": "INFO",
            "propagate": False,
        },
        # 'sql_logger': {
        #     'handlers': ['sql_handler'],
        #     'level': 'DEBUG',
        #     'propagate': True
        # },
        # 'sql_totals_logger': {
        #     'handlers': ['sql_totals_handler'],
        #     'level': 'DEBUG',
        #     'propagate': True
        # }
    },
}

# PROFILE_API_ACTION_FUNCTION is used to toggle profiling a viewset's action
PROFILE_API_ACTION_FUNCTION = False
PROFILE_LOG_BASE = "/tmp/"


def configure_logging(logger, **kwargs):
    """
    Add AdminEmailHandler to the logger
    """
    admin_email_handler = AdminEmailHandler()
    admin_email_handler.setLevel(logging.ERROR)
    logger.addHandler(admin_email_handler)


after_setup_logger.connect(configure_logging)

GOOGLE_STEP2_URI = "http://ona.io/gwelcome"
GOOGLE_OAUTH2_CLIENT_ID = "REPLACE ME"
GOOGLE_OAUTH2_CLIENT_SECRET = "REPLACE ME"  # noqa

THUMB_CONF = {
    "large": {"size": 1280, "suffix": "-large"},
    "medium": {"size": 640, "suffix": "-medium"},
    "small": {"size": 240, "suffix": "-small"},
}
# order of thumbnails from largest to smallest
THUMB_ORDER = ["large", "medium", "small"]
DEFAULT_IMG_FILE_TYPE = "jpg"

# celery
CELERY_TASK_ALWAYS_EAGER = False
CELERY_TASK_IGNORE_RESULT = False
CELERY_TASK_TRACK_STARTED = True
CELERY_IMPORTS = ("onadata.libs.utils.csv_import",)


CSV_FILESIZE_IMPORT_ASYNC_THRESHOLD = 100000  # Bytes
GOOGLE_SHEET_UPLOAD_BATCH = 1000
ZIP_REPORT_ATTACHMENT_LIMIT = 5242880000  # 500 MB in Bytes

# duration to keep zip exports before deletion (in seconds)
ZIP_EXPORT_COUNTDOWN = 3600  # 1 hour

# number of records on export or CSV import before a progress update
EXPORT_TASK_PROGRESS_UPDATE_BATCH = 1000
EXPORT_TASK_LIFESPAN = 6  # six hours

# default content length for submission requests
DEFAULT_CONTENT_LENGTH = 10000000

# TEST_RUNNER = "django_nose.NoseTestSuiteRunner"
# NOSE_ARGS = ["--with-fixture-bundling", "--nologcapture", "--nocapture"]

# fake endpoints for testing
TEST_HTTP_HOST = "testserver.com"
TEST_USERNAME = "bob"

# specify the root folder which may contain a templates folder and a static
# folder used to override templates for site specific details
TEMPLATE_OVERRIDE_ROOT_DIR = None

# Use 1 or 0 for multiple selects instead of True or False for csv, xls exports
BINARY_SELECT_MULTIPLES = False

# Use 'n/a' for empty values by default on csv exports
NA_REP = "n/a"

if isinstance(TEMPLATE_OVERRIDE_ROOT_DIR, str):
    # site templates overrides
    TEMPLATES[0]["DIRS"] = [
        os.path.join(PROJECT_ROOT, TEMPLATE_OVERRIDE_ROOT_DIR, "templates"),
    ] + TEMPLATES[0]["DIRS"]
    # site static files path
    STATICFILES_DIRS += (
        os.path.join(PROJECT_ROOT, TEMPLATE_OVERRIDE_ROOT_DIR, "static"),
    )

# Set wsgi url scheme to HTTPS
os.environ["wsgi.url_scheme"] = "https"

SUPPORTED_SUPPORTING_DOC_UPLOAD_TYPES = [
    "application/pdf",
    "application/vnd.oasis.opendocument.text",
    "application/vnd.oasis.opendocument.spreadsheet",
    "application/vnd.oasis.opendocument.presentation",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "application/geo+json",
    "application/json",
    "text/csv",
    "image/jpeg",
    "image/png",
]

# Operator override for the supporting-doc MIME allowlist. Set to a list of
# MIME types to narrow the policy below SUPPORTED_SUPPORTING_DOC_UPLOAD_TYPES.
STRICT_SUPPORTING_DOC_UPLOAD_TYPES = None

# Strict upload size policy (deny-by-default). A single nested map:
#   "*"        -> the global default cap (bytes)
#   <context>  -> {"<extension>" or "*": bytes}
# Resolution is most specific first: [context][extension] -> [context]["*"]
# -> ["*"]. "*" always means "the default at this level". Context keys are the
# constants in onadata.libs.utils.upload_validation (FORM_MEDIA_UPLOAD_CONTEXT,
# XLSFORM_UPLOAD_CONTEXT, DATA_IMPORT_UPLOAD_CONTEXT, SUPPORTING_DOC_UPLOAD_CONTEXT).
#
# Only formats validated with BOUNDED reads should carry a cap above the
# default: mp4 (verified from its ftyp header) and csv (a chunked head sample)
# cost no extra worker memory; every other format reads the whole file to
# validate, so keep it small. Raise an entry (and the proxy/ingress body
# limits) to the size a deployment needs.
STRICT_UPLOAD_MAX_BYTES = {
    "*": 1 * 1024 * 1024,
    "form_media": {"mp4": 10 * 1024 * 1024, "csv": 10 * 1024 * 1024},
    "data_import": {"csv": 10 * 1024 * 1024},
}

# Django parser knobs, independent of the per-file cap above:
# - DATA_UPLOAD_MAX_MEMORY_SIZE gates the *non-file* request body; multipart
#   file-upload fields are EXCLUDED from this check. The real request-body
#   ceiling is the proxy (nginx client_max_body_size).
# - FILE_UPLOAD_MAX_MEMORY_SIZE is only the spool-to-disk threshold; anything
#   larger is streamed to a temporary file instead of buffered in worker RAM.
DATA_UPLOAD_MAX_MEMORY_SIZE = 10 * 1024 * 1024
FILE_UPLOAD_MAX_MEMORY_SIZE = int(2.5 * 1024 * 1024)
# Bound the storage read buffer when preparing compressed form media.
AWS_S3_MAX_MEMORY_SIZE = FILE_UPLOAD_MAX_MEMORY_SIZE
SECURE_CONTENT_TYPE_NOSNIFF = True

# Hosts allowed to bypass the XLSForm-by-URL SSRF guard (which otherwise blocks
# URLs resolving to private/loopback/link-local/reserved addresses). Add trusted
# internal form hosts here, e.g. ["forms.internal.example.com"].
XLSFORM_URL_ALLOWED_HOSTS = []

STRICT_FORM_MEDIA_UPLOAD_TYPES = [
    "image/jpeg",
    "image/png",
    "text/csv",
    "text/xml",
    "application/xml",
    "application/geo+json",
    "application/json",
    "video/mp4",
]

CSV_ROW_IMPORT_ASYNC_THRESHOLD = 100
SEND_EMAIL_ACTIVATION_API = False
AUTO_ACTIVATE_NEW_USERS = True
METADATA_SEPARATOR = "|"
METADATA_SIGNED_URL_EXPIRATION = 3600  # 1 hour, in seconds
ATTACHMENT_SIGNED_URL_EXPIRATION = 3600  # 1 hour, in seconds

PARSED_INSTANCE_DEFAULT_LIMIT = 1000000
PARSED_INSTANCE_DEFAULT_BATCHSIZE = 1000

PROFILE_SERIALIZER = (
    "onadata.libs.serializers.user_profile_serializer.UserProfileSerializer"
)
ORG_PROFILE_SERIALIZER = (
    "onadata.libs.serializers.organization_serializer.OrganizationSerializer"
)
BASE_VIEWSET = "onadata.libs.baseviewset.DefaultBaseViewset"

path = os.path.join(PROJECT_ROOT, "..", "extras", "reserved_accounts.txt")

EXPORT_WITH_IMAGE_DEFAULT = True
try:
    with open(path, "r", encoding="utf-8") as f:
        RESERVED_USERNAMES = [line.rstrip() for line in f]
except EnvironmentError:
    RESERVED_USERNAMES = []

STATIC_DOC = "/static/docs/index.html"

HOSTNAME = socket.gethostname()

CACHE_CONTROL_DIRECTIVES = {"max_age": 60}
TAGGIT_CASE_INSENSITIVE = True

DEFAULT_CELERY_MAX_RETIRES = 3
DEFAULT_CELERY_INTERVAL_START = 2
DEFAULT_CELERY_INTERVAL_MAX = 0.5
DEFAULT_CELERY_INTERVAL_STEP = 0.5

# email verification
ENABLE_EMAIL_VERIFICATION = False
VERIFIED_KEY_TEXT = "ALREADY_ACTIVATED"

XLS_EXTENSIONS = ["xls", "xlsx"]

CSV_EXTENSION = "csv"

PROJECT_QUERY_CHUNK_SIZE = 5000

# Prevents "The number of GET/POST parameters exceeded" exception
DATA_UPLOAD_MAX_NUMBER_FIELDS = 10000000
# Public placeholder for local use; a deployment MUST override it. The
# two-factor remember-cookie is signed with SECRET_KEY, so api.E004 refuses to
# start when two-factor is on and this default is still in place.
INSECURE_DEFAULT_SECRET_KEY = "mlfs33^s1l4xf6a36$0#j%dd*sisfoi&)&4s-v=91#^l01v)*j"  # noqa
SECRET_KEY = INSECURE_DEFAULT_SECRET_KEY

# Time in seconds to lock out user from account
LOCKOUT_TIME = 30 * 60
MAX_LOGIN_ATTEMPTS = 10
# Minimum seconds between lockout emails to one account. 0 or less emails on
# every lockout. None would stop lockout emails to the account for good, because
# the cache never expires the key.
LOCKOUT_EMAIL_INTERVAL = 24 * 60 * 60
MAX_PASSWORD_RESET_ATTEMPTS = 3
PASSWORD_RESET_ATTEMPT_WINDOW = 15 * 60
# No SUPPORT_EMAIL default: 2FA emails raise ImproperlyConfigured if unset.
FULL_MESSAGE_PAYLOAD = False

# Project & XForm Visibility Settings
ALLOW_PUBLIC_DATASETS = True

# Segment Analytics
ENABLE_SEGMENT_ANALYTICS = False

# Cache xform submission stat by 10 min 10 * 60
XFORM_SUBMISSION_STAT_CACHE_TIME = 600

XFORM_CHARTS_CACHE_TIME = 600

SLAVE_DATABASES = []

# Google Export settings
GOOGLE_FLOW = {
    "web": {
        "client_id": "",
        "project_id": "",
        "auth_uri": "https://accounts.google.com/o/oauth2/auth",
        "token_uri": "https://oauth2.googleapis.com/token",
        "auth_provider_x509_cert_url": "https://www.googleapis.com/oauth2/v1/certs",
        "client_secret": "",
        "redirect_uris": [],
        "javascript_origins": [],
    }
}
GOOGLE_FLOW_SCOPES = ["https://www.googleapis.com/auth/drive.file"]
CSP_CONNECT_SRC = ["https://maps.googleapis.com", "http://localhost:8000"]
CSP_FONT_SRC = [
    "http://netdna.bootstrapcdn.com",
    "https://netdna.bootstrapcdn.com",
    "https://fonts.gstatic.com",
    "data:",
]
CSP_FRAME_SRC = ["http://localhost:8000"]
CSP_IMG_SRC = [
    "'self'",
    "data:",
    "https://netdna.bootstrapcdn.com",
    "https://secure.gravatar.com",
    "https://i1.wp.com",
    "https://code.jquery.com",
    "https://www.dropbox.com",
    "http://localhost:8000",
]
CSP_FRAME_ANCESTORS = ["http://localhost:8000"]
CSP_SCRIPT_SRC = [
    "http://netdna.bootstrapcdn.com",
    "https://netdna.bootstrapcdn.com",
    "https://code.jquery.com",
    "https://www.dropbox.com",
    "https://maps.google.com",
    "https://maps.googleapis.com",
    "http://a.tiles.mapbox.com",
    "http://localhost:8000",
    "'unsafe-eval'",
    "'unsafe-hashes'",
    "'sha256-FCfJFhLnM7FTKq9fzONrOpi3h5WfmVM7YZD94t/7kJo='",
]
CSP_STYLE_SRC = [
    "http://netdna.bootstrapcdn.com",
    "https://netdna.bootstrapcdn.com",
    "http://fonts.googleapis.com/",
    "https://fonts.googleapis.com/",
    "https://www.dropbox.com",
    "http://localhost:8000",
    "'unsafe-hashes'",
    "'sha256-2EA12+9d+s6rrc0rkdIjfmjbh6p2o0ZSXs4wbZuk/tA='",
    "'sha256-SDLD8eJrQqbeuh9+xh0t5VE9P3oV9KP/BhfZq96U2RI='",
    "'sha256-BSTKIYoPCaklkJ9YS/ZVYuKW8e+DG8jZJCXznBzHjgg='",
    "'sha256-giUzRe8cXWgbvRZsDFMO4ElBrNJCUKIBBMl1ks7MJkk='",
    "'sha256-+17AcPK/e5AtiK52Z2vnx3uG3BMzyzRr4Qv5UQsEbDU='",
    "'sha256-nzHi23DROym7G011m6y0DyDd9mvQL2hSJ0Gy3g2T/5Q='",
    "'sha256-48t63itaFWU13cRm0yfVJfhH9W643157SmpC3WbnDQc='",
    "'sha256-0EZqoz+oBhx7gF4nvY2bSqoGyy4zLjNF+SDQXGp/ZrY='",
    "'sha256-aqNNdDLnnrDOnTNdkJpYlAxKVJtLt9CtFLklmInuUAE='",
    "'sha256-1d5RrnRwOR2fbv1b5q8P0cFPTvzxiTVvsdM1Ph/PhrU='",
    "'sha256-pPhsZ7AvE4iZV+LC07MKgTV72ojy2HmGNl+WO1ECv7Q='",
    "'sha256-ZqhM5xQOj0Og/l+8qEbc5F5YYumTdWvc5mtn7dECFuE='",
    "'sha256-RjGsQKP6nC+fFonhmcbTW9dtBRAtlBlOvD8Zhc+Zw/M='",
    "'sha256-h74jMOgFaP1qJMEzRpj+xmoYLGUXUK/Uspo5kFn2CN0='",
    "'sha256-8oXPQtuG9cVYyk8MyeXPRaAkUJimrP5eUgEqnPNdbt0='",
    "'sha256-rDHuGvvtanq4kWMPipd6D0I9Nh8rt53loEiI4P49tI8='",
    "'sha256-D9r+qrbBHq5cfcQoWJY4TmdnhLcji7xqZgud4kXvfAA='",
    "'sha256-5AbUaZkl33hI/zVKBGpMBZa3aQvyaNjs5CA9ND9MIfg='",
    "'sha256-GV1HqzN6rwzXrwy8zJIm7Vra5RQyHzNNM/gqEvm5S3k='",
    "'sha256-wGVBXcVRlwlhnedEI2if7xVXLVzyMb2De9M+DhNvMao='",
    "'sha256-ZqhM5xQOj0Og/l+8qEbc5F5YYumTdWvc5mtn7dECFuE='",
    "'sha256-RjGsQKP6nC+fFonhmcbTW9dtBRAtlBlOvD8Zhc+Zw/M='",
    "'sha256-h74jMOgFaP1qJMEzRpj+xmoYLGUXUK/Uspo5kFn2CN0='",
    "'sha256-8oXPQtuG9cVYyk8MyeXPRaAkUJimrP5eUgEqnPNdbt0='",
    "'sha256-rDHuGvvtanq4kWMPipd6D0I9Nh8rt53loEiI4P49tI8='",
    "'sha256-YFOIjkCvZnAH6R5z1ZjUI/Zgf7uslK5vN80+lsdvYss='",
    "'sha256-cPZkOFZiciU3Z+6kyM3mPJQjEG34QI4YxweiB7n45DQ='",
    "'sha256-47DEQpj8HBSa+/TImW+5JCeuQeRkm5NMpJWZG3hSuFU='",
    "'sha256-XF40drMRON9Qm0dC4qU9NBiM+fma+ykSbIFIj6R5yb4='",
    "'sha256-VWkG3rR92tqWKwxTi7FGCwo0s3+n19OMWDS2+QN0eiU='",
    "'sha256-lN0P8SqX9AfsOHh/CO1C2+xj4daAI1pykwL4hbWmQ0g='",
    "'sha256-Nb6974zAN1POcePwKBPsyhirac5vQfjPHQ9VvdQ5EMc='",
    "'sha256-28J4mQEy4Sqd0R+nZ89dOl9euh+Y3XvT+VfXD5pOiOE='",
    "'sha256-dlVFva77C91S8Wn24REidEasjl4VM1zOkxe/fwc/jy4='",
    "'sha256-iUo/gR1ZpfvbyyW8pBPaq1LFvqEAnqd/uyPwly6P/SQ='",
    "'sha256-G3Xm3ZS21FJH+2uN2TQz2S2fm1GRbOTSg2Qr3MisSEg='",
    "'sha256-71Gb4W6A/s78onLpjMXIIFjXMB7YFIRd5Z1NKJ+UwHY='",
    "'sha256-52i34Zg+qg4/kTYjnNHEmW8jhzGRxjt77FX9aveiXqw='",
]
CSP_INCLUDE_NONCE_IN = ["script-src", "style-src"]

ENABLE_TABLE_PARTITIONING = False

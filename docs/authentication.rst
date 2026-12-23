Authentication and Status Codes
*******************************

Status Codes
------------

-  **200** - Successful [``GET``, ``PATCH``, ``PUT``]
-  **201** - Resource successfully created [``POST``\ ]
-  **204** - Resouce successfully deleted [``DELETE``\ ]
-  **403** - Permission denied to resource
-  **404** - Resource was not found

Request based Authentication
----------------------------

Ona JSON API enpoints support both Basic authentication and API Token
Authentication through the ``Authorization`` header.

Basic Authentication
~~~~~~~~~~~~~~~~~~~~

Example using curl:

::

    curl -X GET https://api.ona.io/api/v1/ -u username:password

Token Authentication
~~~~~~~~~~~~~~~~~~~~

Example using curl:

::

    curl -X GET https://api.ona.io/api/v1/ -H "Authorization: Token TOKEN_KEY"

Temporary Token Authentication
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Example using curl:

::

    curl -X GET https://api.ona.io/api/v1/ -H "Authorization: TempToken TOKEN_KEY"

The temporary token expires after ``DEFAULT_TEMP_TOKEN_EXPIRY_TIME`` seconds,
which defaults to 21600 seconds (6 hours). To expire the temporary token manually
use the `/user/expire` endpoint. Example using curl and password authentication:

::

    curl -X DELETE http://api.ona.io/api/v1/user/expire -u username:password

You could use another type of authentication as well.

To activate authentication via temporary token you must add the TemporaryToken
class to your local_settings.py file, for example:

::

    REST_FRAMEWORK['DEFAULT_AUTHENTICATION_CLASSES'] = (
        'onadata.libs.authentication.DigestAuthentication',
        'onadata.libs.authentication.TempTokenAuthentication',
        ...

Using OAuth 2.0 with the Ona API
--------------------------------

Ona supports the OAuth 2.0 `Authorization Code flow
<https://www.rfc-editor.org/rfc/rfc6749#section-4.1>`_. Every public or
confidential client using this flow must use Proof Key for Code Exchange
(PKCE) with the ``S256`` challenge method.

The password grant (``grant_type=password``) is not supported. It would let
an application exchange a username and password for a token, skipping the
second factor and handing the user's password to the application. ``/o/token/``
answers it with **400** ``unsupported_grant_type``. Applications registered
for it before can no longer obtain or refresh tokens, and their grant type can
no longer be changed; register a new application for the Authorization Code
flow.

1. Register your client application with Ona - `register`_
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

-  ``name`` - name of your application
-  ``client_type`` - select public or confidential as appropriate
-  ``authorization_grant_type`` - select Authorization code
-  ``redirect_uri`` - exact callback URL or URLs

Use a public client for software that cannot securely retain a client secret,
such as a browser-based, native, or command-line application. A public client
uses its ``client_id`` without a ``client_secret``. A confidential client must
retain its ``client_secret`` securely and authenticate at the token endpoint.
Both client types must use PKCE S256.

.. _register: /o/applications/register/

2. Create a PKCE verifier and challenge
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

For each authorization request, generate a new cryptographically random
``code_verifier`` containing 43 to 128 URI-unreserved characters. Keep the
verifier private until the token request. Derive the challenge as:

::

    code_challenge = BASE64URL(SHA256(ASCII(code_verifier)))

The base64url value must not contain ``=`` padding. For example, the verifier
and its derived challenge below are a matching pair from RFC 7636:

::

    code_verifier:  dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk
    code_challenge: E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM

Do not reuse this example pair in an application.

3. Authorize the client application
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Direct the user's browser to the authorization endpoint with the derived
challenge and the challenge method set to exactly ``S256``:

::

    https://api.ona.io/o/authorize/?client_id=CLIENT_ID&response_type=code&redirect_uri=https%3A%2F%2Fclient.example.org%2Foauth%2Fcallback&scope=read%20write&state=RANDOM_STATE&code_challenge=CODE_CHALLENGE&code_challenge_method=S256

Where:

-  ``client_id`` is the registered application ID
-  ``response_type`` must be ``code``
-  ``redirect_uri`` must exactly match a registered callback URL
-  ``state`` must be a random, transaction-specific value that the client
   validates after redirection
-  ``code_challenge`` is derived from the verifier for this transaction
-  ``code_challenge_method`` must be exactly ``S256``

Ona rejects Authorization Code requests with a missing challenge, an omitted
challenge method, ``plain``, or any unsupported challenge method.

The user signs in and approves the requested access. Ona then redirects the
browser to the registered callback URL:

::

    https://client.example.org/oauth/callback?state=RANDOM_STATE&code=AUTHORIZATION_CODE

The client must validate ``state`` before exchanging the authorization code.

4. Request an access token
~~~~~~~~~~~~~~~~~~~~~~~~~~

Exchange the authorization code at ``/o/token/``. The request must include the
original ``code_verifier``. A missing or incorrect verifier is rejected.

Public-client example:

::

    curl -X POST https://api.ona.io/o/token/ \
        --data-urlencode grant_type=authorization_code \
        --data-urlencode code=AUTHORIZATION_CODE \
        --data-urlencode client_id=CLIENT_ID \
        --data-urlencode redirect_uri=https://client.example.org/oauth/callback \
        --data-urlencode code_verifier=CODE_VERIFIER

A public client must not send a client secret. A confidential client sends the
same payload and also authenticates with HTTP Basic Authentication:

::

    curl -X POST https://api.ona.io/o/token/ \
        --user "CLIENT_ID:CLIENT_SECRET" \
        --data-urlencode grant_type=authorization_code \
        --data-urlencode code=AUTHORIZATION_CODE \
        --data-urlencode client_id=CLIENT_ID \
        --data-urlencode redirect_uri=https://client.example.org/oauth/callback \
        --data-urlencode code_verifier=CODE_VERIFIER

Response:

::

    {
        "access_token": "Q6dJBs9Vkf7a2lVI7NKLT8F7c6DfLD",
        "token_type": "Bearer", "expires_in": 36000,
        "refresh_token": "53yF3uz79K1fif2TPtNBUFJSFhgnpE",
        "scope": "read write groups"
    }

Where:

-  ``access_token`` - access token - expires
-  ``refresh_token`` - token to use to request a new ``access_token`` in
   case it has expired.

Now that you have an ``access_token`` you can make API calls.

5. Access the Ona API with the ``access_token``
~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~~

Example using curl:

::

    curl -X GET https://api.ona.io/api/v1 -H "Authorization: Bearer ACCESS_TOKEN"

Step-up for sensitive actions
-----------------------------

Some actions ask for a current second-factor code even when the caller is
signed in. This is a *step-up*. It applies only to an account with a confirmed
authenticator app.

Gated routes
~~~~~~~~~~~~

==========================================  ======================  =========
Route                                       Audience                Methods
==========================================  ======================  =========
``/api/v1/user/regenerate_auth_token``      ``regenerate-api-key``  GET, HEAD
==========================================  ======================  =========

The list is ``STEP_UP_ROUTES`` in ``onadata/apps/api/step_up_routes.py``. A row
also gates the same action on every subclass of its viewset. This first route
is a pilot of the mechanism.

How a caller passes a gate
~~~~~~~~~~~~~~~~~~~~~~~~~~

1. Send the request. Without a grant, the server answers ``401``:

::

    HTTP/1.1 401 Unauthorized
    WWW-Authenticate: StepUp error="step_up_required", audience="regenerate-api-key", dialect="local-totp"
    Cache-Control: no-store

    {
        "error": "step_up_required",
        "audience": "regenerate-api-key",
        "dialect": "local-totp",
        "detail": "Confirm with a current code from your authenticator app, then send the request again."
    }

2. Get a grant for that audience:

::

    curl -X POST https://api.ona.io/api/v1/totp/verify \
        -H "Authorization: Token TOKEN_KEY" \
        -d code=123456 -d audience=regenerate-api-key

    {"verified": true, "grant": "GRANT"}

3. Send the request again, with the grant in the ``X-Step-Up-Token`` header:

::

    curl -X GET https://api.ona.io/api/v1/user/regenerate_auth_token \
        -H "Authorization: Token TOKEN_KEY" \
        -H "X-Step-Up-Token: GRANT"

A grant works once, for 5 minutes, for one user and one audience. A gated route
reads the grant from the header only, never from the body or the query string.
Every refusal (no grant, a spent grant, a grant for another user or audience)
gets the same ``401``. The text does not say why. A refused grant is not a
failed code. It does not count toward the sign-in lockout and sends no email.
The request spends the grant only after its other checks pass, so a request
that fails one of the checks before the spend keeps its grant. The challenge
and every success have ``Cache-Control: no-store``.

The ``/api/v1/totp/`` routes are different. They refuse a code with ``403``
and put the message in ``error``. Some refusals also send a ``reason``, such
as ``code_required`` or ``locked_out``. They take a grant in the request body
as ``grant``.

Every credential is gated. Only session, SSO and API token callers can get a
grant from ``/api/v1/totp/verify``. Other callers (OAuth, Digest, temporary
token, Enketo token) pass a gate only with a grant that the user got with a
session, SSO or API token credential.

A user with no confirmed authenticator passes with no grant. The gate records a
``step_up_skipped`` event for it. So a gate protects only users with an
authenticator.

The gate records four outcomes as messaging events on the user. See
:doc:`messaging`.

Turning it on
~~~~~~~~~~~~~

``TWO_FACTOR_STEP_UP_ENFORCED`` lists the audiences to gate. It is empty by
default. While it is empty, the gate makes no database query and no cache
call. A route added later stays open until its audience is listed.

::

    TWO_FACTOR_STEP_UP_ENFORCED = frozenset({"regenerate-api-key"})

A gate needs ``ENABLE_TWO_FACTOR`` and a cache that all workers share, such as
Redis. The cache must read from the server it writes to, so a cache with read
replicas does not work. These system checks report a list that cannot work:

- ``api.E006`` (error): an audience that no gated route uses.
- ``api.E007`` (error): the default cache is ``DummyCache``.
- ``api.W001`` (warning): the default cache is local memory or file based.
- ``api.E008`` (error): the list is not a collection of audience names.
- ``api.W002`` (warning): ``ENABLE_TWO_FACTOR`` is off.

``manage.py migrate`` runs the checks and stops on an error. A release job that
does not migrate must run ``manage.py check``.

Roll out in two steps. First deploy with the list empty. Then set the list.
Set the list only when the clients in use can answer the ``401``. Such a
client gets a grant from ``/api/v1/totp/verify`` and sends the request again
with ``X-Step-Up-Token``.

During a rolling deploy, an older server refuses to mint a grant for a new
audience. To roll back, empty the list. Do not turn off ``ENABLE_TWO_FACTOR``
for this, because that also stops enrolment.

Other settings for a gate:

- ``CORS_ALLOW_HEADERS`` includes ``x-step-up-token``, and
  ``CORS_EXPOSE_HEADERS`` includes ``WWW-Authenticate``, so that a client on
  another origin can read a HEAD challenge. A deployment that sets its own
  lists must add them.
- Add ``x-step-up-token``, ``grant``, ``func_args``, ``func_kwargs``,
  ``tokens``, ``original_key`` and ``new_token`` to the Sentry scrubber
  denylist. Django error reports hide this header, because its name contains
  ``TOKEN``. They also hide the grant in the local variables of the functions
  that issue, check or spend it, and the API key in the token rotation
  action. Sentry does not read these rules. It sends the local variables of
  every frame, and its denylist matches exact keys only. Django's
  ``sensitive_variables`` wrapper keeps the grant in ``func_args`` and
  ``func_kwargs``. The rotation action keeps the API key in ``tokens``,
  ``original_key`` and ``new_token``. Add these names to Sentry's default
  list, for example ``EventScrubber(denylist=DEFAULT_DENYLIST + [...])``,
  because a list given alone replaces the defaults. The list does not cover
  Django's own frames: a failed delete can still show the API key in a local
  variable of ``QuerySet.delete``. To keep the key out of Sentry, set
  ``include_local_variables=False``, or drop local variables in
  ``before_send``.
- Keep the session cookie ``SameSite=Lax`` or ``Strict``.

Making CORS - Cross-Origin Resource Sharing - requests to the Ona API
----------------------------------------------------------------------
To find out more about CORS, you can read about it `here <http://www.html5rocks.com/en/tutorials/cors/>`__. The following is a javascript code snippet on how to make a CORS request.

.. code-block:: javascript

   var xhr = new XMLHttpRequest();
   xhr.withCredentials = false;
   xhr.open('GET', 'https://api.ona.io/api/v1/user', true);
   xhr.setRequestHeader('Content-Type', 'application/json');
   xhr.setRequestHeader('Authorization', 'Token TOKEN_KEY');
   xhr.send();


The following is a jquery code snippet on how to make a CORS request.

.. code-block:: javascript

   $.ajax({
       method: "GET",
       url: 'https://api.ona.io/api/v1/user',
       dataType: 'json',
       xhrFields: {
           withCredentials: false
       },
       headers: {
           'Authorization': 'Token TOKEN_KEY'
       },
   });

OpenID Connect Authentication
------------------------------

.. toctree::
   :maxdepth: 2

   open-id-connect

Two-factor authentication
*************************

A deployment can let an account protect its sign-in with a second factor. The
second factor is an authenticator app (TOTP). Single-use recovery codes
replace the app if the user loses it.

The ``/api/v1/totp`` and ``/api/v1/stepup`` endpoints act on the
authenticated caller only. They accept no username. Thus, no caller can change
the second factor of another user.

The second-factor endpoints are under ``/api/v1/totp``. The step-up
endpoints are under ``/api/v1/stepup``, and ``/api/v1/user/capabilities``
tells a client which controls to show. If a deployment does not enable
two-factor (``ENABLE_TWO_FACTOR``), the ``/api/v1/totp`` endpoints answer
**404**. On some deployments,
an identity provider owns the second factor, not Ona. There, the management
endpoints answer **409** with ``"error": "not_managed_here"``. Read the
``status`` answer before you show any of these controls.

.. _handle-step-up-challenge:

Handle a step-up challenge
--------------------------

A deployment can gate a sensitive action. A gated action needs a step-up
grant. A grant is a single-use token that proves a fresh second factor for one
action. The table in `Step-up for account actions`_ shows the actions that a
deployment can gate.

To do an action that a deployment can gate, do these steps:

1. Send the request with no grant. If the deployment does not gate the
   action, the request succeeds.
2. If the answer is **401** with ``"error": "step_up_required"``, read
   ``audience`` and ``dialect`` from the body. ``audience`` names the action
   that the grant must unlock. The **401** also sends a ``WWW-Authenticate``
   header with the ``StepUp`` scheme. The header gives ``error``,
   ``audience`` and ``dialect``, but ``authorizationUrl`` is in the body only.
3. Get a grant for that ``audience``. The ``dialect`` tells you how.

   - ``local-totp``. Send a current ``code`` and the ``audience`` to
     ``POST /api/v1/totp/verify``. The answer contains the grant.
   - ``oidc``. Send the user to the ``authorizationUrl`` in the body. The
     identity provider proves the factor and returns the grant through
     ``/api/v1/stepup/callback``. A browser must open this popup from the
     click of the user, because browsers block a popup from a later response.
     To get the URL before the gated request, call
     ``GET /api/v1/stepup/start?audience=...``. It answers only in JSON.

4. Send the same request again with the grant. Put the grant in a ``grant``
   field in the body. If the request has no body, put the grant in the
   ``X-Step-Up-Grant`` header.

Do not put the grant in the query string. The server does not read a grant
from the query string. A grant that is not valid gets the same **401**.

The request that presents a grant spends it. A spent grant also covers a
second gate on the same action in the same request. For these changes, one
grant for the first gated audience covers all the gates of the change:

- a new member of a team or an organisation, or a change to the role of an
  organisation member: ``grant-org-admin``, ``share-team-admin`` and
  ``remove-org-admin``;
- a move of the Owners team to another organisation: ``remove-org-admin``
  and ``share-team-admin``;
- a share of a project with the Owners team on ``/api/v1/teams/{pk}/share``:
  ``remove-org-admin`` and ``share-team-admin``;
- a change to the ``username`` of an organisation on
  ``/api/v1/profiles/{org}``: ``change-username`` and ``remove-org-admin``.

This example changes the email address in local mode. An email change also
needs the current ``password``. First, send the change with no grant::

    curl -X PATCH https://api.ona.io/api/v1/profiles/demo -H "Authorization: Token TOKEN_KEY" -H "Content-Type: application/json" -d '{"email": "new@example.com", "password": "PASSWORD"}'

Response (**401**)::

    WWW-Authenticate: StepUp error="step_up_required", audience="change-email", dialect="local-totp"

    {"error": "step_up_required", "audience": "change-email", "dialect": "local-totp"}

Prove a code for that ``audience``::

    curl -X POST https://api.ona.io/api/v1/totp/verify -d "code=123456" -d "audience=change-email" -H "Authorization: Token TOKEN_KEY"

Response (**200**)::

    {"verified": true, "grant": "..."}

Send the same change again, with the grant in the body::

    curl -X PATCH https://api.ona.io/api/v1/profiles/demo -H "Authorization: Token TOKEN_KEY" -H "Content-Type: application/json" -d '{"email": "new@example.com", "password": "PASSWORD", "grant": "..."}'

The answer is **200** with the updated profile.

No route shows which actions a deployment gates. Each deployment selects them
in ``STEP_UP["ACTIONS"]``. ``GET /api/v1/user/capabilities`` does not report
them. Thus, a client must handle this **401** on each write that a deployment
can gate.

A gated request can also get these answers:

- **403** with ``"error": "enrol_required"``. The user has no second factor,
  and the deployment or the organisation does not let such users through.
  The ``audience`` field names the refused action. If an organisation
  refused it, the ``organization`` field gives the username of that
  organisation. With ``deny_prompt_enrol``, the deployment refuses first,
  so the body has no ``organization`` field. Tell the user to enrol an
  authenticator::

      {"error": "enrol_required", "audience": "publish-data", "organization": "demo-org"}

- **503** with ``"error": "step_up_unavailable"``. The deployment is in
  federated mode, but no provider is configured, or the provider has no
  endpoints. ``GET /api/v1/stepup/start`` gives the same answer. Start and
  ``POST /api/v1/totp/verify`` also give it if the cache does not store the
  step-up state or the grant. Try again later.
- **400** with ``"error": "one_gated_change_per_request"`` and an
  ``audiences`` list. The request makes more than one gated change, and one
  grant does not cover them. For example, one update of a project or form
  both transfers it and publishes its data. Change the values one at a time.
  The server refuses the request before it spends the grant.
- **400** for a request that is not valid. The server validates the request
  before it spends the grant, so the grant stays valid. Correct the request
  and send it again with the same grant.
- **409** with ``"detail"``, from an update of a form or dataview on
  ``/api/v1/forms/{pk}`` or ``/api/v1/dataviews/{pk}``. Another request moved
  it to another project while this request ran. The server makes no change
  and does not spend the grant. Send the request again.
- **403** from a server-rendered page. These pages cannot run a challenge, so
  they refuse a gated change that has no grant. If ``authorize-oauth-app`` is
  gated, the OAuth pages refuse each user that the gate challenges. These are
  the pages:

  - the settings page at ``/{username}/settings``
  - the password page at ``/accounts/password/change/``
  - the form pages at ``/{username}/forms/{id_string}/edit``,
    ``/{username}/forms/{id_string}/perms`` and
    ``/{username}/forms/{id_string}/addservice``
  - the OAuth pages at ``/o/authorize/``, ``/o/device-confirm/`` and
    ``/o/applications/``

Status
------

.. raw:: html

	<pre class="prettyprint">GET /api/v1/totp/status</pre>

Returns the state of the second factor and the recovery codes of the account.
It also shows which controls this deployment supports.

::

    curl -X GET https://api.ona.io/api/v1/totp/status -H "Authorization: Token TOKEN_KEY"

Response::

    {
        "managedBy": "onadata",
        "capabilities": {
            "enroll": true,
            "disable": true,
            "recoveryCodes": true,
            "verify": true
        },
        "methods": [
            {"kind": "totp", "label": "default", "createdAt": "2026-08-27T09:00:00"}
        ],
        "recoveryCodes": {"generated": true, "remaining": 8}
    }

If an identity provider owns the factor, ``managedBy`` is ``"idp"`` and each
capability is ``false``. Do not show a control that the answer reports as not
available. The server refuses it in all cases.

Enrol an authenticator
----------------------

Enrolment has two steps. First, start it to get the secret. Then, confirm it
with a code from the app. The code proves that the app stored the secret
correctly. Both steps need a signed-in session. The server refuses an API key,
so a leaked key cannot change how its owner signs in.

.. raw:: html

	<pre class="prettyprint">POST /api/v1/totp/enroll/start</pre>

A first enrolment needs the account password. To replace a current
authenticator, send a current ``code`` or a ``grant`` from ``verify``.
``disable`` needs the same proof.

::

    curl -X POST https://api.ona.io/api/v1/totp/enroll/start -d "password=PASSWORD" --cookie "SSO=..."

Response (**201**)::

    {
        "qrDataUrl": "data:image/png;base64,...",
        "otpauthUri": "otpauth://totp/...",
        "secretBase32": "JBSWY3DPEHPK3PXP"
    }

The answer gives one secret in three forms. They are a QR image to scan, the
``otpauth://`` URI, and the base32 secret to type by hand. A new start replaces
the enrolment that is not confirmed. A wrong password gets **403** with
``"reason": "password_required"``. If the account has no usable password, the
answer is ``"reason": "no_password_set"``.

Password guesses here spend the lockout allowance of the login form. This
endpoint does not have a separate limit for guesses. Two other routes ask for
the current password and spend the same allowance. They are an email change
on ``/api/v1/profiles/{username}`` and ``/accounts/password/change/``. Thus,
repeated mistakes there also lock the login form for ``LOCKOUT_TIME``.
``POST /api/v1/profiles/{username}/change_password`` keeps its own counter.

.. raw:: html

	<pre class="prettyprint">POST /api/v1/totp/enroll/confirm</pre>

::

    curl -X POST https://api.ona.io/api/v1/totp/enroll/confirm -d "code=123456" --cookie "SSO=..."

Response (**200**)::

    {
        "enrolled": true,
        "codes": ["mfrggzdfmztwq2lk", "..."]
    }

The confirmation activates the authenticator and returns ten new recovery
codes. If no enrolment waits for confirmation, the answer is **409**. If the
code is wrong, the answer is **403**.

Recovery codes
--------------

Each code signs the user in one time if the user loses the authenticator. A
new set replaces the full set. The server never adds codes to a set. Thus, the
count of unspent codes that ``status`` reports stays correct.

.. raw:: html

	<pre class="prettyprint">POST /api/v1/totp/recovery/generate</pre>

This route replaces the set and returns the new codes (**201**). The old codes
become invalid. The route needs a current ``code`` or ``grant``.

.. raw:: html

	<pre class="prettyprint">POST /api/v1/totp/recovery</pre>

This route returns the codes that are not spent (**200**). Use it if a user
lost the printout. It does not cancel a set that is still good. The route
needs a current ``code`` or ``grant``. If the user did not generate a set, the
answer is **404**. The route uses POST, not GET, so the proof is in the body.
The proof never goes into a URL or an access log.

Disable two-factor
------------------

.. raw:: html

	<pre class="prettyprint">POST /api/v1/totp/disable</pre>

::

    curl -X POST https://api.ona.io/api/v1/totp/disable -d "code=123456" -H "Authorization: Token TOKEN_KEY"

Response (**200**)::

    {"enrolled": false}

This route removes each device that the login view can challenge. It needs a
current ``code`` or a ``grant``. A recovery code counts as a ``code``, so a
user who lost the authenticator can still turn it off. The route is
idempotent. An account with no second factor gets the same answer.

Step-up verification
--------------------

.. raw:: html

	<pre class="prettyprint">POST /api/v1/totp/verify</pre>

This route checks a code and changes nothing. It returns a short-lived grant
for one named operation. Thus, a client can verify first and act second. This
is necessary because the server spends a TOTP code when it checks the code.

::

    curl -X POST https://api.ona.io/api/v1/totp/verify -d "code=123456" -d "audience=disable" -H "Authorization: Token TOKEN_KEY"

Response (**200**)::

    {"verified": true, "grant": "..."}

``audience`` names the operation that the grant unlocks. The deployment must
know the audience. It knows the operations above (``enroll-start``,
``disable``, ``recovery-generate`` and ``recovery-view``). It also knows each
action that ``STEP_UP`` can gate, and each audience in
``TWO_FACTOR_STEP_UP_AUDIENCES``. An unknown value gets **400**.

The grant is single-use. It expires after ``STEP_UP_GRANT_TTL`` seconds
(default 300). Only the operation that the grant is for accepts it.
``method`` is optional. It sets the factor that the code must prove, ``totp``
or ``recovery``. If you omit ``method``, the code can prove either factor. An
unknown ``method`` gets **400**.

Step-up for account actions
---------------------------

A deployment can also require a fresh second factor for sensitive account
actions. To gate an action, add its audience to ``STEP_UP["ACTIONS"]``. By
default, no action is gated. `Handle a step-up challenge`_ tells how a client
gets a grant and sends it.

=============================  ====================================================
Audience                       Action
=============================  ====================================================
``regenerate-api-key``         ``GET /api/v1/user/regenerate_auth_token``
``regenerate-odk-token``       ``POST /api/v1/user/odk_token``
``change-password``            ``POST /api/v1/profiles/{username}/change_password``
``change-email``               a change to ``email`` on ``/api/v1/profiles/{username}``
``require-auth-toggle``        a change to ``require_auth`` on the same route, or on
                               ``/api/v1/orgs/{org}``
``privacy-consent``            a change to the consent record in profile ``metadata``
``grant-org-admin``            a change that makes a user an owner or manager on
                               ``/api/v1/orgs/{org}/members`` or ``/api/v2/orgs/{org}/members``;
                               a change that adds a user to the Owners team of the
                               organisation; a change on ``/api/v1/teams/{pk}`` that
                               gives a team with members the Owners name
``rotate-org-key``             ``POST /api/v1/orgs/{org}/rotate-key``
``change-username``            a change to ``username`` on ``/api/v1/profiles/{username}``
``change-webhook``             a new webhook on ``/api/v1/restservices``, or a change
                               to the place where a webhook sends; a change or a
                               deletion on ``/api/v1/metadata`` that changes the
                               ``textit`` settings that apply to a form
``share-form-admin``           a share of a form with the owner or manager role
                               through ``/api/v1/forms/{pk}/share``; a write of the
                               ``xform_meta_perms`` of a form on ``/api/v1/metadata``,
                               if a slot newly names owner or manager, or if the
                               write makes a current user one; a move of a form
                               through ``/api/v1/projects/{pk}/forms``, if its meta
                               permissions make the users of the project owners or
                               managers of the form, unless ``transfer-project``
                               covers the move; a change to the ``created_by`` of a
                               form on ``/api/v1/forms/{pk}``, because the creator
                               is made an owner when the project's permissions
                               are applied to the form again
``share-project-admin``        a share of a project with the owner or manager role
                               through ``/api/v1/projects/{pk}/share``, unless each
                               user already has that role by a direct grant on the
                               project, its forms and its entity lists
``invite-project-admin``       an invitation to a project as owner or manager
                               through ``/api/v1/projects/{pk}/invitations``
``share-team-admin``           a share of a project with a team as owner or manager
                               through ``/api/v1/teams/{pk}/share``, or a team share
                               whose re-applied meta permissions make a user one; a
                               new member, through ``/api/v1/teams/{pk}/members``,
                               of a team that owns or manages a project or form,
                               directly or through the meta permissions of a form;
                               a move of a team to another organisation on
                               ``/api/v1/teams/{pk}``; a new or re-added member on
                               ``/api/v1/orgs/{org}/members`` or
                               ``/api/v2/orgs/{org}/members``, if the projects
                               shared with the member make them an owner or manager
``publish-data``               a change that makes the data of a form or project
                               public; a move of a private form into a public
                               project; a change or a deletion on
                               ``/api/v1/metadata`` that turns on the
                               ``public_link`` of a form; a new or changed
                               ``media`` row on ``/api/v1/metadata`` that links to
                               a form, dataview or entity list, because a user
                               who can read the media of the form can download
                               the linked data; a new dataview in a
                               public project, or a change to the project, columns or
                               query of a dataview there, over a form whose data
                               is not public; a new merged dataset in a public
                               project from such forms; a new link on
                               ``/api/v1/open-data``, or a change that reactivates
                               a link or points an active link at another form
``transfer-project``           a move of a project to another account by a change
                               to its ``owner``; a move of a form into the project
                               of another account through
                               ``/api/v1/projects/{pk}/forms``, or by a change to its
                               ``owner`` or ``project`` on ``/api/v1/forms/{pk}``; a
                               new merged dataset in the project of another account
                               from a form; a new merged dataset from a form that
                               another account owns, or keeps in its project. For
                               a form move, another account is one that does not
                               own the form or its current project. Thus, a move
                               out of an organisation project is gated, also if a
                               member owns the form
``authorize-oauth-app``        the approval of an OAuth application at
                               ``/o/authorize/``; the approval of a device at
                               ``/o/device-confirm/``; the registration of an
                               application under ``/o/applications/``, or a change
                               to any of its fields except its name
``form-require-auth``          ``require_auth`` turned off on ``/api/v1/forms/{pk}``
``disable-form-encryption``    the encryption of a form turned off with
                               ``enable_kms_encryption`` on ``/api/v1/forms/{pk}``.
                               A replacement of an encrypted form with an XML
                               form that has no public key gets **400**.
``org-two-factor-policy``      a change to ``two_factor_required_actions`` on
                               ``/api/v1/orgs/{org}`` or ``/api/v2/orgs/{org}``
``remove-org-admin``           the removal of an organisation owner or manager, or
                               a move to a lower role, on ``/api/v1/orgs/{org}/members``
                               or ``/api/v2/orgs/{org}/members``, also when the
                               member removes themselves; the removal of a member
                               from the Owners team on
                               ``/api/v1/teams/{pk}/members``; a rename, a move to
                               another organisation or the deletion of the Owners
                               team on ``/api/v1/teams/{pk}``; the removal of the
                               Owners team from a project, or a share that gives
                               it a role below manager there, through
                               ``/api/v1/teams/{pk}/share``; a change to the
                               ``username`` of an organisation on
                               ``/api/v1/profiles/{org}``; the deletion of the
                               organisation on ``/api/v1/orgs/{org}``,
                               ``/api/v2/orgs/{org}`` or
                               ``/api/v1/profiles/{org}``
=============================  ====================================================

The meta permissions of a form can turn an editor, data-entry or read-only
share into an owner or manager share. The ``share-*`` and ``invite-*`` gates
count the role that a share gives in the end. Thus, an editor share on such a
form gets the same gate as an owner share.

The token gates protect the replacement of a token. A replacement breaks each
integration that holds the old token. The gates do not hide the current
tokens. A signed-in session can still read the API token from
``GET /api/v1/user``. It can also read the ODK token from
``GET /api/v1/user/odk_token``.

Gate ``grant-org-admin`` together with the organisation gates. If you do not,
a stolen owner session can make the account of the attacker an owner. That
account then passes each gate with its own factor. For the same reason, gate
the four ``share-*`` and ``invite-*`` audiences together. Gate
``transfer-project`` with them.

The profile gates apply only if a value changes. Thus, a write of an unchanged
profile gets no challenge.

``STEP_UP["MODE"]`` sets where the user proves the factor:

-  ``local`` (default). Ona owns the factor. The ``dialect`` of the challenge
   is ``local-totp``.
-  ``federated``. An identity provider owns the factor. The ``dialect`` is
   ``oidc``. The provider returns to ``/api/v1/stepup/callback``. The callback
   checks the token against the ``STEP_UP`` block of the provider entry in
   ``OPENID_CONNECT_AUTH_SERVERS`` (see ona-oidc). The ``REDIRECT_URI`` of
   that block must point at this callback.

   If a browser opens the callback, it gets a page. The page posts
   ``{"type": "oidc-step-up", "verified": true, "grant": "..."}`` to its
   opener at ``STEP_UP_POPUP_ORIGIN``. Other callers get ``{"grant": "..."}``,
   or **403** ``step_up_failed`` with a ``reason``. ``start`` answers **400**
   with ``not_gated`` for an audience that is not gated. It answers **400**
   with ``not_federated`` in local mode.

   The callback matches the token to the signed-in user by email. By
   default, the address that matches must be the ``email`` claim of the
   token, and the token must set ``email_verified`` to true. That flag
   applies only to the ``email`` claim, so an address that matches through
   an ``emails`` list does not pass. If the check fails, the callback refuses
   the token with ``step_up_failed`` and reason ``email_unverified``. Without
   this check, an attacker who has the password of the user can sign in at
   the provider with an account that has the address of the user but not its
   proof. The attacker then passes step-up with their own factor.

   Set ``REQUIRE_VERIFIED_EMAIL`` to ``False`` in the ``STEP_UP`` block only
   if the provider proves that the user owns the address in a different way,
   or sends only the ``emails`` list. The ``CHECK_EMAIL_VERIFIED`` and
   ``REQUIRE_VERIFIED_EMAIL`` settings of the provider entry then apply, as
   they do for login.

   The callback refuses a token whose ``auth_time`` is before the start of
   the step-up. If the clock of the provider is behind the clock of this
   server, set ``AUTH_TIME_SKEW_SECONDS`` in the ``STEP_UP`` block to the
   difference in seconds. The default is 0. Each second lets a provider that
   ignores ``max_age=0`` use a session that is that much older.

   The provider sends the code and the state in the query of the callback.
   The error reports of OnaData replace their values, and the values of
   ``id_token`` and ``access_token``, while ``DEBUG`` is off. A deployment
   that sets ``DEFAULT_EXCEPTION_REPORTER`` or
   ``DEFAULT_EXCEPTION_REPORTER_FILTER`` must keep this behaviour.

   The state holds the id of the user who started the step-up. The callback
   refuses it for any other signed-in user with ``state_user_mismatch``. The
   state can be used once. The token must carry the nonce of that state, and
   its ``auth_time`` must not be before the start. The state is not bound to a
   browser session, because a client can start the step-up with an API token
   that has no session.

In local mode, the gate lets a user with no second factor through by default
(``STEP_UP["NO_FACTOR_POLICY"] = "skip_gate"``). With ``deny_prompt_enrol``,
the gate refuses such a user with ``enrol_required``. A federated deployment
cannot see the factors of its users, so it always sends a challenge.

An organisation can require a second factor for gated actions on the things
that it owns. The requirement has an effect only with ``skip_gate``. With
``deny_prompt_enrol``, the gate refuses a user with no second factor for each
gated action, and does not read the requirement. To set it, an owner sets
``two_factor_required_actions`` on ``/api/v1/orgs/{org}`` or
``/api/v2/orgs/{org}``. The value is a list of audiences, or ``["all"]``. The
value ``["all"]`` selects each audience that can touch a thing that an
organisation owns, and audiences that are added later.

An owner cannot list the account audiences. These are ``privacy-consent``,
``regenerate-api-key``, ``regenerate-odk-token``, ``change-email``,
``change-password``, ``change-username`` and ``authorize-oauth-app``. The
read-only field ``two_factor_action_choices`` lists the audiences that this
deployment gates and that an organisation can require. Only the owners and
managers of the organisation get these two fields. Only owners can change
them.

In local mode with ``skip_gate``, the gate then refuses a user with no second
factor, with **403** and ``"error": "enrol_required"``. The ``audience`` field
names the action that the organisation requires, and the ``organization``
field names the organisation. This occurs if the action touches a project,
form, team or setting that such an organisation owns. A transfer
counts the account that it leaves and the account that it goes to. A form can
have an owner that is not the owner of its project. Thus, a project change
also counts the owner of each form that it moves, makes public, or gives a new
owner or manager role on. A merged dataset shows the data of its source forms.
Thus, a change to a merged dataset also counts the owner of each source form,
and the owner of the project of that form. A dataview in a public project shows
its rows to all users. A dataview can read a form in a project of a different
account. Thus, when a project becomes public, the gate also counts the owner of
each form that a dataview in the project reads, and the owner of the project of
that form. This applies only to a form whose data is not public. A dataview
over a merged dataset reads the source forms of that dataset, so those forms
count too. A transfer moves the dataviews and merged datasets of the project.
Thus, a transfer also counts the owner of each form that they read, and the
owner of the project of that form, also if its data is public. A team change
counts the owners of each project and form that the team owns or manages. If
one of those forms is a merged dataset, the change also counts the owner of
each source form that is not deleted, and the owner of the project of that
form. This applies if a
user joins a team, if a team moves, or if a team gets new members. The roles of
the team go with it. A share with a team does not count the owner of a form on
which the team has the role already. A change to an organisation member counts
only the teams that the member is not in yet.

If a request makes more than one gated change, the gate refuses the request
if an organisation requires one of them. For each change, the gate counts
only the owners of the things that the change touches. For example, a user
who joins the Owners team becomes an owner of its organisation, and a manager
of each project that the team manages. Only the organisation of the team
counts for ``grant-org-admin``. The organisation of the team and the owners
of those projects count for ``share-team-admin``. The name of the team, not
its organisation, makes its members owners. A team that moves to an
organisation whose username starts that name keeps the name. Thus, a join
counts the organisation that the name gives for ``grant-org-admin``, and a
removal counts it for ``remove-org-admin``. A rename counts the organisation
of the old name for ``remove-org-admin``, and the organisation of the new
name for ``grant-org-admin``. Each requirement that is
not empty also covers ``org-two-factor-policy``, ``remove-org-admin``,
``transfer-project``, ``grant-org-admin``, ``share-project-admin``,
``share-form-admin``, ``share-team-admin`` and ``invite-project-admin``. The
stored ``two_factor_required_actions`` does not show these audiences. Thus,
without a factor, the members that a requirement binds cannot remove it or
remove the owners who have a factor. They also cannot move a project or form
into or out of the organisation, or merge another account's forms into a
dataset in one of its projects. They also cannot make another account an
owner or manager. That account could use its own factor to pass each gate. The
requirement applies only to actions that the deployment gates. A user with a
factor gets the usual challenge. Federated mode does not change.

The requirement does not cover the deletion of projects, forms or data. It
also does not cover the removal of a role from one project or one form.

The requirement stops a person who has only a token or a session of a member.
It does not stop a person who has the password of a member. The first
enrolment of a factor needs only the password. Thus, that person can enrol a
factor and then pass each gate. A requirement does not protect against a
stolen password.

The requirement applies only if OnaData manages the second factor and
``NO_FACTOR_POLICY`` is ``skip_gate``. OnaData manages the second factor in
local mode with ``ENABLE_TWO_FACTOR`` on. Then
``GET /api/v1/user/capabilities`` reports ``"orgTwoFactorRequirement": true``.
It also reports ``true`` with ``deny_prompt_enrol``, but there a requirement
has no effect, because the gate already refuses each user with no factor. If
it reports ``false``, the gate ignores a stored requirement,
``two_factor_action_choices`` is empty, and the server refuses a list that is
not empty with **400**. An owner can still send an empty list to remove an old
requirement.

.. raw:: html

	<pre class="prettyprint">GET /api/v1/user/capabilities</pre>

Returns the credential controls that apply on this deployment. A client can
then hide the controls that do not apply::

    {
        "password": {"change": true},
        "twoFactor": {
            "managedBy": "onadata",
            "enroll": true,
            "disable": true,
            "recoveryCodes": true,
            "verify": true
        },
        "identityProvider": "",
        "orgTwoFactorRequirement": true
    }

``orgTwoFactorRequirement`` is ``true`` if an organisation can require a
second factor on this deployment. Show the organisation setting
``two_factor_required_actions`` only if it is ``true``.

The startup checks report a step-up configuration that will not work as
intended. A WSGI server does not run the checks. Thus, the WSGI application
does not load if a step-up check, or the ona-oidc check of the ``STEP_UP``
block of the provider (``oidc.E003``), reports an error. uWSGI then answers
each request with an error. To make the process exit, set ``need-app = true``.
``manage.py check`` shows all results.

Step-up always uses the authorization code flow. Thus, ``oidc.E003``
reports a provider that has a ``STEP_UP`` block but no ``TOKEN_ENDPOINT``
that is an absolute http or https URL, also where login uses the implicit
flow. ``oidc.E003`` also reports an ``AUTHORIZATION_ENDPOINT`` that is not
an absolute http or https URL, such as ``/authorize``. Set both endpoints
on that provider before you upgrade, or the application does not start. A
``STEP_UP_POPUP_ORIGIN`` that is set but is not an http or https origin is
also ``oidc.E003``.

-  ``stepup.E001`` (error). ``STEP_UP`` is not a dict, or its ``ACTIONS`` is
   not a list of action names. Step-up then gates nothing.
-  ``stepup.E002`` (error). ``STEP_UP["ACTIONS"]`` names an action that no
   gate checks, in either mode. A misspelt action leaves the intended action
   ungated.
-  ``stepup.E003`` (error). In local mode with ``ENABLE_TWO_FACTOR`` on and
   ``skip_gate``, organisation actions are gated, but an audience that each
   requirement covers is not. These audiences are ``org-two-factor-policy``,
   ``remove-org-admin``, ``transfer-project``, ``grant-org-admin``,
   ``share-project-admin``, ``share-form-admin``, ``share-team-admin`` and
   ``invite-project-admin``. Thus, a user without a second factor can clear
   the two-factor requirement of an organisation, remove its owners, or move
   its projects and forms to an account that requires nothing. The user can
   also make another account an owner or manager, and that account can pass
   each gate with its own factor.
-  ``stepup.E004`` (error). Federated actions are gated, but no server in
   ``OPENID_CONNECT_AUTH_SERVERS`` has a ``STEP_UP`` block. Each gated action
   then answers **503**.
-  ``stepup.W001``. Actions are gated, but ``skip_gate`` lets users with no
   factor through.
-  ``stepup.W003``. ``STEP_UP["MODE"]`` is not ``local`` or ``federated``.
   Step-up then uses federated mode.
-  ``stepup.W004``. Actions are gated in local mode, but ``ENABLE_TWO_FACTOR``
   is off. Thus, no user can get a grant.
-  ``stepup.W005``. ``TWO_FACTOR_ENROLMENT_REQUIRES_PASSWORD`` is still set.
   The setting is removed and has no effect. The enrolment of a first device
   always needs the account password.
-  ``stepup.W006``. Federated actions are gated, but ``change-email`` is not.
   Step-up identifies the user by email, so an ungated email change can
   defeat each gate.
-  ``stepup.W007``. Federated step-up identifies the user by a field other
   than email. A user can change that field without step-up. A username
   binding does not cause the warning if ``change-username`` is gated.
-  ``stepup.W008``. ``STEP_UP["NO_FACTOR_POLICY"]`` is not ``skip_gate`` or
   ``deny_prompt_enrol``. Step-up then refuses users with no factor.
-  ``stepup.W009``. ``authorize-oauth-app`` is gated, but the OAuth pages
   cannot run a challenge. Thus, they refuse each approval that the gate
   challenges.
-  ``stepup.W010``. Federated actions are gated, but
   ``STEP_UP_POPUP_ORIGIN`` is not set. The callback page then cannot give a
   grant to a browser. This check looks only at whether the setting is set.
   A value that is set but is not an http or https origin, such as
   ``app.test``, is ona-oidc's ``oidc.E003``, which stops the start.

Sign in
-------

If a user has a factor, the login page at ``/account/login/`` asks for a
current code or a recovery code after the password step. Failed code entries
spend the same lockout allowance as failed passwords (``MAX_LOGIN_ATTEMPTS``
in ``LOCKOUT_TIME``). Thus, the second factor does not give a separate limit
for guesses.

Security events
---------------

The server records each change to the second factor. It writes these actions
to the security audit log:

-  ``two-factor-enrolled``. A user confirmed an authenticator.
-  ``two-factor-disabled``. A user removed the second factor.
-  ``two-factor-verification-failed``. A code check failed, on an endpoint
   above or on a code step of the login page.
-  ``two-factor-recovery-codes-generated``. A user replaced the recovery set.
-  ``two-factor-recovery-codes-viewed``. A user read the unspent set again.

It also records each decision of a step-up gate:

-  ``step-up-grant-spent``. A gated change used a grant.
-  ``step-up-grant-rejected``. A gated change sent a grant that was not
   valid, so the server asked for a new one.
-  ``step-up-enrol-required``. A gated change came from a user with no second
   factor, and ``NO_FACTOR_POLICY`` refused it.

The server sends an email to the account owner when a user enrols an
authenticator, disables two-factor, or replaces the recovery set. The owner
gets this email, whoever made the change.

Repeated failed code checks also alert the owner. The server sends one email
for each window after ``TWO_FACTOR_FAILURE_ALERT_THRESHOLD`` failures in
``TWO_FACTOR_FAILURE_ALERT_WINDOW`` seconds. The defaults are 10 and 1800. A
threshold of 0 disables the alert. The log entries and the emails record
events only. They never contain codes, secrets or grants.

Deployment settings
-------------------

-  ``ENABLE_TWO_FACTOR``. Turns on each endpoint above. Default ``False``.
-  ``TWO_FACTOR_STEP_UP_AUDIENCES``. More operations that ``verify`` can make
   a grant for, in addition to each audience above. Default empty.
-  ``STEP_UP_GRANT_TTL``. The lifetime of a grant in seconds. Default 300.
-  ``STEP_UP``. Holds ``ACTIONS``, ``MODE`` and ``NO_FACTOR_POLICY``, as
   described above.
-  ``STEP_UP_POPUP_ORIGIN``. The origin that the federated callback page
   posts the grant to. A browser needs it to complete a federated step-up.
-  ``STEP_UP_IDP_NAME``. The provider name that ``capabilities`` reports as
   ``identityProvider``.
-  ``EU_CONSENT_METADATA_PATH``. The keys that lead to the consent record in
   profile ``metadata``. Default ``("eu_citizen_consent",)``.
-  ``CORS_ALLOW_HEADERS``. Includes ``x-step-up-grant`` by default. If a
   deployment overrides it, keep that header for browser callers on another
   origin.
-  ``TWO_FACTOR_FAILURE_ALERT_THRESHOLD`` / ``TWO_FACTOR_FAILURE_ALERT_WINDOW``.
   The alert for repeated failures, as described above.
-  ``TWO_FACTOR_REMEMBER_COOKIE_AGE``. How long "don't ask again on this
   device" lasts at login. To ask for the factor at each sign-in, unset it.

The cache holds the grants, the lockout counters and the repeated-failure
counters. Thus, the deployment must use a cache that all workers share (Redis
or memcached). A per-process cache splits all three and makes them weaker.

# -*- coding: utf-8 -*-
"""Tests for onadata.libs.stepup.sentry."""

from django.test import SimpleTestCase

from onadata.libs.stepup.sentry import FILTERED, scrub_step_up_secrets


def _event(**request):
    return {"message": "boom", "request": request}


class ScrubStepUpSecretsTestCase(SimpleTestCase):
    """The before_send hook drops step-up secrets and keeps everything else."""

    def test_grant_header_is_filtered_in_any_case(self):
        """The grant header is filtered whatever its case; others are kept."""
        event = _event(
            headers={"x-step-up-grant": "live-grant", "Accept": "application/json"}
        )
        result = scrub_step_up_secrets(event, {})
        self.assertEqual(result["request"]["headers"]["x-step-up-grant"], FILTERED)
        self.assertEqual(result["request"]["headers"]["Accept"], "application/json")

    def test_secret_query_values_are_filtered(self):
        """code, state and grant in the query string are filtered."""
        event = _event(query_string="code=123456&state=abc&grant=g&page=2")
        result = scrub_step_up_secrets(event, {})
        query = result["request"]["query_string"]
        for secret in ("123456", "abc", "=g&"):
            self.assertNotIn(secret, query)
        self.assertIn("page=2", query)

    def test_secret_body_values_are_filtered(self):
        """code, state and grant in a parsed body are filtered."""
        event = _event(data={"code": "123456", "grant": "g", "name": "kept"})
        result = scrub_step_up_secrets(event, {})
        self.assertEqual(
            result["request"]["data"],
            {"code": FILTERED, "grant": FILTERED, "name": "kept"},
        )

    def test_event_without_secrets_is_unchanged(self):
        """An event with no request, or with a raw body, passes through as is."""
        plain = {"message": "boom"}
        raw = _event(headers={"Accept": "*/*"}, data="raw body", query_string="")
        self.assertEqual(scrub_step_up_secrets(plain, {}), {"message": "boom"})
        self.assertEqual(
            scrub_step_up_secrets(raw, {}),
            _event(headers={"Accept": "*/*"}, data="raw body", query_string=""),
        )

    def test_secret_frame_locals_are_filtered(self):
        """Sentry sends the local variables of each frame of an error."""
        frame = {
            "function": "callback",
            "vars": {
                "code": "c-1",
                "state": "s-1",
                "grant": "g-1",
                "step_up_grant": "g-2",
                "presented": "g-3",
                "auth_server": "kc",
            },
        }
        event = {
            "exception": {"values": [{"stacktrace": {"frames": [frame]}}]},
            "threads": {"values": [{"stacktrace": {"frames": [frame]}}]},
            "request": {"headers": {"X-Step-Up-Grant": "g-3"}},
        }

        scrubbed = scrub_step_up_secrets(event, None)

        for section in ("exception", "threads"):
            frame_vars = scrubbed[section]["values"][0]["stacktrace"]["frames"][0][
                "vars"
            ]
            self.assertEqual(
                frame_vars,
                {
                    "code": FILTERED,
                    "state": FILTERED,
                    "grant": FILTERED,
                    "step_up_grant": FILTERED,
                    "presented": FILTERED,
                    "auth_server": "kc",
                },
            )
        self.assertEqual(frame["vars"]["code"], "c-1")

    def test_frames_are_filtered_without_a_request(self):
        """An error outside a request, as in a task, has no request part."""
        event = {
            "exception": {
                "values": [
                    {"stacktrace": {"frames": [{"vars": {"grant": "g-1", "n": 1}}]}}
                ]
            }
        }

        scrubbed = scrub_step_up_secrets(event, None)

        self.assertEqual(
            scrubbed["exception"]["values"][0]["stacktrace"]["frames"][0]["vars"],
            {"grant": FILTERED, "n": 1},
        )

    def test_nested_and_repr_secrets_are_filtered(self):
        """Sentry sends a QueryDict as its repr, and a dict local as a dict.
        Secrets inside them, and their values elsewhere, are hidden."""
        code, state, nonce = "c-1234567890", "s-1234567890", "n-1234567890"
        frame = {
            "vars": {
                "params": f"<QueryDict: {{'code': ['{code}'], 'state': ['{state}']}}>",
                "claims": {"nonce": nonce, "sub": "user-1"},
                "state": state,
                "key": f":1:oidc:step-up:{state}",
            }
        }
        event = {
            "exception": {"values": [{"stacktrace": {"frames": [frame]}}]},
            "request": {"data": {"session_state": "ss-1234567890", "next": "/x"}},
            "breadcrumbs": {
                "values": [
                    {"category": "redis", "message": f"GET :1:oidc:step-up:{state}"},
                    {"category": "query", "message": "SELECT 1"},
                ]
            },
        }

        scrubbed = scrub_step_up_secrets(event, None)

        text = repr(scrubbed)
        for secret in (code, state, nonce, "ss-1234567890"):
            self.assertNotIn(secret, text)
        frame_vars = scrubbed["exception"]["values"][0]["stacktrace"]["frames"][0][
            "vars"
        ]
        self.assertEqual(frame_vars["claims"]["sub"], "user-1")
        self.assertEqual(scrubbed["request"]["data"]["next"], "/x")
        self.assertEqual(scrubbed["breadcrumbs"]["values"][1]["message"], "SELECT 1")
        self.assertIn(state, repr(event))

    def test_totp_secrets_in_frames_are_filtered(self):
        """A database error in TOTP verify sends the seed and the code."""
        frame = {
            "vars": {
                "key": "b'\\x01seed-bytes'",
                "token": "528258",
                "func_args": {"token": "528258"},
                "step": 30,
            }
        }
        event = {"exception": {"values": [{"stacktrace": {"frames": [frame]}}]}}

        scrubbed = scrub_step_up_secrets(event, None)

        self.assertNotIn("seed-bytes", repr(scrubbed))
        self.assertNotIn("528258", repr(scrubbed))
        self.assertEqual(
            scrubbed["exception"]["values"][0]["stacktrace"]["frames"][0]["vars"][
                "step"
            ],
            30,
        )

    def test_a_short_word_value_is_not_hidden_elsewhere(self):
        """Only secret-sized values are looked for in other text."""
        event = {
            "message": "form published today",
            "extra": {"state": "published"},
        }

        scrubbed = scrub_step_up_secrets(event, None)

        self.assertEqual(scrubbed["message"], "form published today")
        self.assertEqual(scrubbed["extra"]["state"], FILTERED)

    def test_a_state_record_written_to_redis_is_filtered(self):
        """With ``send_default_pii``, Sentry's Redis integration puts the
        command's values in the breadcrumb, after the key."""
        record = (
            "b'\\x80\\x05\\x95code_verifier\\x94\\x8c+verifier-abcdefghijklmnop"
            "\\x94\\x8c\\x05nonce\\x94\\x8c\\x16nonce-abcdefghijklmnop'"
        )
        crumb = {
            "category": "redis",
            "message": f"SET ':1:oidc:step-up:st4te-abcdefghijklmnop' {record} 600",
        }

        scrubbed = scrub_step_up_secrets({"breadcrumbs": {"values": [crumb]}}, None)

        message = scrubbed["breadcrumbs"]["values"][0]["message"]
        self.assertEqual(message, f"SET ':1:oidc:step-up:{FILTERED}")
        self.assertIn("verifier-abcdefghijklmnop", crumb["message"])

    def test_a_state_record_is_filtered_when_the_state_is_also_found(self):
        """A state found under a hidden name elsewhere in the event is hidden
        in the key too. The record after the key is still hidden."""
        state = "st4te-abcdefghijklmnop"
        crumb = {
            "category": "redis",
            "message": f"SET ':1:oidc:step-up:{state}' b'verifier-abcdefghijklmnop'",
        }
        event = {"breadcrumbs": {"values": [crumb]}, "extra": {"state": state}}

        scrubbed = scrub_step_up_secrets(event, None)

        message = scrubbed["breadcrumbs"]["values"][0]["message"]
        self.assertEqual(message, f"SET ':1:oidc:step-up:{FILTERED}")
        self.assertNotIn("verifier-abcdefghijklmnop", repr(scrubbed))

    def test_a_state_record_with_a_newline_is_filtered(self):
        """A pickled record can hold a newline. The text after it is hidden
        too."""
        crumb = {
            "category": "redis",
            "message": (
                "SET ':1:oidc:step-up:st4te-abcdefghijklmnop' b'\\x80\n"
                "verifier-abcdefghijklmnop'"
            ),
        }

        scrubbed = scrub_step_up_secrets({"breadcrumbs": {"values": [crumb]}}, None)

        message = scrubbed["breadcrumbs"]["values"][0]["message"]
        self.assertEqual(message, f"SET ':1:oidc:step-up:{FILTERED}")

    def test_a_redis_span_of_a_transaction_is_filtered(self):
        """Set as ``before_send_transaction``, the hook hides the state in the
        description and the data of a Redis span."""
        key = ":1:oidc:step-up:st4te-abcdefghijklmnop"
        span = {
            "op": "db.redis",
            "description": f"SET '{key}' [Filtered] 'nx' True",
            "data": {"cache.key": [key], "redis.key": key},
            "tags": {"redis.key": key},
        }
        event = {"type": "transaction", "spans": [span]}

        scrubbed = scrub_step_up_secrets(event, None)

        self.assertNotIn("st4te-abcdefghijklmnop", repr(scrubbed))
        scrubbed_span = scrubbed["spans"][0]
        self.assertEqual(
            scrubbed_span["data"]["cache.key"], [f":1:oidc:step-up:{FILTERED}"]
        )
        self.assertEqual(scrubbed_span["op"], "db.redis")

    def test_a_found_secret_is_hidden_wherever_it_occurs(self):
        """Sentry quotes frame strings and keeps the header's case. A secret
        found under a hidden name is also hidden in other text."""
        state = "st4te-abcdefghijklmnop"
        event = {
            "request": {"headers": {"X-Step-Up-Grant": "grant-abcdefghijklmnop"}},
            "exception": {
                "values": [
                    {
                        "value": f"no entry for {state}",
                        "stacktrace": {"frames": [{"vars": {"State": f"'{state}'"}}]},
                    }
                ]
            },
            "logentry": {"message": f"lookup {state} failed"},
        }

        scrubbed = scrub_step_up_secrets(event, None)

        self.assertNotIn(state, repr(scrubbed))
        self.assertNotIn("grant-abcdefghijklmnop", repr(scrubbed))
        self.assertEqual(
            scrubbed["exception"]["values"][0]["value"], f"no entry for {FILTERED}"
        )

    def test_common_names_are_hidden_only_where_they_occur(self):
        """A form id under ``key`` is hidden as that variable, but stays
        readable in the message."""
        id_string = "transportation_2011_07_25"
        event = {
            "message": f"form {id_string} failed; grant_type authorization_code",
            "extra": {"key": id_string, "grant_type": "authorization_code"},
        }

        scrubbed = scrub_step_up_secrets(event, None)

        self.assertEqual(
            scrubbed["message"],
            f"form {id_string} failed; grant_type authorization_code",
        )
        self.assertEqual(scrubbed["extra"]["key"], FILTERED)

    def test_sensitive_variables_arguments_are_filtered(self):
        """Sentry sends ``func_args`` as a list of argument reprs."""
        frame = {"vars": {"func_args": ["<Device: 1>", "'742913'"], "self": "x"}}
        event = {"exception": {"values": [{"stacktrace": {"frames": [frame]}}]}}

        scrubbed = scrub_step_up_secrets(event, None)

        self.assertNotIn("742913", repr(scrubbed))
        self.assertEqual(
            scrubbed["exception"]["values"][0]["stacktrace"]["frames"][0]["vars"][
                "self"
            ],
            "x",
        )

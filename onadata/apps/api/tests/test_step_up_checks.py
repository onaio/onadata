"""System checks for the step-up enforced-audience setting."""

from django.core.checks.registry import registry
from django.test import SimpleTestCase, override_settings

from onadata.apps.api.checks import step_up_enforced_check

GATED = "regenerate-api-key"


def _cache(backend):
    return {"default": {"BACKEND": f"django.core.cache.backends.{backend}"}}


SHARED = _cache("redis.RedisCache")


class StepUpEnforcedCheckTestCase(SimpleTestCase):
    """A listed audience needs a known route, a shared cache and two-factor."""

    def test_the_check_is_registered(self):
        """An unregistered check never runs in ``migrate`` or ``check``."""
        self.assertIn(step_up_enforced_check, registry.get_checks())

    def test_each_misconfiguration_is_reported(self):
        """Each list that cannot work gets its own message, and only errors
        stop ``migrate``."""
        cases = [
            ("nothing listed", frozenset(), _cache("dummy.DummyCache"), False, []),
            ("ready", {GATED}, SHARED, True, []),
            ("a list", [GATED], SHARED, True, []),
            ("unknown audience", {GATED, "disable"}, SHARED, True, ["api.E006"]),
            ("dummy cache", {GATED}, _cache("dummy.DummyCache"), True, ["api.E007"]),
            ("local memory", {GATED}, _cache("locmem.LocMemCache"), True, ["api.W001"]),
            (
                "file cache",
                {GATED},
                _cache("filebased.FileBasedCache"),
                True,
                ["api.W001"],
            ),
            ("two-factor off", {GATED}, SHARED, False, ["api.W002"]),
            ("a string", GATED, SHARED, True, ["api.E008"]),
            ("None", None, SHARED, True, ["api.E008"]),
            ("a non-string item", {GATED, 1}, SHARED, True, ["api.E008"]),
            ("an iterator", iter([GATED]), SHARED, True, ["api.E008"]),
        ]
        for label, enforced, caches, two_factor, expected in cases:
            with (
                self.subTest(label),
                override_settings(
                    TWO_FACTOR_STEP_UP_ENFORCED=enforced,
                    CACHES=caches,
                    ENABLE_TWO_FACTOR=two_factor,
                ),
            ):
                messages = step_up_enforced_check(None)
                self.assertEqual([message.id for message in messages], expected)
                for message in messages:
                    self.assertEqual(
                        message.is_serious(), message.id.startswith("api.E")
                    )

    @override_settings(
        TWO_FACTOR_STEP_UP_ENFORCED={GATED, ""}, CACHES=SHARED, ENABLE_TWO_FACTOR=True
    )
    def test_an_empty_audience_name_is_shown(self):
        """An empty name from a split setting must be visible in the message."""
        messages = step_up_enforced_check(None)
        self.assertEqual([message.id for message in messages], ["api.E006"])
        self.assertIn("''", messages[0].msg)

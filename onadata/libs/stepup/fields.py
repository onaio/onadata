# -*- coding: utf-8 -*-
"""Read step-up request parameters."""


def str_field(params, name: str) -> str:
    """A stripped string field. An integer, such as a TOTP code sent as a JSON
    number, reads as its digits. Any other value that is not a string, such as
    null, a bool, a list or an object, counts as absent."""
    value = params.get(name)
    if isinstance(value, int) and not isinstance(value, bool):
        return str(value)
    return value.strip() if isinstance(value, str) else ""

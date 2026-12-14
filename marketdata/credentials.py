"""The names of SmartAPI's secrets and the placeholder rule, apart from the provider, so config (and the read API through it) can
name them without importing an HTTP client."""

CREDENTIALS = ("ANGEL_API_KEY", "ANGEL_CLIENT_CODE", "ANGEL_MPIN", "ANGEL_TOTP_SECRET")


def unset(value: str | None) -> bool:
    """None, blank, or still a <placeholder>: starts with < and ends with > (a real secret may start with <)."""
    text = (value or "").strip()
    return not text or (text.startswith("<") and text.endswith(">"))

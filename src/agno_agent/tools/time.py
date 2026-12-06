"""Current date and time tool with IANA time zone support."""

from __future__ import annotations

from datetime import UTC, datetime, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def get_current_time(time_zone: str | None = None) -> dict[str, str]:
    """Get the current date and time.

    Args:
        time_zone: Optional IANA time zone name such as ``America/New_York`` or
            ``Asia/Tokyo``. Defaults to ``UTC`` when omitted or invalid.

    Returns:
        Dictionary with ISO-8601 timestamp, formatted local time, and resolved time zone.
    """
    requested = (time_zone or "").strip()
    zone_name = "UTC"
    tz: tzinfo = UTC

    if requested:
        try:
            tz = ZoneInfo(requested)
            zone_name = requested
        except (ZoneInfoNotFoundError, ValueError):
            tz = UTC
            zone_name = "UTC"

    now = datetime.now(tz)
    return {
        "iso": now.isoformat(),
        "local": now.strftime("%A, %B %d, %Y at %I:%M %p %Z"),
        "time_zone": zone_name,
    }

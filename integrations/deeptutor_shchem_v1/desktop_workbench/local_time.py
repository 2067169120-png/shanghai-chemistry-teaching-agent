"""Human-readable local times for workbench lists. Stored timestamps stay unchanged."""

from datetime import date, datetime


def local_timestamp(value: object, *, short: bool = False, seconds: bool = False) -> str:
    """Convert offset-aware ISO records. Never guess a timezone or time for legacy dates."""
    if not isinstance(value, str) or not value.strip():
        return ""
    value = value.strip()
    try:
        if len(value) == 10:
            return date.fromisoformat(value).isoformat()
        if len(value) < 16 or value[10] not in "T ":
            return "时间待核对"
        stamp = datetime.fromisoformat(value)
        if stamp.tzinfo is not None:
            stamp = stamp.astimezone()
        day = stamp.date().isoformat()
        return (day[5:] if short else day) + stamp.strftime(" %H:%M:%S" if seconds else " %H:%M")
    except (ValueError, OverflowError, OSError):
        return "时间待核对"

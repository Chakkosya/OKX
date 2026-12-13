from datetime import UTC, datetime
from zoneinfo import ZoneInfo

SHANGHAI = ZoneInfo("Asia/Shanghai")


def beijing_time(value):
    """Format audit timestamps in Beijing time, leaving the stored instant unchanged."""
    if value is None or value == "":
        return ""
    if isinstance(value, str) and value.isdigit() and len(value) in (10, 13):
        value = int(value)
    if isinstance(value, (int, float)):
        stamp = datetime.fromtimestamp(value / 1000 if value >= 1e12 else value, UTC)
    else:
        try:
            if "/" in value:
                stamp = datetime.strptime(value, "%Y/%m/%d %H:%M:%S").replace(tzinfo=SHANGHAI)
            else:
                stamp = datetime.fromisoformat(value)
        except ValueError:
            return ""
        if stamp.tzinfo is None:
            stamp = stamp.replace(tzinfo=UTC)
    return stamp.astimezone(SHANGHAI).strftime("%Y/%m/%d %H:%M:%S")

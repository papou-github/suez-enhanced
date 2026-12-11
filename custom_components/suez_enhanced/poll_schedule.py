"""Daily polling schedule in Home Assistant local time."""
from datetime import datetime, time, timedelta, timezone

DEFAULT_RESUME_TIME = "06:00:00"


def next_check(now: datetime, confirmed: bool, resume_time: str = DEFAULT_RESUME_TIME) -> datetime:
    """Return UTC deadline, accounting for local daylight-saving transitions."""
    utc_now = now.astimezone(timezone.utc)
    if not confirmed:
        return utc_now + timedelta(hours=1)
    try:
        resume = time.fromisoformat(resume_time)
        if resume.tzinfo is not None:
            raise ValueError("Local time required")
    except (ValueError, TypeError):
        resume = time.fromisoformat(DEFAULT_RESUME_TIME)
    tomorrow = now.date() + timedelta(days=1)
    return datetime.combine(tomorrow, resume, tzinfo=now.tzinfo).astimezone(timezone.utc)

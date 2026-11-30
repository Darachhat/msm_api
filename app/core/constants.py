from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

DATE_FORMAT       = '%Y-%m-%d'
CONTENT_TYPE_JSON = 'application/json'

PHNOM_PENH_TZ : ZoneInfo = ZoneInfo('Asia/Phnom_Penh')
UTC_TZ                   = timezone.utc


def utc_now_naive() -> datetime:
    """Return current UTC timestamp (naive, matching PostgreSQL timestamp without time zone)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def phnom_penh_day_utc_bounds(start: date, end: date | None = None) -> tuple[datetime, datetime]:
    """Convert Cambodia (UTC+7) calendar day(s) to naive UTC [start, end] bounds for DB queries."""
    end_d = end or start
    start_utc = datetime.combine(start, time.min, tzinfo=PHNOM_PENH_TZ).astimezone(UTC_TZ).replace(tzinfo=None)
    end_utc   = datetime.combine(end_d, time.max, tzinfo=PHNOM_PENH_TZ).astimezone(UTC_TZ).replace(tzinfo=None)
    return start_utc, end_utc


def utc_to_phnom_penh_date(dt: datetime | date) -> date:
    """Convert a naive UTC datetime (or date) to a Cambodia (UTC+7) calendar date."""
    if isinstance(dt, datetime):
        aware = dt.replace(tzinfo=UTC_TZ) if dt.tzinfo is None else dt
        return aware.astimezone(PHNOM_PENH_TZ).date()
    return dt


def to_naive_utc(dt: datetime | date | None) -> datetime | None:
    """Normalize an aware/naive datetime or date (treated as UTC+7 start of day) to naive UTC."""
    if dt is None:
        return None
    if isinstance(dt, datetime):
        return dt.astimezone(UTC_TZ).replace(tzinfo=None) if dt.tzinfo is not None else dt
    return datetime.combine(dt, time.min, tzinfo=PHNOM_PENH_TZ).astimezone(UTC_TZ).replace(tzinfo=None)


def _parse_hhmm(hhmm: str | None) -> time:
    try:
        h, m = (hhmm or '00:00').strip().split(':')
        return time(int(h), int(m))
    except Exception:
        return time(0, 0)


def phnom_penh_cutoff_utc_bounds(
    start: date,
    end: date | None = None,
    day_start_time: str = '00:00',
) -> tuple[datetime, datetime]:
    """
    Return naive UTC [start_inclusive, end_exclusive) bounds for Cambodia (UTC+7) report days.
    Example: start=2026-11-28, end=2026-11-28, day_start_time='07:30'
      -> [2026-11-28 00:30 UTC, 2026-11-29 00:30 UTC)
    """
    cutoff = _parse_hhmm(day_start_time)
    end_d = (end or start) + timedelta(days=1)
    start_utc = datetime.combine(start, cutoff, tzinfo=PHNOM_PENH_TZ).astimezone(UTC_TZ).replace(tzinfo=None)
    end_utc = datetime.combine(end_d, cutoff, tzinfo=PHNOM_PENH_TZ).astimezone(UTC_TZ).replace(tzinfo=None)
    return start_utc, end_utc


def utc_to_phnom_penh_report_date(dt: datetime | date, day_start_time: str = '00:00') -> date:
    """Map a naive UTC timestamp to its Cambodia (UTC+7) report date using day_start_time."""
    if isinstance(dt, datetime):
        aware = dt.replace(tzinfo=UTC_TZ) if dt.tzinfo is None else dt
        local = aware.astimezone(PHNOM_PENH_TZ)
        cutoff = _parse_hhmm(day_start_time)
        return (local - timedelta(hours=cutoff.hour, minutes=cutoff.minute)).date()
    return dt


REDACTED_HEADER_KEYS = frozenset({
    'authorization'
    , 'proxy-authorization'
    , 'cookie'
    , 'set-cookie'
    , 'x-api-key'
    , 'x-secret'
    , 'token'
})

REDACTED_BODY_KEYS = frozenset({
    'password'
    , 'current_password'
    , 'new_password'
    , 'password_hash'
    , 'secret'
    , 'access_token'
    , 'refresh_token'
})

ALLOWED_SIGNATURE_MIMES = frozenset({
    'image/png'
    , 'image/jpeg'
    , 'image/webp'
})

ALLOWED_SIGNATURE_EXTS = frozenset({
    '.png'
    , '.jpg'
    , '.jpeg'
    , '.webp'
})

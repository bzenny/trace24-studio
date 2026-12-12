"""UTC time normalization, temporal windows (24h / 7d), and exchange session awareness."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

UTC = timezone.utc
DEFAULT_TIMEZONE = "Asia/Manila"
US_EASTERN = ZoneInfo("America/New_York")

RETENTION_DAYS = 7
WINDOW_PRIMARY_HOURS = 24
WINDOW_CONTEXT_DAYS = 7

# US Equity Market (NYSE/NASDAQ) observance holidays (2025-2027)
US_EQUITY_HOLIDAYS: set[date] = {
    # 2025
    date(2025, 1, 1), date(2025, 1, 20), date(2025, 2, 17), date(2025, 4, 18),
    date(2025, 5, 26), date(2025, 6, 19), date(2025, 7, 4), date(2025, 9, 1),
    date(2025, 11, 27), date(2025, 12, 25),
    # 2026
    date(2026, 1, 1), date(2026, 1, 19), date(2026, 2, 16), date(2026, 4, 3),
    date(2026, 5, 25), date(2026, 6, 19), date(2026, 7, 3), date(2026, 9, 7),
    date(2026, 11, 26), date(2026, 12, 25),
    # 2027
    date(2027, 1, 1), date(2027, 1, 18), date(2027, 2, 15), date(2027, 3, 26),
    date(2027, 5, 31), date(2027, 6, 18), date(2027, 7, 5), date(2027, 9, 6),
    date(2027, 11, 25), date(2027, 12, 24),
}


def utc_now() -> datetime:
    """Return current timezone-aware UTC datetime."""
    return datetime.now(UTC)


def to_iso(dt: datetime | None) -> str | None:
    """Serialize a datetime to canonical UTC ISO-8601 string with Z suffix."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def parse_iso(value: str | None) -> datetime | None:
    """Parse an ISO-8601 timestamp string into a timezone-aware UTC datetime."""
    if not value:
        return None
    cleaned = value.strip()
    if cleaned.endswith("Z"):
        cleaned = cleaned[:-1] + "+00:00"
    dt = datetime.fromisoformat(cleaned)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def local_date_str(now: datetime | None = None, tz_name: str = DEFAULT_TIMEZONE) -> str:
    """Return YYYYMMDD date string in the owner's configured timezone."""
    ref = (now or utc_now()).astimezone(ZoneInfo(tz_name))
    return ref.strftime("%Y%m%d")


def compute_expiration(reference: datetime | None = None, days: int = RETENTION_DAYS) -> datetime:
    """Compute strict rolling retention expiration timestamp (hard-capped at 7 days)."""
    effective_days = min(max(1, days), RETENTION_DAYS)
    base = reference or utc_now()
    if base.tzinfo is None:
        base = base.replace(tzinfo=UTC)
    return base.astimezone(UTC) + timedelta(days=effective_days)


@dataclass(frozen=True)
class TemporalWindows:
    """Operating temporal windows: Primary (24h) and Context (7d)."""

    reference_time: datetime
    primary_start: datetime
    primary_end: datetime
    context_start: datetime
    context_end: datetime
    retention_cutoff: datetime

    def to_dict(self) -> dict[str, str]:
        return {
            "reference_time": to_iso(self.reference_time) or "",
            "primary_start": to_iso(self.primary_start) or "",
            "primary_end": to_iso(self.primary_end) or "",
            "context_start": to_iso(self.context_start) or "",
            "context_end": to_iso(self.context_end) or "",
            "retention_cutoff": to_iso(self.retention_cutoff) or "",
        }


def build_temporal_windows(now: datetime | None = None) -> TemporalWindows:
    """Construct Primary (24h) and Context (7d) windows anchored at `now`."""
    ref = (now or utc_now()).astimezone(UTC)
    return TemporalWindows(
        reference_time=ref,
        primary_start=ref - timedelta(hours=WINDOW_PRIMARY_HOURS),
        primary_end=ref,
        context_start=ref - timedelta(days=WINDOW_CONTEXT_DAYS),
        context_end=ref,
        retention_cutoff=ref - timedelta(days=RETENTION_DAYS),
    )


def get_market_session_status(
    asset_class: str,
    now: datetime | None = None,
    exchange_tz: str = "America/New_York",
    extra_holidays: set[date] | None = None,
) -> dict[str, object]:
    """Return canonical session status (`open|closed|pre|post|continuous`) plus context note.

    Closed exchange sessions (weekends, holidays, overnight) are explicitly marked
    `is_closed_expected=True` so they are never misinterpreted as missing data.
    """
    ref = (now or utc_now()).astimezone(UTC)
    normalized = asset_class.lower().strip()

    if normalized == "crypto":
        return {
            "session_status": "continuous",
            "detail": "continuous_24_7",
            "is_trading_open": True,
            "is_closed_expected": False,
            "exchange_tz": "UTC",
            "local_time": to_iso(ref),
            "note": "Continuous 24/7 cryptocurrency market.",
        }

    tz = ZoneInfo(exchange_tz)
    local_dt = ref.astimezone(tz)
    local_d = local_dt.date()
    local_t = local_dt.time()
    holidays = US_EQUITY_HOLIDAYS | (extra_holidays or set())

    if local_d in holidays:
        return {
            "session_status": "closed",
            "detail": "holiday",
            "is_trading_open": False,
            "is_closed_expected": True,
            "exchange_tz": exchange_tz,
            "local_time": local_dt.isoformat(timespec="seconds"),
            "note": "Scheduled exchange holiday — absence of intraday prints is expected.",
        }

    if local_dt.weekday() >= 5:
        return {
            "session_status": "closed",
            "detail": "weekend",
            "is_trading_open": False,
            "is_closed_expected": True,
            "exchange_tz": exchange_tz,
            "local_time": local_dt.isoformat(timespec="seconds"),
            "note": "Exchange weekend closure — prior session close is expected.",
        }

    if time(4, 0) <= local_t < time(9, 30):
        return {
            "session_status": "pre",
            "detail": "pre_market",
            "is_trading_open": True,
            "is_closed_expected": False,
            "exchange_tz": exchange_tz,
            "local_time": local_dt.isoformat(timespec="seconds"),
            "note": "US equity pre-market session (thinner liquidity).",
        }

    if time(9, 30) <= local_t < time(16, 0):
        return {
            "session_status": "open",
            "detail": "regular_session",
            "is_trading_open": True,
            "is_closed_expected": False,
            "exchange_tz": exchange_tz,
            "local_time": local_dt.isoformat(timespec="seconds"),
            "note": "US equity regular session open.",
        }

    if time(16, 0) <= local_t < time(20, 0):
        return {
            "session_status": "post",
            "detail": "after_hours",
            "is_trading_open": True,
            "is_closed_expected": False,
            "exchange_tz": exchange_tz,
            "local_time": local_dt.isoformat(timespec="seconds"),
            "note": "US equity after-hours session (thinner liquidity).",
        }

    return {
        "session_status": "closed",
        "detail": "overnight",
        "is_trading_open": False,
        "is_closed_expected": True,
        "exchange_tz": exchange_tz,
        "local_time": local_dt.isoformat(timespec="seconds"),
        "note": "Exchange overnight closure — prior session close is expected.",
    }


def evaluate_freshness(
    data_as_of: datetime | None,
    asset_class: str,
    freshness_limit_minutes: int,
    now: datetime | None = None,
) -> dict[str, object]:
    """Determine honest freshness status accounting for exchange closures vs 24/7 crypto."""
    ref = (now or utc_now()).astimezone(UTC)
    if data_as_of is None:
        return {
            "status": "missing",
            "is_stale": True,
            "age_minutes": None,
            "limit_minutes": freshness_limit_minutes,
            "note": "Timestamp missing; data cannot be verified as fresh.",
        }

    dt = data_as_of.astimezone(UTC)
    age_minutes = max(0.0, (ref - dt).total_seconds() / 60.0)
    session = get_market_session_status(asset_class, now=ref)

    # For EOD equity data or closed exchange sessions (weekend/holiday/overnight),
    # allow up to 96 hours (e.g. long holiday weekend) before marking stale.
    if asset_class == "equity" and (session["is_closed_expected"] or freshness_limit_minutes >= 1440):
        effective_limit = max(freshness_limit_minutes, 96 * 60)
        is_stale = age_minutes > effective_limit
        return {
            "status": "stale" if is_stale else "fresh",
            "is_stale": is_stale,
            "age_minutes": round(age_minutes, 1),
            "limit_minutes": effective_limit,
            "note": (
                f"Equity data is {round(age_minutes / 60.0, 1)}h old "
                f"(session={session['detail']}, limit={round(effective_limit / 60.0, 1)}h)."
            ),
        }

    is_stale = age_minutes > freshness_limit_minutes
    return {
        "status": "stale" if is_stale else "fresh",
        "is_stale": is_stale,
        "age_minutes": round(age_minutes, 1),
        "limit_minutes": freshness_limit_minutes,
        "note": f"Data age {round(age_minutes, 1)}m vs freshness limit {freshness_limit_minutes}m.",
    }


def trading_sessions_elapsed(start: datetime, end: datetime) -> int:
    """Count completed US equity trading sessions strictly after `start` up to `end`."""
    if end <= start:
        return 0
    s_et = start.astimezone(US_EASTERN)
    e_et = end.astimezone(US_EASTERN)
    cur = s_et.date() + timedelta(days=1)
    end_d = e_et.date()
    count = 0
    while cur <= end_d:
        if cur.weekday() < 5 and cur not in US_EQUITY_HOLIDAYS:
            # Count today only if past 16:00 ET or strictly before end_d
            if cur < end_d or e_et.time() >= time(16, 0):
                count += 1
        cur += timedelta(days=1)
    return count

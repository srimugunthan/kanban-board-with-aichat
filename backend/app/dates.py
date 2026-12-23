"""Plain-English due dates, without a model."""
import calendar
import re
from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from dateutil import parser as du

DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
_DAY = r"(mon(?:day)?|tue(?:s(?:day)?)?|wed(?:nesday)?|thu(?:rs?(?:day)?)?|fri(?:day)?|sat(?:urday)?|sun(?:day)?)"
_MONTH = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*"


def zone(tz: str | None):
    try:
        return ZoneInfo(tz) if tz else datetime.now().astimezone().tzinfo
    except Exception:
        return timezone.utc


def today_in(tz: str | None) -> date:
    return datetime.now(zone(tz)).date()


def month_first(tz: str | None) -> bool:
    """03/04 is March 4 in the Americas and 3 April nearly everywhere else."""
    return bool(tz and (tz.startswith("America/") or tz.startswith("US/")))


def parse_due(text, today: date, us_order: bool = False) -> date | None:
    if text is None:
        return None
    if isinstance(text, datetime):
        return text.date()
    if isinstance(text, date):
        return text
    s = re.sub(r"\s+", " ", str(text)).strip().lower().strip(".,;")
    s = re.sub(r"^(due|by|on|the|before)\s+", "", s)
    s = re.sub(r"^(on|by|the)\s+", "", s)
    if not s:
        return None
    if s in ("today", "tonight", "eod", "end of day"):
        return today
    if s in ("tomorrow", "tmrw", "tmr"):
        return today + timedelta(days=1)
    if s == "day after tomorrow":
        return today + timedelta(days=2)
    if s == "yesterday":
        return today - timedelta(days=1)
    if s == "next week":
        return today + timedelta(days=7 - today.weekday())
    if s in ("this week", "end of week", "end of the week", "eow"):
        return today + timedelta(days=(4 - today.weekday()) % 7)
    if s in ("end of month", "end of the month", "this month", "eom"):
        return today.replace(day=calendar.monthrange(today.year, today.month)[1])
    if s == "next month":
        return (today.replace(day=1) + timedelta(days=32)).replace(day=1)
    if m := re.fullmatch(r"(?:in )?(\d{1,3}|an?|one|two|three) (day|week|month)s?(?: from now)?", s):
        n = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3}.get(m[1]) or int(m[1])
        if m[2] == "month":
            y, mo = divmod(today.month - 1 + n, 12)
            y += today.year
            return date(y, mo + 1, min(today.day, calendar.monthrange(y, mo + 1)[1]))
        return today + timedelta(days=n * (7 if m[2] == "week" else 1))
    if m := re.fullmatch(rf"(this |next |coming )?{_DAY}", s):
        target = next(i for i, d in enumerate(DAYS) if d.startswith(m[2][:3]))
        if (m[1] or "").strip() == "next":
            return today + timedelta(days=7 - today.weekday() + target)
        return today + timedelta(days=(target - today.weekday()) % 7)
    if m := re.fullmatch(r"(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})(?:[ t].*)?", s):
        return _safe(int(m[1]), int(m[2]), int(m[3]))
    if m := re.fullmatch(r"(\d{1,2})[-/.](\d{1,2})(?:[-/.](\d{2}|\d{4}))?", s):
        a, b = int(m[1]), int(m[2])
        us = b > 12 or (us_order and a <= 12)
        month, day = (a, b) if us else (b, a)
        if m[3]:
            return _safe(int(m[3]) + (2000 if len(m[3]) == 2 else 0), month, day)
        return _upcoming(month, day, today)
    s = re.sub(rf"^{_DAY},? ", "", s)
    if re.fullmatch(rf"({_MONTH}\.? \d{{1,2}}|\d{{1,2}})(st|nd|rd|th)?( of)?( {_MONTH}\.?)?(,? \d{{4}})?|\d{{1,2}}-{_MONTH}-\d{{2,4}}", s) \
            and re.search(_MONTH, s):
        try:
            d = du.parse(s.replace(" of ", " "), default=datetime(today.year, 1, 1)).date()
        except (ValueError, OverflowError):
            return None
        return d if re.search(r"\d{4}|-\d{2}$", s) else _upcoming(d.month, d.day, today)
    return None


def _safe(y, m, d):
    try:
        return date(y, m, d)
    except ValueError:
        return None


def _upcoming(month, day, today):
    """A date without a year means the next one, allowing a recent past date to read as overdue."""
    d = _safe(today.year, month, day)
    if d and d < today - timedelta(days=60):
        d = _safe(today.year + 1, month, day)
    return d or _safe(today.year + 1, month, day)


def pretty(d: date) -> str:
    return f"{d:%a}, {d:%b} {d.day}" + (f", {d.year}" if d.year != date.today().year else "")

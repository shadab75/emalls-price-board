"""POSIX cron (5 fields) as used by GitHub Actions ``on.schedule``.

A schedule entry is ``{cron: ..., timezone: ...}``; without ``timezone`` the
cron is in UTC (the ``timezone`` key exists since March 2026 and takes IANA
names). Asia/Tehran has had no daylight saving time since 1401 (2022), so it
is a fixed UTC+03:30 offset.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import List, Optional, Set

TEHRAN = timezone(timedelta(hours=3, minutes=30), "Asia/Tehran")

_MONTHS = {n: i for i, n in enumerate(["JAN", "FEB", "MAR", "APR", "MAY", "JUN", "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"], 1)}
_DAYS = {n: i for i, n in enumerate(["SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"])}


class CronError(Exception):
    pass


def zone(name: Optional[str]):
    """tzinfo for a schedule ``timezone`` value (None means UTC)."""
    if name is None or str(name).strip() in ("", "UTC", "Etc/UTC", "utc"):
        return timezone.utc
    name = str(name).strip()
    if name in ("Asia/Tehran", "Iran"):
        return TEHRAN
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(name)
    except Exception:
        raise CronError("unknown time zone {}".format(name))


def _parse_field(text: str, lo: int, hi: int, names: Optional[dict] = None) -> Set[int]:
    values: Set[int] = set()
    for part in text.split(","):
        part = part.strip().upper()
        if not part:
            raise CronError("empty field")
        step = 1
        if "/" in part:
            part, step_s = part.split("/", 1)
            if not step_s.isdigit() or int(step_s) == 0:
                raise CronError("bad step")
            step = int(step_s)
        if part in ("*", ""):
            start, end = lo, hi
        elif "-" in part:
            a, b = part.split("-", 1)
            start, end = _value(a, names), _value(b, names)
        else:
            start = _value(part, names)
            end = hi if step > 1 else start
        if start < lo or end > hi or start > end:
            raise CronError("value out of range")
        values.update(range(start, end + 1, step))
    return values


def _value(token: str, names: Optional[dict]) -> int:
    if names and token in names:
        return names[token]
    if not token.isdigit():
        raise CronError("bad value {}".format(token))
    return int(token)


class Cron:
    def __init__(self, expression: str, tz: Optional[str] = None):
        self.tz = zone(tz)
        parts = expression.split()
        if len(parts) != 5:
            raise CronError("cron needs 5 fields")
        self.expression = expression
        self.minutes = _parse_field(parts[0], 0, 59)
        self.hours = _parse_field(parts[1], 0, 23)
        self.dom = _parse_field(parts[2], 1, 31)
        self.months = _parse_field(parts[3], 1, 12, _MONTHS)
        dow = _parse_field(parts[4], 0, 7, _DAYS)
        self.dow = {0 if d == 7 else d for d in dow}
        self.dom_any = parts[2].strip() == "*"
        self.dow_any = parts[4].strip() == "*"

    def _day_matches(self, dt: datetime) -> bool:
        dom_ok = dt.day in self.dom
        dow_ok = ((dt.weekday() + 1) % 7) in self.dow
        if self.dom_any and self.dow_any:
            return True
        if self.dom_any:
            return dow_ok
        if self.dow_any:
            return dom_ok
        return dom_ok or dow_ok

    def next_times(self, after: datetime, count: int) -> List[datetime]:
        """The next ``count`` fire times after ``after``, as UTC datetimes."""
        if after.tzinfo is None:
            after = after.replace(tzinfo=timezone.utc)
        t = after.astimezone(self.tz).replace(second=0, microsecond=0, tzinfo=None) + timedelta(minutes=1)
        found: List[datetime] = []
        limit = t + timedelta(days=800)
        while len(found) < count and t < limit:
            if t.month not in self.months or not self._day_matches(t):
                t = (t + timedelta(days=1)).replace(hour=0, minute=0)
                continue
            if t.hour not in self.hours:
                t = (t + timedelta(hours=1)).replace(minute=0)
                continue
            if t.minute in self.minutes:
                found.append(t.replace(tzinfo=self.tz).astimezone(timezone.utc))
            t += timedelta(minutes=1)
        return found


def merged_next_times(expressions: List, after: datetime, count: int) -> List[datetime]:
    """Union of the next fire times of several entries: cron strings or (cron, timezone) pairs."""
    times: Set[datetime] = set()
    for e in expressions:
        cron_text, tz = (e, None) if isinstance(e, str) else (e[0], e[1])
        times.update(Cron(cron_text, tz).next_times(after, count))
    return sorted(times)[:count]


def schedule_entries(on: dict) -> List:
    """(cron, timezone) pairs of a workflow's ``on.schedule`` list."""
    entries = []
    raw = (on or {}).get("schedule") or []
    if isinstance(raw, dict):
        raw = raw.get("_value") or []
    for item in raw:
        if isinstance(item, dict) and item.get("cron"):
            entries.append((str(item["cron"]), item.get("timezone")))
    return entries


def to_tehran(dt: datetime) -> datetime:
    return dt.astimezone(TEHRAN)

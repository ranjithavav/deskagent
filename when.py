"""Turns fixed ways of writing a time into a date and time, without guessing."""
import re
from datetime import datetime, timedelta

DAYS = ["monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"]
CLOCK = r"(\d{1,2})(?:[:.](\d{2}))?\s*(am|pm|a\.m\.?|p\.m\.?)?"
DAY = r"today|tomorrow|(?:on |next )?(?:" + "|".join(DAYS) + r")|(?:on )?\d{4}-\d{2}-\d{2}"
EXAMPLES = "in 10 minutes, at 5 pm, tomorrow at 9:30, monday at 10 am, 2027-01-15 at 14:00, every day at 9 am"


class TimeProblem(ValueError):
    """It is clearly a time, but not a usable one."""
    is_time = True


def parse_when(text, now=None):
    """Return (datetime, 'none' | 'daily' | 'weekly'). Raises ValueError if it isn't a time."""
    now = (now or datetime.now()).replace(microsecond=0)
    text = " ".join(text.lower().split()).rstrip(",!?")

    m = re.fullmatch(r"in (an?|\d+) (minute|min|hour|day|week)s?", text)
    if m:
        n = 1 if m[1].startswith("a") else int(m[1])
        unit = {"minute": "minutes", "min": "minutes", "hour": "hours", "day": "days", "week": "weeks"}[m[2]]
        try:
            return now + timedelta(**{unit: n}), "none"
        except OverflowError:
            raise TimeProblem("That is too far in the future.")

    m = re.fullmatch(rf"(?:every ?day|daily) at {CLOCK}", text)
    if m:
        at = on(now, m.groups())
        return (at if at > now else at + timedelta(days=1)), "daily"

    m = re.fullmatch(rf"every ({'|'.join(DAYS)}) at {CLOCK}", text)
    if m:
        return weekday(now, m[1], m.groups()[1:]), "weekly"

    m = re.fullmatch(rf"at {CLOCK}", text)
    if m:
        at = on(now, m.groups())
        return (at if at > now else at + timedelta(days=1)), "none"

    m = re.fullmatch(rf"({DAY}),? (?:at )?{CLOCK}", text)
    if m:
        day, clock = m[1], m.groups()[1:]
    else:
        m = re.fullmatch(rf"at {CLOCK} ({DAY})", text)
        if not m:
            raise ValueError(f"I don't understand the time '{text}'. Try: {EXAMPLES}")
        day, clock = m[4], m.groups()[:3]
    day = re.sub(r"^(on|next) ", "", day)
    if day in DAYS:
        return weekday(now, day, clock), "none"
    if day == "today":
        at = on(now, clock)
    elif day == "tomorrow":
        at = on(now + timedelta(days=1), clock)
    else:
        try:
            at = on(datetime.fromisoformat(day), clock)
        except TimeProblem:
            raise
        except ValueError:
            raise TimeProblem(f"{day} is not a real date.")
    if at <= now:
        raise TimeProblem(f"{at:%d %b %H:%M} is in the past.")
    return at, "none"


def on(day, clock):
    hour, minute, half = int(clock[0]), int(clock[1] or 0), (clock[2] or "")[:1]
    if half:
        if not 1 <= hour <= 12:
            raise TimeProblem(f"{hour} {clock[2]} is not a time.")
        hour = hour % 12 + (12 if half == "p" else 0)
    elif clock[1] is None and hour <= 12:
        raise TimeProblem(f"Say am or pm, or write {hour}:00.")
    if hour > 23 or minute > 59:
        raise TimeProblem(f"{hour}:{minute:02} is not a time.")
    return day.replace(hour=hour, minute=minute, second=0, microsecond=0)


def weekday(now, name, clock):
    at = on(now + timedelta(days=(DAYS.index(name) - now.weekday()) % 7), clock)
    return at if at > now else at + timedelta(days=7)

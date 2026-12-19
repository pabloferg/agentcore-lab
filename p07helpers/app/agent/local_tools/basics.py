"""Tools for prototype 1 (this was tools.py in P1 and P2; moved here in P3).

They run entirely offline on purpose: P1 is about learning the Runtime, so the
only thing that talks to AWS is the model call. Each @tool docstring is what
the model reads to decide when and how to call the tool, so keep them precise.
"""
import calendar
from datetime import date, datetime
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from strands import tool


@tool
def current_time(timezone: str) -> str:
    """Return the current local date and time in an IANA time zone.

    Args:
        timezone: IANA time zone name, e.g. "Europe/London", "America/New_York", "Asia/Tokyo".
    """
    try:
        now = datetime.now(ZoneInfo(timezone))
    except ZoneInfoNotFoundError:
        return f"Unknown time zone '{timezone}'. Use an IANA name such as 'Europe/Madrid'."
    return now.strftime("%A %d %B %Y, %H:%M (%Z, UTC%z)")


@tool
def days_between(start_date: str, end_date: str) -> int:
    """Return the number of days from start_date to end_date (negative if end is earlier).

    Args:
        start_date: ISO date, YYYY-MM-DD.
        end_date: ISO date, YYYY-MM-DD.
    """
    return (date.fromisoformat(end_date) - date.fromisoformat(start_date)).days


_LINEAR = {
    ("km", "miles"): 0.621371,
    ("miles", "km"): 1 / 0.621371,
    ("kg", "lb"): 2.20462,
    ("lb", "kg"): 1 / 2.20462,
    ("m", "ft"): 3.28084,
    ("ft", "m"): 1 / 3.28084,
    ("litres", "us_gallons"): 0.264172,
    ("us_gallons", "litres"): 1 / 0.264172,
}


@tool
def convert_units(value: float, from_unit: str, to_unit: str) -> str:
    """Convert a value between units.

    Supported: km<->miles, kg<->lb, m<->ft, litres<->us_gallons, C<->F.

    Args:
        value: The number to convert.
        from_unit: One of km, miles, kg, lb, m, ft, litres, us_gallons, C, F.
        to_unit: One of km, miles, kg, lb, m, ft, litres, us_gallons, C, F.
    """
    if (from_unit, to_unit) == ("C", "F"):
        return f"{value * 9 / 5 + 32:.2f} F"
    if (from_unit, to_unit) == ("F", "C"):
        return f"{(value - 32) * 5 / 9:.2f} C"
    factor = _LINEAR.get((from_unit, to_unit))
    if factor is None:
        return f"Unsupported conversion {from_unit} -> {to_unit}."
    return f"{value * factor:.2f} {to_unit}"


# (month, day the sign starts, sign), in calendar order. Capricorn wraps round the new year.
_STAR_SIGNS = [
    (1, 20, "Aquarius"), (2, 19, "Pisces"), (3, 21, "Aries"), (4, 20, "Taurus"),
    (5, 21, "Gemini"), (6, 21, "Cancer"), (7, 23, "Leo"), (8, 23, "Virgo"),
    (9, 23, "Libra"), (10, 23, "Scorpio"), (11, 22, "Sagittarius"), (12, 22, "Capricorn"),
]
_CHINESE_ANIMALS = ["Rat", "Ox", "Tiger", "Rabbit", "Dragon", "Snake",
                    "Horse", "Goat", "Monkey", "Rooster", "Dog", "Pig"]  # 2020 was a Rat year
_SYNODIC_MONTH = 29.530588853  # days from one new moon to the next
_KNOWN_NEW_MOON = datetime(2000, 1, 6, 18, 14, tzinfo=ZoneInfo("UTC"))
_MOON_PHASES = ["New moon", "Waxing crescent", "First quarter", "Waxing gibbous",
                "Full moon", "Waning gibbous", "Last quarter", "Waning crescent"]


def _star_sign(d: date) -> str:
    sign = "Capricorn"  # 1-19 January
    for month, day, name in _STAR_SIGNS:
        if (d.month, d.day) >= (month, day):
            sign = name
    return sign


def _moon_phase(d: date) -> str:
    """Approximate phase at noon UTC, counting whole moon cycles from a known new moon."""
    noon = datetime(d.year, d.month, d.day, 12, tzinfo=ZoneInfo("UTC"))
    age = ((noon - _KNOWN_NEW_MOON).total_seconds() / 86400) % _SYNODIC_MONTH
    return _MOON_PHASES[int(age / _SYNODIC_MONTH * 8 + 0.5) % 8]


@tool
def date_facts(iso_date: str) -> str:
    """Return fun facts about a date: day of the week, day of the year, leap year,
    star sign, Chinese zodiac animal and moon phase.

    Use it for questions like "what day of the week was 4 July 1990?",
    "what's my star sign?" or "will there be a full moon on my trip?".

    Args:
        iso_date: ISO date, YYYY-MM-DD.
    """
    try:
        d = date.fromisoformat(iso_date)
    except ValueError:
        return f"Invalid date '{iso_date}'. Use YYYY-MM-DD, e.g. '2026-12-20'."

    days_in_year = 366 if calendar.isleap(d.year) else 365
    animal = _CHINESE_ANIMALS[(d.year - 2020) % 12]
    if d.month <= 2:  # Chinese New Year falls between 21 Jan and 20 Feb
        previous = _CHINESE_ANIMALS[(d.year - 2021) % 12]
        animal += f" (or {previous} if the date is before Chinese New Year)"

    facts = [
        d.strftime("%A %d %B %Y"),
        f"day {d.timetuple().tm_yday} of {days_in_year}",
        "leap year" if days_in_year == 366 else "not a leap year",
        f"star sign {_star_sign(d)}",
        f"Chinese zodiac {animal}",
        f"moon phase {_moon_phase(d)} (approximate, can be a day out)",
    ]
    if d.day == 13 and d.weekday() == 4:
        facts.append("it's a Friday the 13th!")
    return "; ".join(facts)


ALL_TOOLS = [current_time, days_between, convert_units, date_facts]

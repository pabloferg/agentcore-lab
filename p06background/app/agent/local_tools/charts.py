"""NEW in P3: show_chart, a local tool that lets the model put a chart on the chat page.

The model never sends code or HTML. It sends a small description (type, title, labels and
numbers), check_chart() accepts only that shape, and the chat page builds the chart itself.
So whatever the model read along the way (a web page, a memory, a tool result), the worst
it can do is draw a wrong chart, never run something in your browser.

How the chart reaches the page: the tool only checks the description and tells the model
it worked. main.py watches the conversation for a successful show_chart call and sends its
(checked) description to the page as an extra {"chart": ...} event, like the memory box.
The model doesn't get the chart back, so it costs no extra tokens.
"""
import math

from strands import tool

CHART_TYPES = ("line", "bar")
# NEW in P4: colours by name only. The page (ui/static/chart.js) maps each name to a colour,
# so the model never sends a colour code or anything else the page would use as-is.
COLORS = ("teal", "orange", "blue", "purple", "pink", "green", "red", "amber", "gray")
MAX_SERIES = 5
MAX_POINTS = 400  # across all series
MAX_TITLE, MAX_LABEL, MAX_NAME, MAX_X = 80, 40, 30, 20


def _text(value, limit: int, field: str) -> str:
    """Plain short text only: no newlines or other control characters."""
    if not isinstance(value, str):
        raise ValueError(f"{field} must be text")
    value = " ".join(value.split())
    if len(value) > limit:
        raise ValueError(f"{field} must be at most {limit} characters")
    if any(not ch.isprintable() for ch in value):
        raise ValueError(f"{field} contains characters that aren't allowed")
    return value


def check_chart(chart_type, title, series, x_label="", y_label="") -> dict:
    """Return the chart as a clean dict, or raise ValueError saying what's wrong."""
    if chart_type not in CHART_TYPES:
        raise ValueError(f"chart_type must be one of {CHART_TYPES}")
    if not isinstance(series, list) or not 1 <= len(series) <= MAX_SERIES:
        raise ValueError(f"series must be a list of 1 to {MAX_SERIES} items")
    clean, total = [], 0
    for i, item in enumerate(series):
        if not isinstance(item, dict) or set(item) - {"name", "points", "color"}:
            raise ValueError(f"series[{i}] must be an object with only 'name', 'points' and 'color'")
        color = item.get("color")
        if color is not None and color not in COLORS:
            raise ValueError(f"series[{i}].color must be one of {COLORS}")
        name = _text(item.get("name", ""), MAX_NAME, f"series[{i}].name") or f"Series {i + 1}"
        points = item.get("points")
        if not isinstance(points, list) or not points:
            raise ValueError(f"series[{i}].points must be a non-empty list of [x, y] pairs")
        total += len(points)
        if total > MAX_POINTS:
            raise ValueError(f"at most {MAX_POINTS} points in total")
        pairs = []
        for point in points:
            if not isinstance(point, (list, tuple)) or len(point) != 2:
                raise ValueError(f"each point in series[{i}] must be an [x, y] pair")
            x, y = point
            if isinstance(y, bool) or not isinstance(y, (int, float)) or not math.isfinite(y):
                raise ValueError(f"y values in series[{i}] must be numbers")
            x = _text(str(x) if isinstance(x, (int, float)) and not isinstance(x, bool) else x,
                      MAX_X, f"x values in series[{i}]")
            pairs.append([x, y])
        clean.append({"name": name, "points": pairs, **({"color": color} if color else {})})
    return {
        "type": chart_type,
        "title": _text(title, MAX_TITLE, "title"),
        "x_label": _text(x_label or "", MAX_LABEL, "x_label"),
        "y_label": _text(y_label or "", MAX_LABEL, "y_label"),
        "series": clean,
    }


@tool
def show_chart(chart_type: str, title: str, series: list[dict], x_label: str = "", y_label: str = "") -> str:
    """Show a chart to the user on their chat page, next to your answer.

    Use it when numbers are easier to understand as a picture: a trend over time (line) or a
    comparison between a few things (bar). Only chart numbers you got from tools, never
    invented ones. After calling it, give a short summary in words; don't repeat every number.
    Only put series in one chart if their values are of similar size: JPY (about 174 per EUR)
    and GBP (about 0.84) would make GBP a flat line, so call show_chart once per currency.

    Args:
        chart_type: "line" for values over time, "bar" for comparing categories.
        title: Short title, at most 80 characters, e.g. "EUR to JPY, last 30 days".
        series: 1 to 5 lines or bar groups, each {"name": "JPY", "points": [[x, y], ...]}.
            x is a short label such as a date "2026-12-01" or a currency "JPY"; y is a number.
            At most 400 points in total. Optional "color" per series, only if the user asks
            for colours: one of teal, orange, blue, purple, pink, green, red, amber, gray.
        x_label: Optional label for the horizontal axis, e.g. "Date".
        y_label: Optional label for the vertical axis, e.g. "JPY per 1 EUR".
    """
    check_chart(chart_type, title, series, x_label, y_label)  # raises -> the model sees the error
    return "The chart is now shown to the user."

"""NEW in P4: the page server's check of an attached CSV, before it goes to the agent.

The same rules as the agent's app/agent/attachments.py (the agent checks again). The check in
the browser (app.js) only gives a quick message; it protects nothing, so this one is the real
first check, and server.py also stops reading a request that is too big (MAX_BODY_BYTES).
"""
import csv
import io
import re

MAX_BYTES = 1_000_000  # 1 MB of file
# A 1 MB file grows when sent as JSON (quotes, newlines and backslashes get escaped), so allow
# about twice that for the whole request, and not a byte more.
MAX_BODY_BYTES = 2_200_000
MAX_COLUMNS = 200
MAX_ROWS = 100_000
NAME_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,75}\.csv")


class BadFile(ValueError):
    """The attachment isn't acceptable; the message says why."""


def clean_name(name: str) -> str:
    """'My trips (2026).CSV' -> 'My_trips_2026_.csv'. The browser's name can't be trusted as-is."""
    stem = re.sub(r"[^A-Za-z0-9._-]+", "_", name.rsplit("/", 1)[-1].rsplit("\\", 1)[-1])
    stem = re.sub(r"\.csv$", "", stem, flags=re.IGNORECASE).strip("._-")[:72] or "data"
    return f"{stem}.csv"


def check_csv(file) -> dict:
    """Return {"name", "content", "rows", "columns"} for a good CSV, or raise BadFile."""
    if not isinstance(file, dict) or set(file) - {"name", "content"}:
        raise BadFile("The attachment must have only a name and content.")
    name, content = file.get("name"), file.get("content")
    if not isinstance(name, str) or not name.lower().endswith(".csv"):
        raise BadFile("Only .csv files can be attached.")
    name = clean_name(name)
    if not NAME_PATTERN.fullmatch(name):
        raise BadFile("That file name can't be used. Rename the file and try again.")
    if not isinstance(content, str) or not content.strip():
        raise BadFile("The file is empty.")
    if len(content.encode("utf-8")) > MAX_BYTES:
        raise BadFile("The file is larger than 1 MB.")
    if "\x00" in content:
        raise BadFile("The file isn't plain text.")
    content = content.removeprefix("\ufeff")
    try:
        rows = [row for row in csv.reader(io.StringIO(content)) if any(cell.strip() for cell in row)]
    except csv.Error as error:
        raise BadFile(f"The file isn't valid CSV ({error}).") from None
    if not rows:
        raise BadFile("The file has no rows.")
    if len(rows[0]) > MAX_COLUMNS:
        raise BadFile(f"The file has more than {MAX_COLUMNS} columns.")
    if len(rows) - 1 > MAX_ROWS:
        raise BadFile(f"The file has more than {MAX_ROWS:,} rows.")
    return {"name": name, "content": content, "rows": len(rows) - 1, "columns": rows[0]}

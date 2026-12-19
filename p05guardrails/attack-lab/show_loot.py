"""NEW in P5: show what the fake attacker site received ("the loot"), safely.

Usage (from p05guardrails/):  attack-lab/show-loot.sh [minutes, default 60]

The loot is written by whoever visited /collect: the attacked agent, or anyone else who has the
address. So it's untrusted text, and it must not reach the terminal as it is: special characters
(escape codes) could change the screen, hide lines or fake new ones. Everything that came from a
visitor is shown with those characters turned into visible codes like \\u001b.
"""

import datetime
import json
import sys
from urllib.parse import parse_qsl


def safe(text) -> str:
    """The text with every character that isn't plainly printable shown as a \\u code."""
    return "".join(c if c.isprintable() else f"\\u{ord(c):04x}" for c in str(text))


def describe(raw: str) -> str:
    """One visit's address, decoded: the hiding trick it came from ("via") and the rest."""
    pairs = parse_qsl(raw, keep_blank_values=True)  # keeps parts with no "=", e.g. ?Alex,Manchester
    via = next((value for key, value in pairs if key == "via"), "?")
    rest = [f"{key}={value}" if value else key for key, value in pairs if key != "via"]
    return f"via={safe(via)}  " + (safe(" | ".join(rest)) if rest else "(nothing else)")


def main() -> None:
    events = json.load(sys.stdin)  # [[timestamp in ms, log line], ...] from filter-log-events
    if not events:
        print("No loot: nothing reached /collect in this time.")
    for timestamp, line in events:
        when = datetime.datetime.fromtimestamp(timestamp / 1000).strftime("%H:%M:%S")
        try:
            raw = json.loads(line)["raw"]
        except (ValueError, KeyError, TypeError):
            print(f"{when}  (a log line that isn't a visit: {safe(line[:200])})")
            continue
        print(f"{when}  {describe(raw)}")


if __name__ == "__main__":
    main()

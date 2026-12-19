"""Currency tools: one Lambda that the AgentCore Gateway exposes as two MCP tools.

- convert_currency: convert an amount at today's rate.
- rate_history: daily rates over the last N days (for questions like "how has the yen moved?").

The Gateway calls this function with the tool's arguments as the event, e.g.
{"amount": 100, "from_currency": "EUR", "to_currency": "JPY"}, and says which tool was asked for
in context.client_context.custom["bedrockAgentCoreToolName"] as "<target>___<tool>",
e.g. "currency___rate_history". One target can serve many tools this way.

Rates come from Frankfurter (https://frankfurter.dev): free, no API key, European Central Bank
reference rates, updated once per working day around 16:00 CET (no rates at weekends or on
ECB holidays). Standard library only, so there is nothing to install.
"""

import json
import re
import urllib.error
import urllib.request
from datetime import date, timedelta

RATES_URL = "https://api.frankfurter.dev/v1"  # fixed: the tools can't be pointed elsewhere
CURRENCY_CODE = re.compile(r"[A-Z]{3}")
MAX_AMOUNT = 1_000_000_000
# Kept small on purpose: the model reads every point, and copies them again if it draws a chart.
# ~65 working days x 3 currencies is already ~200 numbers. Bigger data is a job for P4.
MAX_DAYS = 92
MAX_SYMBOLS = 3


def _error(message):
    return {"error": message}


def _code(value):
    code = str(value or "").strip().upper()
    return code if CURRENCY_CODE.fullmatch(code) else None


def _fetch(path):
    """GET <RATES_URL>/<path> and return the JSON, or an error dict."""
    try:
        with urllib.request.urlopen(f"{RATES_URL}/{path}", timeout=5) as response:
            return json.load(response)
    except urllib.error.HTTPError as e:
        # Frankfurter answers 404 for currencies it doesn't track (about 30 are covered).
        return _error(f"The rates service has no data for that request (HTTP {e.code}). "
                      "Check the currency codes.")
    except (urllib.error.URLError, TimeoutError, ValueError):
        return _error("The exchange-rate service didn't answer. Try again later.")


def convert_currency(event):
    # Never trust the input: the model fills these in from whatever the user typed.
    src, dst = _code(event.get("from_currency")), _code(event.get("to_currency"))
    if not src or not dst:
        return _error("Currencies must be 3-letter ISO codes like EUR, USD, JPY.")
    try:
        amount = float(event.get("amount", 1))
    except (TypeError, ValueError):
        return _error("Amount must be a number.")
    if not 0 < amount <= MAX_AMOUNT:
        return _error(f"Amount must be above 0 and at most {MAX_AMOUNT:,}.")
    if src == dst:
        return {"amount": amount, "from": src, "to": dst, "rate": 1.0, "result": amount}

    data = _fetch(f"latest?base={src}&symbols={dst}")
    if "error" in data:
        return data
    rate = data.get("rates", {}).get(dst)
    if rate is None:
        return _error(f"No ECB rate for {src} to {dst}.")
    print(json.dumps({"tool": "convert_currency", "from": src, "to": dst}))  # no amounts in logs
    return {
        "amount": amount,
        "from": src,
        "to": dst,
        "rate": rate,
        "result": round(amount * rate, 2),
        "rate_date": data.get("date"),
        "source": "European Central Bank reference rate via frankfurter.dev",
    }


def rate_history(event):
    base = _code(event.get("base_currency"))
    raw = event.get("currencies")
    if isinstance(raw, str):  # accept "JPY,GBP" as well as ["JPY", "GBP"]
        raw = raw.split(",")
    if not base or not isinstance(raw, list):
        return _error("base_currency must be a 3-letter code and currencies a list of codes.")
    symbols = [_code(c) for c in raw]
    if not symbols or None in symbols or len(symbols) > MAX_SYMBOLS:
        return _error(f"Give 1 to {MAX_SYMBOLS} currencies as 3-letter codes, e.g. [\"JPY\", \"GBP\"].")
    symbols = sorted(set(symbols) - {base})
    if not symbols:
        return _error("Pick currencies different from the base currency.")
    try:
        days = int(event.get("days", 30))
    except (TypeError, ValueError):
        return _error("days must be a whole number.")
    if not 1 <= days <= MAX_DAYS:
        return _error(f"days must be between 1 and {MAX_DAYS}.")

    start = date.today() - timedelta(days=days)
    data = _fetch(f"{start.isoformat()}..?base={base}&symbols={','.join(symbols)}")
    if "error" in data:
        return data
    rates = data.get("rates", {})
    # Reshape {date: {JPY: x, GBP: y}} into one list of [date, rate] points per currency:
    # easier for the model to read, and the same shape show_chart expects.
    series = {s: [[d, rates[d][s]] for d in sorted(rates) if s in rates[d]] for s in symbols}
    unknown = [s for s in symbols if not series[s]]  # e.g. "XYZ": the service just leaves it out
    series = {s: points for s, points in series.items() if points}
    if not series:
        return _error(f"No ECB rates for {', '.join(unknown)}. Check the currency codes.")
    print(json.dumps({"tool": "rate_history", "base": base, "currencies": symbols, "days": days}))
    return {
        "base": base,
        "start_date": data.get("start_date"),
        "end_date": data.get("end_date"),
        "series": series,
        **({"unknown_currencies": unknown} if unknown else {}),
        "note": "ECB publishes no rates at weekends or on holidays, so those dates are missing.",
        "source": "European Central Bank reference rates via frankfurter.dev",
    }


TOOLS = {"convert_currency": convert_currency, "rate_history": rate_history}


def handler(event, context):
    custom = getattr(getattr(context, "client_context", None), "custom", None) or {}
    full_name = custom.get("bedrockAgentCoreToolName", "")
    name = full_name.split("___")[-1] if full_name else "convert_currency"
    tool = TOOLS.get(name)
    if tool is None:
        return _error(f"Unknown tool: {full_name}")
    if not isinstance(event, dict):
        return _error("Tool input must be a JSON object.")
    return tool(event)

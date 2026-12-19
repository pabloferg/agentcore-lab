"""Tools that run inside the agent itself (packaged with it into the Runtime's microVM).

Not to be confused with app/tools/, which holds code that runs *outside* the agent, as
Lambda functions behind the Gateway.

- basics.py: the P1 tools (time, days between dates, unit conversions, date facts)
- charts.py: show_chart (P3), which puts a chart on the chat page
"""

# trip_planner (P7 Part B)

The trip planner from Part A (`../planner`, a ready-made harness), rebuilt in our own Strands code.
See `../../LAB.md`, Part B.

- `main.py`: the planner: its instructions, limits, the city helpers (sub-agents with the desk tools
  only) and the entry point AgentCore calls.
- `desk.py`: read, write, edit and list files, refusing any path outside `/mnt/workspace` (the
  session's storage); and the to-do list.
- `currency.py`: `ask_currency_helper`, which asks the currency helper (`../currency_helper`) over A2A,
  each request signed with AWS credentials.
- `skills/trip-pack/SKILL.md`: the manual, a copy of Part A's that asks the helper for prices.
- Tests: `../../tests/test_trip_planner.py` (`uv run python ../../tests/test_trip_planner.py` from here).

Access: AWS permission only. `agentcore/cdk/lib/cdk-stack.ts` (`addTripPlanner`) lets it call the
currency helper and no other Runtime, and takes away the Gateway, Memory and other models.

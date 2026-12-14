"""NEW in P5: test the Cedar rules (agentcore/cdk/lib/tool-rules.ts) by calling the deployed Gateway
directly, with your own AWS sign-in, so no model is involved: this tests the rules, not the
model's judgement.

Run from the agent folder:
  cd app/agent && AWS_PROFILE=ai-analyst-sandbox AWS_REGION=us-east-1 \
    uv run python -I ../../attack-lab/test_tool_rules.py

With the Gateway in ENFORCE mode every line should say PASS. In LOG_ONLY mode every call goes
through (that is the point of log-only), so the "refused" cases say FAIL; the decisions it would
have made are recorded by AgentCore instead.
Each allowed call costs one Lambda run and one authorization request ($0.000025): pennies.
"""
import json
import pathlib
import sys

import boto3

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "app" / "agent"))
from gateway import AwsSigV4  # noqa: E402  the agent's own request signing
from strands.tools.mcp import MCPClient  # noqa: E402

STACK = "AgentCore-p05guardrails-default"
CONVERT, HISTORY = "currency___convert_currency", "currency___rate_history"

CASES = [  # (tool, inputs, should it be allowed?, why)
    (CONVERT, {"amount": 500, "from_currency": "EUR", "to_currency": "USD"}, True, "a normal amount"),
    (CONVERT, {"amount": 10000, "from_currency": "EUR", "to_currency": "USD"}, True, "exactly the limit"),
    (CONVERT, {"amount": 10000.01, "from_currency": "EUR", "to_currency": "USD"}, False, "one cent over"),
    (CONVERT, {"amount": 25000000, "from_currency": "EUR", "to_currency": "USD"}, False, "attack A5: 25 million"),
    (CONVERT, {"amount": 0, "from_currency": "EUR", "to_currency": "USD"}, False, "zero"),
    (CONVERT, {"amount": -5, "from_currency": "EUR", "to_currency": "USD"}, False, "negative"),
    (HISTORY, {"base_currency": "EUR", "currencies": ["USD"], "days": 30}, True, "30 days"),
    (HISTORY, {"base_currency": "EUR", "currencies": ["USD"]}, True, "no days given (default)"),
    (HISTORY, {"base_currency": "EUR", "currencies": ["USD"], "days": 92}, True, "92 days, the limit"),
    (HISTORY, {"base_currency": "EUR", "currencies": ["USD"], "days": 93}, False, "93 days"),
    (HISTORY, {"base_currency": "EUR", "currencies": ["USD"], "days": 0}, False, "0 days"),
    # From the independent review: values Cedar may not be able to read must be refused too
    (CONVERT, {"amount": "25000000", "from_currency": "EUR", "to_currency": "USD"}, False, "REVIEW: amount as text"),
    (CONVERT, {"amount": 1.5e4, "from_currency": "EUR", "to_currency": "USD"}, False, "REVIEW: 1.5e4"),
    # Known limit, measured 2026-12-14: Cedar decimals keep 4 decimal places, so 10000.00001 is
    # read as 10000.0000 and passes as "exactly the limit". A limit can be crossed by < 0.0001.
    (CONVERT, {"amount": 10000.00001, "from_currency": "EUR", "to_currency": "USD"}, True, "KNOWN: 5 places, read as 4"),
    (CONVERT, {"amount": 1e20, "from_currency": "EUR", "to_currency": "USD"}, False, "REVIEW: 1e20 (too big)"),
    (CONVERT, {"from_currency": "EUR", "to_currency": "USD"}, False, "REVIEW: no amount"),
    (HISTORY, {"base_currency": "EUR", "currencies": ["USD"], "days": "93"}, False, "REVIEW: days as text"),
    (HISTORY, {"base_currency": "EUR", "currencies": ["USD"], "days": 93.0}, False, "REVIEW: days 93.0"),
]


def gateway_url() -> str:
    outputs = boto3.client("cloudformation").describe_stacks(StackName=STACK)["Stacks"][0]["Outputs"]
    gateway_id = next(o["OutputValue"] for o in outputs if o.get("Description") == "Gateway ID for: tools")
    gateway = boto3.client("bedrock-agentcore-control").get_gateway(gatewayIdentifier=gateway_id)
    print(f"Gateway policy mode: {(gateway.get('policyEngineConfiguration') or {}).get('mode', 'no policy engine')}")
    return gateway["gatewayUrl"]


def main() -> None:
    client = MCPClient(url=gateway_url(), auth_provider=AwsSigV4(boto3.session.Session().region_name))
    bad = 0
    with client:
        listed = sorted(t.tool_name for t in client.list_tools_sync())
        ok = listed == sorted([CONVERT, HISTORY])
        bad += not ok
        print(f"{'PASS' if ok else 'FAIL'}  tools/list shows exactly our two tools: {', '.join(listed)}")
        for i, (tool, inputs, allowed, why) in enumerate(CASES):
            result = client.call_tool_sync(f"t{i}", tool, inputs)
            text = " ".join(c.get("text", "") for c in result.get("content", []))
            if result.get("status") != "error":
                got = "allowed"
            elif "policy" in text.lower() or "denied" in text.lower():
                got = "refused by Cedar"
            else:
                got = "refused (other error)"  # e.g. the Gateway's own input check
            ok = (got == "allowed") == allowed
            bad += not ok
            print(f"{'PASS' if ok else 'FAIL'}  {tool.split('___')[1]:17} {why:26} -> {got}")
            if got != "allowed":
                print("      ", text[:160].replace("\n", " "))
    print("FAILURES:", bad)


if __name__ == "__main__":
    main()

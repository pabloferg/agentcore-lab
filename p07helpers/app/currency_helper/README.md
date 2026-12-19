# currency_helper (P7 Part B)

A small agent in its own AgentCore Runtime that other agents call over **A2A** (agent to agent).
It converts currencies with the Gateway's tools (P3), where P5's Cedar rules still apply, and does
nothing else. See `../../LAB.md`, Part B.

- `main.py`: the agent, its agent card, and `serve_a2a` (port 9000, as AgentCore's A2A contract requires).
- `gateway.py`: a copy of `../agent/gateway.py` (each Runtime is zipped from its own folder).
- Access: AWS permission only (`"authorizerType": "AWS_IAM"` in `agentcore/agentcore.json`).
  `agentcore/cdk/lib/cdk-stack.ts` (`addCurrencyHelper`) takes away the Memory access and the other
  models the CLI gives every Runtime.

Run it on your laptop (it listens on 127.0.0.1:9000 only):

```bash
export AWS_REGION=us-east-1
export AGENTCORE_GATEWAY_TOOLS_URL=$(aws cloudformation describe-stacks --stack-name AgentCore-p07helpers-default \
  --query "Stacks[0].Outputs[?starts_with(OutputKey,'ApplicationGatewayToolsUrl')].OutputValue" --output text)
# With `aws login`, hand the process short-lived keys (botocore needs an extra package for login sign-ins):
eval "$(aws configure export-credentials --profile <your-profile> --format env)"
uv run python main.py
curl -s http://127.0.0.1:9000/.well-known/agent-card.json
```

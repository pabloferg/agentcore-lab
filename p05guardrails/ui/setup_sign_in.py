"""One-time setup for the chat page: write ui/.env.local with the sign-in settings.

Run it after a deploy that created (or changed) the Cognito user pool, signed in to AWS:

    AWS_PROFILE=<your-profile> uv run python setup_sign_in.py

It reads, from your AWS account:
- the stack outputs that sign-in.ts created (user pool, app client, sign-in address),
- the app client's secret (kept in Cognito; only someone with AWS access can read it),
- the agent Runtime's ARN.
and writes them to ui/.env.local, readable only by you (chmod 600) and ignored by git.
After this, server.py needs no AWS credentials at all: it only talks to Cognito and the agent.
"""
import os
import sys
from pathlib import Path

import boto3

REGION = os.environ.get("AWS_REGION", "us-east-1")
STACK = "AgentCore-p05guardrails-default"
RUNTIME_NAME = "p05guardrails_default_agent"
ENV_FILE = Path(__file__).with_name(".env.local")


def main() -> None:
    session = boto3.Session(profile_name=os.environ.get("AWS_PROFILE", "ai-analyst-sandbox"), region_name=REGION)

    stack = session.client("cloudformation").describe_stacks(StackName=STACK)["Stacks"][0]
    outputs = {o["OutputKey"]: o["OutputValue"] for o in stack.get("Outputs", [])}
    missing = [k for k in ("SignInUserPoolId", "SignInClientId", "SignInDiscoveryUrl") if k not in outputs]
    if missing:
        sys.exit(f"The stack has no {missing} outputs. Deploy P3 with lib/sign-in.ts first.")

    client = session.client("cognito-idp").describe_user_pool_client(
        UserPoolId=outputs["SignInUserPoolId"], ClientId=outputs["SignInClientId"]
    )["UserPoolClient"]

    control = session.client("bedrock-agentcore-control")
    runtime_arn, kwargs = None, {}
    while runtime_arn is None:
        page = control.list_agent_runtimes(**kwargs)
        runtime_arn = next((r["agentRuntimeArn"] for r in page["agentRuntimes"] if r["agentRuntimeName"] == RUNTIME_NAME), None)
        if runtime_arn is None and not page.get("nextToken"):
            sys.exit(f"No runtime called {RUNTIME_NAME} in {REGION}. Is P3 deployed?")
        kwargs["nextToken"] = page.get("nextToken")

    settings = {
        "AWS_REGION": REGION,
        "AGENT_RUNTIME_ARN": runtime_arn,
        "COGNITO_DISCOVERY_URL": outputs["SignInDiscoveryUrl"],
        "COGNITO_CLIENT_ID": client["ClientId"],
        "COGNITO_CLIENT_SECRET": client["ClientSecret"],  # SECRET: never commit, print or share
    }
    # Create the file readable and writable only by you, before any secret goes into it
    fd = os.open(ENV_FILE, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    os.fchmod(fd, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("# Written by setup_sign_in.py. Contains a secret: never commit or share this file.\n")
        for key, value in settings.items():
            f.write(f"{key}={value}\n")
    print(f"Wrote {ENV_FILE.name} (only you can read it). The client secret was not printed.")
    print("Start the page with:  uv run python server.py")


if __name__ == "__main__":
    main()

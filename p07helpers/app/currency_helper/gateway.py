"""A copy of app/agent/gateway.py (P3): connect to the AgentCore Gateway, which serves our tools over MCP.
Each Runtime is zipped from its own folder, so the currency helper keeps its own copy.

The Gateway in agentcore.json uses the AWS_IAM authorizer: every request must be signed with
AWS credentials (SigV4), like any AWS API call. The deploy gives this runtime's role
permission to call it (bedrock-agentcore:InvokeGateway) and passes its URL in the
environment variable below. Nobody without IAM permissions in the account can list or call
the tools.
"""
import os
from functools import lru_cache

import httpx
from botocore.auth import SigV4Auth
from botocore.awsrequest import AWSRequest
from botocore.session import Session
from strands.tools.mcp import MCPClient

# Set by the deploy as AGENTCORE_GATEWAY_<gateway name in agentcore.json, upper case>_URL
# (see AgentCoreGateway.js in @aws/agentcore-cdk). Note: Memory's variable has no AGENTCORE_ prefix.
GATEWAY_URL = os.environ.get("AGENTCORE_GATEWAY_TOOLS_URL")
REGION = os.environ.get("AWS_REGION", "us-east-1")


class AwsSigV4(httpx.Auth):
    """Signs each HTTP request with this runtime's AWS credentials (the same thing boto3 does)."""

    requires_request_body = True  # the signature covers the body, so httpx must hand it to us

    def __init__(self, region: str, service: str = "bedrock-agentcore"):
        self.region = region
        self.service = service
        self.session = Session()

    def auth_flow(self, request: httpx.Request):
        credentials = self.session.get_credentials()  # refreshed automatically when they expire
        if credentials is None:
            raise RuntimeError("No AWS credentials found to sign the Gateway request")
        aws_request = AWSRequest(method=request.method, url=str(request.url),
                                 data=request.content, headers={"Content-Type": "application/json"})
        SigV4Auth(credentials.get_frozen_credentials(), self.service, self.region).add_auth(aws_request)
        for name in ("Authorization", "X-Amz-Date", "X-Amz-Security-Token"):
            if name in aws_request.headers:
                request.headers[name] = aws_request.headers[name]
        yield request


@lru_cache(maxsize=1)
def _client() -> MCPClient:
    # One MCP connection for the whole microVM, shared by every session's agent.
    return MCPClient(url=GATEWAY_URL, auth_provider=AwsSigV4(REGION))


def gateway_tools() -> list:
    """The Gateway as a tool source for Strands, or nothing when there's no Gateway URL
    (e.g. `agentcore dev` before the first deploy). The tools then show up to the model as
    <target>___<tool>, e.g. currency___convert_currency."""
    return [_client()] if GATEWAY_URL else []

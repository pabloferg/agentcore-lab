"""NEW in P3: an ESTIMATE of what each reply cost, shown on the chat page.

AWS's real bill arrives hours later and per day, not per message, so we estimate it live from
what the agent tells us: the tokens of every model call (the `metadata` events), how many
memories were recalled, how many Gateway tools were called and (NEW in P4) how long code ran
in the Python sandbox (the `sandbox` events) and how long the browser took to read pages
(the `web` events).

Prices: AWS Price List API, us-east-1, checked on PRICES_CHECKED. To update them:
    aws pricing get-products --region us-east-1 --service-code AmazonBedrockFoundationModels \\
      --filters Type=TERM_MATCH,Field=model,Value="Claude Sonnet 4.6"
    aws pricing get-products --region us-east-1 --service-code AmazonBedrockAgentCore

Not included (the page never hears about them): Memory's background fact extraction (it runs
the model again after a conversation, roughly a cent each time), Cognito (~$0.02 per active user
per month), logs and storage. Compare with the real bill in the AWS Billing console a day later.
"""

PRICES_CHECKED = "2026-12-13"

# Claude Sonnet 4.6 on Bedrock, "global" cross-region inference (our model ID starts with global.)
MODEL_PER_MILLION = {"input": 3.00, "output": 15.00, "cache_read": 0.30, "cache_write": 3.75}
MEMORY_PER_RECORD_RECALLED = 0.0005  # AgentCore Memory, long-term memory retrieval
GATEWAY_PER_CALL = 0.000005  # AgentCore Gateway, per tool call
# AgentCore Runtime bills CPU only while it's busy and memory while the session lives. We don't
# know either exactly, so assume 1 vCPU and 1 GB for the whole reply: a rough upper estimate.
RUNTIME_PER_SECOND = (0.1276 + 0.0169) / 3600  # vCPU-hour + GB-hour, consumption-based
# NEW in P4: the Code Interpreter bills CPU and memory per second while code runs ($0.0895 per
# vCPU-hour, $0.00945 per GB-hour). We know each run's time; assume 1 vCPU and 2 GB: rough.
SANDBOX_PER_SECOND = (0.0895 + 2 * 0.00945) / 3600
# NEW in P4: the Browser has the same prices. A browser needs more memory: assume 1 vCPU, 4 GB.
BROWSER_PER_SECOND = (0.0895 + 4 * 0.00945) / 3600


class ReplyMeter:
    """Watches the events of one reply and adds up what they cost."""

    def __init__(self):
        self.tokens = {"input": 0, "output": 0, "cache_read": 0, "cache_write": 0}
        self.model_calls = 0
        self.recalled = 0
        self.gateway_calls = 0
        self.sandbox_runs = 0  # NEW in P4
        self.sandbox_seconds = 0.0
        self.web_reads = 0  # NEW in P4
        self.web_seconds = 0.0

    def see(self, event: dict) -> None:
        if not isinstance(event, dict):
            return
        if isinstance(event.get("recalled"), list):
            self.recalled = len(event["recalled"])
        run = event.get("sandbox")
        if isinstance(run, dict):  # NEW in P4: one finished run_python run
            seconds = run.get("seconds")
            self.sandbox_runs += 1
            if isinstance(seconds, (int, float)) and 0 <= seconds < 3600:
                self.sandbox_seconds += seconds
        read = event.get("web")
        if isinstance(read, dict):  # NEW in P4: one finished read_web_page read
            seconds = read.get("seconds")
            self.web_reads += 1
            if isinstance(seconds, (int, float)) and 0 <= seconds < 3600:
                self.web_seconds += seconds
        inner = event.get("event") or {}
        start = (inner.get("contentBlockStart") or {}).get("start") or {}
        if "___" in (start.get("toolUse") or {}).get("name", ""):  # Gateway tools are named target___tool
            self.gateway_calls += 1
        usage = (inner.get("metadata") or {}).get("usage")
        if usage:
            self.model_calls += 1
            read = usage.get("cacheReadInputTokens", 0)
            write = usage.get("cacheWriteInputTokens", 0)
            fresh = usage.get("inputTokens", 0)
            # Some providers count cached tokens inside inputTokens: don't count them twice
            if fresh + usage.get("outputTokens", 0) == usage.get("totalTokens") and (read or write):
                fresh = max(fresh - read - write, 0)
            self.tokens["input"] += fresh
            self.tokens["output"] += usage.get("outputTokens", 0)
            self.tokens["cache_read"] += read
            self.tokens["cache_write"] += write

    def estimate(self, seconds: float) -> dict:
        model = sum(self.tokens[k] * MODEL_PER_MILLION[k] for k in self.tokens) / 1_000_000
        parts = {
            "model": model,
            "memory": self.recalled * MEMORY_PER_RECORD_RECALLED,
            "gateway": self.gateway_calls * GATEWAY_PER_CALL,
            "runtime": seconds * RUNTIME_PER_SECOND,
            "sandbox": self.sandbox_seconds * SANDBOX_PER_SECOND,
            "browser": self.web_seconds * BROWSER_PER_SECOND,
        }
        return {
            "total": sum(parts.values()),
            "parts": parts,
            "tokens": self.tokens,
            "modelCalls": self.model_calls,
            "recalled": self.recalled,
            "gatewayCalls": self.gateway_calls,
            "sandboxRuns": self.sandbox_runs,
            "sandboxSeconds": round(self.sandbox_seconds, 2),
            "webReads": self.web_reads,
            "webSeconds": round(self.web_seconds, 1),
            "pricesChecked": PRICES_CHECKED,
        }

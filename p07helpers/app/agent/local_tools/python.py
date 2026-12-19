"""NEW in P4: run_python, a tool that runs the model's Python in an AgentCore Code Interpreter.

Language models are bad at arithmetic and can't read a whole table "in their head", but they
write good code. So for anything numeric, the model writes Python and this tool runs it in a
sandbox: an isolated machine AWS manages, made in our CDK stack (lib/cdk-stack.ts) with
  - no internet (SANDBOX network mode), so code can't send data anywhere, and
  - a role with no permissions, so code can't touch our AWS account.
The code never runs on the Runtime itself, where the agent's own permissions are.

One sandbox session per chat of one user (main.py makes one Sandbox per agent): variables
and files stay between runs in the same chat, and no two users or chats ever share one.
A session ends by itself after SESSION_SECONDS without use; if that happens mid-chat, the
next run starts a new one and tells the model that earlier variables are gone.

What reaches the chat page: each run's code and output, as a {"sandbox": ...} event that
main.py sends once the run has finished (the page shows it as a card, as plain text).
"""
import logging
import os
import threading

from bedrock_agentcore.tools.code_interpreter_client import CodeInterpreter
from strands import ToolContext, tool

CODE_INTERPRETER_ID = os.environ.get("CODE_INTERPRETER_ID")  # set by the deploy (cdk-stack.ts)
REGION = os.environ.get("AWS_REGION", "us-east-1")
SESSION_SECONDS = 900  # 15 minutes without a run, then AWS ends the session
MAX_CODE = 20_000  # characters of code per run
MAX_OUTPUT_FOR_MODEL = 6_000  # characters the model reads back (more costs tokens and helps little)
MAX_OUTPUT_FOR_PAGE = 8_000
MAX_ERROR_FOR_MODEL = 2_000  # Python errors are long and the useful line is at the end

log = logging.getLogger(__name__)


def _shorten(text: str, limit: int) -> str:
    """Keep the start and the end (errors are at the end), cut the middle."""
    if len(text) <= limit:
        return text
    half = limit // 2
    return f"{text[:half]}\n... [{len(text) - limit:,} characters cut] ...\n{text[-half:]}"


class Sandbox:
    """One Code Interpreter session, for one chat of one user. Started on first use."""

    def __init__(self):
        self._client: CodeInterpreter | None = None
        self._lock = threading.Lock()  # one run at a time in a session
        self.runs: dict[str, dict] = {}  # toolUseId -> what the chat page shows, collected by main.py

    def run(self, code: str) -> dict:
        with self._lock:
            restarted = False
            if self._client is None:
                self._start()
            try:
                result = self._execute(code)
            except Exception as error:  # usually: the session timed out. Start a new one, once.
                log.warning("sandbox session lost (%s), starting a new one", type(error).__name__)
                self._start()
                restarted = True
                result = self._execute(code)
            return {**result, "restarted": restarted}

    def add_file(self, name: str, content: str) -> None:
        """NEW: copy a file the user attached into this chat's sandbox (see attachments.py)."""
        with self._lock:
            if self._client is None:
                self._start()
            try:
                self._write(name, content)
            except Exception as error:  # usually: the session timed out. Start a new one, once.
                log.warning("sandbox session lost (%s), starting a new one", type(error).__name__)
                self._start()
                self._write(name, content)

    def _write(self, name: str, content: str) -> None:
        reply = self._client.upload_file(path=name, content=content)
        for event in reply.get("stream", []):
            result = event.get("result") or {}
            if result.get("isError"):
                raise RuntimeError("the sandbox refused the file")

    def _start(self) -> None:
        client = CodeInterpreter(REGION)
        client.start(identifier=CODE_INTERPRETER_ID, session_timeout_seconds=SESSION_SECONDS)
        self._client = client

    def _execute(self, code: str) -> dict:
        stdout, stderr, seconds, ok = "", "", 0.0, True
        reply = self._client.invoke("executeCode", {"language": "python", "code": code})
        for event in reply["stream"]:
            result = event.get("result")
            if not result:
                continue
            details = result.get("structuredContent") or {}
            if details:
                stdout += details.get("stdout") or ""
                stderr += details.get("stderr") or ""
                seconds += float(details.get("executionTime") or 0)
                ok = ok and details.get("exitCode", 0) == 0
            else:  # no details: fall back to the plain text content
                stdout += "".join(c.get("text", "") for c in result.get("content", []) if c.get("type") == "text")
            ok = ok and not result.get("isError", False)
        return {"stdout": stdout, "stderr": stderr, "seconds": round(seconds, 3), "ok": ok}

    def stop(self) -> None:
        with self._lock:
            if self._client is not None:
                try:
                    self._client.stop()
                finally:
                    self._client = None


def python_tool(sandbox: Sandbox):
    """The run_python tool, tied to one chat's sandbox."""

    @tool(context=True)
    def run_python(code: str, tool_context: ToolContext) -> str:
        """Run Python code in a secure sandbox and get back what it printed.

        Use it for calculations, statistics and analysing data: never do sums in your head.
        pandas and numpy are installed. There is NO internet access, so get data from your other
        tools first and put it in the code. Variables and files stay for this chat, so you can
        build on earlier runs. Only what you print() comes back: print the results you need,
        and summaries rather than whole tables (head(), describe(), value_counts()).
        If you get an error, read it, fix the code and run it again.

        Args:
            code: The Python code to run.
        """
        tool_use_id = tool_context.tool_use["toolUseId"]
        if not CODE_INTERPRETER_ID:
            return "The Python sandbox isn't set up for this agent (no CODE_INTERPRETER_ID)."
        if not isinstance(code, str) or not code.strip():
            return "Send some Python code to run."
        if len(code) > MAX_CODE:
            return f"That code is too long ({len(code):,} characters, the limit is {MAX_CODE:,}). Split it up."
        try:
            result = sandbox.run(code)
        except Exception:
            log.exception("sandbox run failed")
            sandbox.runs[tool_use_id] = {"code": code, "output": "The sandbox couldn't run this code.",
                                         "ok": False, "seconds": 0.0}
            return "The sandbox couldn't run this code right now. Tell the user and don't guess the result."

        output = result["stdout"]
        if result["stderr"]:
            output += ("\n" if output else "") + result["stderr"]
        if result["restarted"]:
            output = "(The sandbox had timed out and was restarted: earlier variables and files are gone.)\n" + output
        sandbox.runs[tool_use_id] = {"code": code, "output": _shorten(output, MAX_OUTPUT_FOR_PAGE),
                                     "ok": result["ok"], "seconds": result["seconds"]}
        if not output.strip():
            return "The code ran but printed nothing. Use print() to see values."
        if not result["ok"]:
            tail = output[-MAX_ERROR_FOR_MODEL:]
            return "The code failed. The end of the error:\n" + ("..." if len(output) > len(tail) else "") + tail
        return _shorten(output, MAX_OUTPUT_FOR_MODEL)

    return run_python

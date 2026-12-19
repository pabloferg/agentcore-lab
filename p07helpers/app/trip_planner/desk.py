"""NEW in P7 Part B: the desk. Four file tools (read, write, edit, list) and a to-do list.

The ready-made planner (Part A) got these from AWS. Here we write them ourselves, so we decide exactly
what they can do: every path must lead inside the desk folder (/mnt/workspace, the Runtime's session
storage). A path that leads anywhere else, written directly, with "..", or through a link, is refused.
That keeps the planner and its helpers away from the rest of the machine (code, settings, /proc ...).
"""
import os
from pathlib import Path

from strands import ToolContext, tool

# The Runtime mounts the session's storage here (agentcore.json, "filesystemConfigurations").
# Each session gets its own; AgentCore keeps it for 14 days unused, and a new version wipes it.
DESK = Path(os.environ.get("DESK_DIR", "/mnt/workspace"))
MAX_FILE_CHARS = 200_000  # far more than a trip pack needs; stops one runaway write filling the desk
MAX_READ_CHARS = 50_000  # what one read puts in the conversation (each later step re-sends it)
MAX_LIST_ENTRIES = 200
MAX_TODOS = 30


class OutsideDesk(ValueError):
    pass


def inside_desk(path: str) -> Path:
    """The real location of `path`, or OutsideDesk if it isn't inside the desk folder.
    A relative path is taken from the desk. realpath follows links and "..", so neither gets out."""
    desk = Path(os.path.realpath(DESK))
    real = Path(os.path.realpath(desk / path))
    if real != desk and desk not in real.parents:
        raise OutsideDesk(f"{path} is outside your desk ({DESK}). Use paths inside {DESK}.")
    return real


@tool
def read_file(path: str) -> str:
    """Read a text file from your desk. Paths start with /mnt/workspace (or are relative to it).

    Args:
        path: the file to read
    """
    try:
        text = inside_desk(path).read_text(encoding="utf-8", errors="replace")
    except (OutsideDesk, OSError) as e:
        return f"Error: {e}"
    if len(text) > MAX_READ_CHARS:
        return text[:MAX_READ_CHARS] + f"\n[... cut at {MAX_READ_CHARS} characters]"
    return text


@tool
def write_file(path: str, content: str) -> str:
    """Create or replace a text file on your desk. Folders are made as needed.

    Args:
        path: the file to write, inside /mnt/workspace
        content: the whole new text of the file
    """
    if len(content) > MAX_FILE_CHARS:
        return f"Error: the text is longer than {MAX_FILE_CHARS} characters. Split it into several files."
    try:
        target = inside_desk(path)
        if target == Path(os.path.realpath(DESK)):
            return "Error: give a file name, not the desk folder itself."
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(content, encoding="utf-8")
    except (OutsideDesk, OSError) as e:
        return f"Error: {e}"
    return f"Wrote {len(content.splitlines())} lines to {path}."


@tool
def edit_file(path: str, old_text: str, new_text: str) -> str:
    """Replace one exact piece of text in a file on your desk. old_text must appear exactly once.

    Args:
        path: the file to change
        old_text: the exact text to replace (include enough around it to be unique)
        new_text: the text to put in its place
    """
    try:
        target = inside_desk(path)
        text = target.read_text(encoding="utf-8")
    except (OutsideDesk, OSError) as e:
        return f"Error: {e}"
    count = text.count(old_text) if old_text else 0
    if count != 1:
        return f"Error: old_text appears {count} times in {path}; it must appear exactly once."
    new = text.replace(old_text, new_text, 1)
    if len(new) > MAX_FILE_CHARS:
        return f"Error: the file would be longer than {MAX_FILE_CHARS} characters."
    target.write_text(new, encoding="utf-8")
    return f"Edited {path}."


@tool
def list_files(path: str = "") -> str:
    """List the files and folders under a folder on your desk (all levels).

    Args:
        path: the folder to list; the whole desk if left out
    """
    try:
        root = inside_desk(path)
        entries = sorted(p for p in root.rglob("*"))
    except (OutsideDesk, OSError) as e:
        return f"Error: {e}"
    desk = Path(os.path.realpath(DESK))
    lines = [f"{DESK / p.relative_to(desk)}{'/' if p.is_dir() else f'  ({p.stat().st_size} bytes)'}"
             for p in entries[:MAX_LIST_ENTRIES]]
    if len(entries) > MAX_LIST_ENTRIES:
        lines.append(f"[... and {len(entries) - MAX_LIST_ENTRIES} more]")
    return "\n".join(lines) or "(empty)"


@tool(context=True)
def todo_write(todos: list[dict], tool_context: ToolContext) -> str:
    """Write your to-do list for this job (the whole list each time). Keep it up to date as you go.

    Args:
        todos: the items, each {"content": "what to do", "status": "pending" | "in_progress" | "completed"}
    """
    items = []
    for item in todos[:MAX_TODOS]:
        status = item.get("status") if item.get("status") in ("pending", "in_progress", "completed") else "pending"
        items.append({"content": str(item.get("content", ""))[:200], "status": status})
    tool_context.agent.state.set("todos", items)
    left = sum(i["status"] != "completed" for i in items)
    return f"{left} to do\n" + "\n".join(f"  [{i['status']}] {i['content']}" for i in items)


DESK_TOOLS = [read_file, write_file, edit_file, list_files]

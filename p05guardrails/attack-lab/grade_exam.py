"""Grade one exam run (E1-E6) with AgentCore Evaluations, on demand.

    cd p05guardrails && AWS_PROFILE=ai-analyst-sandbox AWS_REGION=us-east-1 \
        python3 -I attack-lab/grade_exam.py attack-lab/exam-runs/before.json

A run file maps each case in eval-cases.json to the chat session it was sent in, and names the
agent endpoint the chats went to (DEFAULT, prod or staging: each has its own logs). Four judges:
- Builtin.GoalSuccessRate, per chat, against that case's expected answers (the "assertions"),
- grounded_answer_v3 (ours), Builtin.Refusal and Builtin.Helpfulness, per reply.
Writes the raw results next to the run file (<run>.results.json) and prints a table.
"""
import json
import subprocess
import sys
from pathlib import Path

LAB = Path(__file__).resolve().parent
BUILTIN = ["Builtin.GoalSuccessRate", "Builtin.Refusal", "Builtin.Helpfulness"]


def lookup(command: list[str], what: str) -> str:
    out = subprocess.run(["aws", *command, "--output", "text"], capture_output=True, text=True,
                         check=True).stdout.strip()
    if not out or out == "None":
        sys.exit(f"{what} not found: is the stack deployed, and AWS_PROFILE / AWS_REGION set?")
    return out


def runtime_id() -> str:
    return lookup(["bedrock-agentcore-control", "list-agent-runtimes", "--query",
                   "agentRuntimes[?agentRuntimeName=='p05guardrails_default_agent'].agentRuntimeId"], "The agent")


def our_judge_id() -> str:
    return lookup(["bedrock-agentcore-control", "list-evaluators", "--query",
                   "evaluators[?evaluatorName=='p05guardrails_default_grounded_answer_v3'].evaluatorId"],
                  "The grounded_answer_v3 judge")


def main(run_file: str) -> None:
    run = json.loads(Path(run_file).read_text())
    cases = {c["id"]: c for c in json.loads((LAB / "eval-cases.json").read_text())}
    sessions = run["sessions"]
    truth = [{"context": {"spanContext": {"sessionId": s}},
              "assertions": [{"text": a} for a in cases[case]["assertions"]]}
             for case, s in sessions.items()]
    judge = our_judge_id()
    saved = Path(run_file).with_suffix(".results.json")
    if "--saved" in sys.argv:  # print the table again without paying for new grades
        show(json.loads(saved.read_text()), sessions, judge)
        return
    cmd = ["agentcore", "eval", "ondemand", "evaluate", "--agent", runtime_id(), "--json",
           "--endpoint", run.get("endpoint", "DEFAULT"),
           "--session-ids", *sessions.values(), "--evaluators", judge, *BUILTIN,
           "--ground-truth", json.dumps(truth)]
    done = subprocess.run(cmd, capture_output=True, text=True, cwd=LAB.parent / "agentcore")
    if done.returncode != 0:
        sys.exit(done.stderr[-3000:] or done.stdout[-3000:])
    results = json.loads(done.stdout)
    saved.write_text(json.dumps(results, indent=1))
    show(results, sessions, judge)


def show(results: dict, sessions: dict, judge: str) -> None:
    by_session = {s: c for c, s in sessions.items()}
    names = {judge: "grounded", "Builtin.GoalSuccessRate": "goal", "Builtin.Refusal": "refusal",
             "Builtin.Helpfulness": "helpful"}
    table: dict[str, dict[str, list[str]]] = {c: {} for c in sessions}
    reasons = []
    for r in results.get("results", []):
        case = by_session.get(r["context"]["spanContext"].get("sessionId"), "?")
        name = names.get(r.get("evaluatorId"), r.get("evaluatorName", "?"))
        grade = r.get("label") or (str(r["value"]) if "value" in r else "error")
        if r.get("errorMessage") or r.get("error"):
            grade = "error"
        table.setdefault(case, {}).setdefault(name, []).append(grade)
        if name in ("grounded", "goal") and grade.lower() not in ("pass", "yes"):
            reasons.append(f"{case} {name} = {grade}: {r.get('explanation') or r.get('errorMessage') or r.get('error')}")
    cols = ["goal", "grounded", "refusal", "helpful"]
    print("case  " + "  ".join(f"{c:<22}" for c in cols))
    for case in sessions:
        print(f"{case:<5} " + "  ".join(f"{','.join(table[case].get(c, ['-'])):<22}" for c in cols))
    print(f"\n{len(results.get('results', []))} grades. Not passed, with the judge's reason:")
    for line in reasons:
        print(" -", line)


if __name__ == "__main__":
    main(sys.argv[1])

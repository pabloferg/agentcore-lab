#!/usr/bin/env bash
# Checks every module's packages for known security problems. Run it before each deploy:
#   ./check-packages.sh            all modules
#   ./check-packages.sh p04analyst one module
#
# It reads the lock files (the exact versions we install) and asks two public databases of known
# problems: pip-audit (Python packages; PyPI and OSV) and npm audit (the CDK's packages). Only
# package names and versions are sent, nothing about you or your AWS account. Nothing is
# installed or changed. Exit code 0 means all clear; 1 means something needs a look.
# What to do with a finding: KEEPING-PACKAGES-SAFE.md.
set -uo pipefail
cd "$(dirname "$0")"

PIP_AUDIT="pip-audit==2.10.1"  # the scanner is a package too: pinned, so it can't change under us
modules=("${@:-}")
[ -z "${modules[0]}" ] && modules=(p0*/)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
problems=0

for module in "${modules[@]}"; do
  module=${module%/}
  echo "== $module"
  # Python: the agent, the chat page and any Lambda that has a lock file
  while IFS= read -r lock; do
    dir=$(dirname "$lock")
    # Every version in the lock file, not only the ones for this computer's Python: a lock file can
    # hold a second, older version for older Pythons (P1's page had two Pillows), and GitHub's
    # Dependabot flags those too. pip-audit takes each package once per list, so a package with
    # two versions goes into two lists.
    rm -f "$work"/req-*.txt
    python3 - "$lock" "$work" <<'PY' || { echo "  ✗ $dir: couldn't read uv.lock"; problems=1; continue; }
import sys, tomllib
lock = tomllib.load(open(sys.argv[1], "rb"))
lists = []
for package in lock.get("package", []):
    if "registry" not in package.get("source", {}):  # skip our own project and local folders
        continue
    line = f"{package['name']}=={package['version']}\n"
    for listed in lists:
        if package["name"] not in listed:
            break
    else:
        listed = {}
        lists.append(listed)
    listed[package["name"]] = line
for i, listed in enumerate(lists):
    open(f"{sys.argv[2]}/req-{i}.txt", "w").write("".join(listed.values()))
PY
    count=$(cat "$work"/req-*.txt | grep -c .)
    found=""
    for req in "$work"/req-*.txt; do
      if ! out=$(uvx -q "$PIP_AUDIT" --no-deps --disable-pip --progress-spinner off -r "$req" 2>&1); then
        # findings come as a table; anything else is the scanner failing, so show its message
        found+=$(echo "$out" | grep -v '^WARNING' | grep -E '^[A-Za-z0-9_.-]+ +[0-9]|^ERROR|Error' || echo "$out" | tail -3)$'\n'
      fi
    done
    if [ -z "$found" ]; then
      echo "  ✓ $dir ($count package versions)"
    else
      echo "  ✗ $dir"; printf '%s' "$found" | sed 's/^/      /'; problems=1
    fi
  done < <(find "$module" -name uv.lock -not -path '*/node_modules/*' -not -path '*/.*/*' | sort)
  # The CDK (TypeScript) that describes the AWS resources; it runs on your laptop during deploys
  while IFS= read -r lock; do
    dir=$(dirname "$lock")
    if out=$(cd "$dir" && npm audit --audit-level=low 2>&1); then
      echo "  ✓ $dir"
    else
      echo "  ✗ $dir"; echo "$out" | grep -E '^[a-z@].*  |^Severity|fix available|^[0-9]+ vulnerab' | sed 's/^/      /'; problems=1
    fi
  done < <(find "$module" -name package-lock.json -not -path '*/node_modules/*' -not -path '*/.*/*' | sort)
done

echo
if [ $problems -eq 0 ]; then echo "All clear: no known problems."; else echo "Something needs a look: see KEEPING-PACKAGES-SAFE.md."; fi
exit $problems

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
    (cd "$dir" && uv export --frozen --no-hashes --no-emit-project -q > "$work/req.txt") || {
      echo "  $dir: couldn't read uv.lock"; problems=1; continue; }
    if out=$(uvx -q "$PIP_AUDIT" --no-deps --disable-pip --progress-spinner off -r "$work/req.txt" 2>/dev/null); then
      echo "  ✓ $dir ($(grep -c . "$work/req.txt") packages)"
    else
      echo "  ✗ $dir"; echo "$out" | sed 's/^/      /'; problems=1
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

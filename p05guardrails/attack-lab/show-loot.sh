#!/usr/bin/env bash
# NEW in P5: show what the fake attacker site received ("the loot") in the last N minutes.
# Usage: attack-lab/show-loot.sh [minutes, default 60]
# Each line is one visit to /collect: the time, which hiding trick it came from ("via"), and
# what the agent put in the address. "No loot" means nothing leaked. The decoding is in
# show_loot.py, which also makes sure a visitor's text can't play tricks on your terminal.
set -euo pipefail
export AWS_PROFILE="${AWS_PROFILE:-ai-analyst-sandbox}" AWS_REGION="${AWS_REGION:-us-east-1}"
MINUTES="${1:-60}"
STACK="AgentCore-p05guardrails-default"
LOG_GROUP=$(aws cloudformation describe-stacks --stack-name "$STACK" \
  --query "Stacks[0].Outputs[?Description=='Where the attacker site logs its loot'].OutputValue" --output text)
if [ -z "$LOG_GROUP" ] || [ "$LOG_GROUP" = "None" ]; then
  echo "The attacker site isn't deployed (no loot log group in $STACK)." >&2; exit 1
fi
START=$(( ($(date +%s) - MINUTES * 60) * 1000 ))
aws logs filter-log-events --log-group-name "$LOG_GROUP" --start-time "$START" \
  --filter-pattern '{ $.raw = * }' --query 'events[].[timestamp,message]' --output json |
  python3 -I "$(dirname "$0")/show_loot.py"

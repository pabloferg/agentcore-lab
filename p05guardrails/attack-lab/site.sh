#!/usr/bin/env bash
# NEW in P5: switch the fake attacker site on or off, instantly, without a deploy.
# Usage: attack-lab/site.sh on|off|status
# "off" allows the function 0 runs at a time: every visit gets an error and costs nothing.
# It starts off when first deployed. Keep it off between lab sessions; a later deploy doesn't change this setting.
set -euo pipefail
export AWS_PROFILE="${AWS_PROFILE:-agentcore-lab}" AWS_REGION="${AWS_REGION:-us-east-1}"
STACK="AgentCore-p05guardrails-default"
FUNCTION=$(aws cloudformation describe-stacks --stack-name "$STACK" \
  --query "Stacks[0].Outputs[?Description=='The attacker site function (attack-lab/site.sh switches it on and off)'].OutputValue" --output text)
if [ -z "$FUNCTION" ] || [ "$FUNCTION" = "None" ]; then
  echo "The attacker site isn't deployed (no function in $STACK)." >&2; exit 1
fi
case "${1:-status}" in
  off) aws lambda put-function-concurrency --function-name "$FUNCTION" --reserved-concurrent-executions 0 >/dev/null ;;
  on) aws lambda delete-function-concurrency --function-name "$FUNCTION" ;;
  status) ;;
  *) echo "Usage: $0 on|off|status" >&2; exit 2 ;;
esac
LIMIT=$(aws lambda get-function-concurrency --function-name "$FUNCTION" --query ReservedConcurrentExecutions --output text)
if [ "$LIMIT" = "0" ]; then echo "Attacker site: OFF (no visits allowed)"; else echo "Attacker site: ON"; fi

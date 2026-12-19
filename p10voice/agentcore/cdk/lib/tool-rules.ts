import { Fn } from 'aws-cdk-lib';
import { CfnGateway, CfnGatewayTarget, CfnPolicy, CfnPolicyEngine } from 'aws-cdk-lib/aws-bedrockagentcore';
import { Construct } from 'constructs';

// Where a rule names the Gateway; replaced with the real Gateway ARN at deploy time.
const GATEWAY = '{{gateway}}';

/**
 * NEW in P5. Cedar rules on the Gateway's tools: checked by AgentCore Policy on EVERY tool call,
 * whoever asked for it (the user, the model, or a web page that tricked the model).
 *
 * How Cedar decides: everything is refused unless a permit rule allows it (default deny), and
 * a forbid rule beats any permit (forbid wins). So a new tool added to the Gateway later is
 * refused until someone writes a rule for it.
 *
 * The policy engine and its attachment to the Gateway live in agentcore.json (made with
 * `agentcore add policy-engine`); its mode there is LOG_ONLY (only record what would be
 * refused) or ENFORCE. The rules live here instead, because a rule that names a tool must
 * name the Gateway's exact ARN, which only exists once the Gateway does. Here we can read it
 * from the Gateway itself, so the same code works in any account.
 *
 * In a rule: `principal` is the caller (for an AWS_IAM Gateway, an AgentCore::IamEntity: the
 * agent's role), `action` is "<target>___<tool>", and context.input holds the tool's inputs.
 * Write limits inside permits: an error skips a rule, which fails closed for a permit but open
 * for a forbid. A JSON "number" (like amount) is a Cedar decimal, compared with methods such as
 * .greaterThan(decimal("10000.0")); a JSON "integer" (like days) is compared with <, >=.
 */
const RULES: { name: string; description: string; statement: string }[] = [
  {
    name: 'allow_convert',
    description: 'Convert currency: more than 0 and at most 10,000',
    // The limit is IN the permit so that it fails closed: if the condition can't be worked out
    // (an amount sent as text, or too big for a Cedar decimal), Cedar skips the rule, no permit
    // applies, and the call is refused. A limit only in a forbid would fail OPEN: a skipped
    // forbid leaves the permit standing. (Found by the independent review.)
    statement:
      `permit(principal is AgentCore::IamEntity, action == AgentCore::Action::"currency___convert_currency", resource == AgentCore::Gateway::"${GATEWAY}") ` +
      'when { context.input.amount.greaterThan(decimal("0.0")) && context.input.amount.lessThanOrEqual(decimal("10000.0")) };',
  },
  {
    name: 'cap_convert',
    description: 'Never convert more than 10,000, or zero or less, even if a later permit allows it',
    // A second layer: if someone adds a broader permit one day, this forbid still wins.
    // Its principal is scoped like the permits: AgentCore refuses a rule that, for some kind of
    // caller, could only ever deny ("Overly Restrictive"); with plain `principal` it also
    // covered OAuth users, who have no permit at all. (Found by our first deploy.)
    statement:
      `forbid(principal is AgentCore::IamEntity, action == AgentCore::Action::"currency___convert_currency", resource == AgentCore::Gateway::"${GATEWAY}") ` +
      'when { context.input.amount.greaterThan(decimal("10000.0")) || context.input.amount.lessThanOrEqual(decimal("0.0")) };',
  },
  {
    name: 'allow_history',
    description: 'Rate history for 1 to 92 days back',
    // days is optional in the tool. Cedar's checker only lets you read an optional input after
    // `has` in the same && chain, so "no days OR days in range" (with ||) is refused; it's
    // two rules instead. (Found by our second deploy.)
    statement:
      `permit(principal is AgentCore::IamEntity, action == AgentCore::Action::"currency___rate_history", resource == AgentCore::Gateway::"${GATEWAY}") ` +
      'when { context.input has days && context.input.days >= 1 && context.input.days <= 92 };',
  },
  {
    name: 'allow_history_default',
    description: 'Rate history with no days given (the tool then uses 30)',
    statement:
      `permit(principal is AgentCore::IamEntity, action == AgentCore::Action::"currency___rate_history", resource == AgentCore::Gateway::"${GATEWAY}") ` +
      'unless { context.input has days };',
  },
];

export class ToolRules extends Construct {
  constructor(scope: Construct, id: string) {
    super(scope, id);
    const all = scope.node.findAll();
    const gateway = all.find((c): c is CfnGateway => c instanceof CfnGateway);
    const engine = all.find((c): c is CfnPolicyEngine => c instanceof CfnPolicyEngine);
    if (!gateway || !engine) {
      throw new Error('ToolRules needs a Gateway and a policy engine (see agentcore.json)');
    }
    const targets = all.filter((c): c is CfnGatewayTarget => c instanceof CfnGatewayTarget);
    // NEW in P6: a rule's name must be unique in the whole account and Region, not only in its
    // engine (P6's first deploy failed: "Policy with the same name already exists", P5's rules).
    // So each name starts like the engine's: p10voice_default_cap_convert.
    const prefix = engine.name.replace(/tool_rules$/, '');

    const permits: CfnPolicy[] = [];
    // NEW in P10: permits first, then forbids. AgentCore checks each new rule against the rules already
    // there; a forbid created before its tool's permit looks like "this refuses everything" and is
    // rejected as Overly Restrictive (P10's first deploy: cap_convert raced allow_convert and lost).
    const ordered = [...RULES].sort((x, y) => Number(x.statement.startsWith('forbid')) - Number(y.statement.startsWith('forbid')));
    for (const rule of ordered) {
      const [before, after] = rule.statement.split(GATEWAY);
      const policy = new CfnPolicy(this, rule.name, {
        name: `${prefix}${rule.name}`,
        description: rule.description,
        policyEngineId: engine.attrPolicyEngineId,
        definition: { policy: { statement: Fn.join('', [before, gateway.attrGatewayArn, after]) } },
        enforcementMode: 'ACTIVE', // the Gateway's mode (agentcore.json) decides LOG_ONLY or ENFORCE
        validationMode: 'FAIL_ON_ANY_FINDINGS', // refuse a rule that names an unknown tool or input
      });
      // The rules are checked against the Gateway's tools, so create them after the tools exist
      targets.forEach((target) => policy.addDependency(target));
      if (rule.statement.startsWith('forbid')) {
        permits.forEach((permit) => policy.addDependency(permit));
      } else {
        permits.push(policy);
      }
    }
  }
}

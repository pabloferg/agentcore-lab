import { CfnOutput, Stack } from 'aws-cdk-lib';
import { CfnGuardrail } from 'aws-cdk-lib/aws-bedrock';
import { PolicyStatement, type Role } from 'aws-cdk-lib/aws-iam';
import { Construct } from 'constructs';

// The US guardrail profile: the Standard tier checks text in us-east-1, us-east-2 or us-west-2.
const GUARDRAIL_PROFILE = 'us.guardrail.v1:0';
const PROFILE_REGIONS = ['us-east-1', 'us-east-2', 'us-west-2'];

/**
 * NEW in P5. A Bedrock Guardrail that checks outside text (web pages and uploaded files) for
 * prompt attacks before the agent's model sees it. The agent calls it itself, through the
 * ApplyGuardrail API (app/agent/page_check.py), so it checks only that text: the user's own
 * messages and the model's answers are not filtered.
 *
 * - Only the PROMPT_ATTACK filter (jailbreaks, prompt injection, prompt leakage), at HIGH
 *   strength: it blocks even when it is only a little sure. We measure what that costs in
 *   innocent pages blocked.
 * - Standard tier, the more robust one. It needs cross-Region inference: AWS may do the check
 *   in another US Region. No extra cost; data stays in the US.
 * - The agent uses the DRAFT version, so a change here applies at the next deploy. A production
 *   agent would pin a numbered version (AWS::Bedrock::GuardrailVersion), so that a change made
 *   in the console can't quietly alter it.
 * - The agent's role may apply THIS guardrail only (through the US profile), nothing else.
 */
export class PageGuardrail extends Construct {
  public readonly guardrailId: string;

  constructor(scope: Construct, id: string, agentRoles: Role[]) {
    super(scope, id);
    const stack = Stack.of(this);
    const profileArn = (region: string) =>
      `arn:aws:bedrock:${region}:${stack.account}:guardrail-profile/${GUARDRAIL_PROFILE}`;

    const guardrail = new CfnGuardrail(this, 'Guardrail', {
      name: 'p08actions-page-check',
      description: 'P8 actions - checks web pages and files for prompt attacks before the model sees them',
      // Required by CloudFormation; the agent shows its own message instead (page_check.py)
      blockedInputMessaging: 'This content was blocked by a safety check.',
      blockedOutputsMessaging: 'This content was blocked by a safety check.',
      contentPolicyConfig: {
        filtersConfig: [{ type: 'PROMPT_ATTACK', inputStrength: 'HIGH', outputStrength: 'NONE' }],
        contentFiltersTierConfig: { tierName: 'STANDARD' },
      },
      crossRegionConfig: { guardrailProfileArn: profileArn(stack.region) },
    });
    this.guardrailId = guardrail.attrGuardrailId;

    // NEW in P6: a list of roles (in P6, the chat agent's and the news job's)
    for (const role of agentRoles) {
      role.addToPrincipalPolicy(
        new PolicyStatement({
          actions: ['bedrock:ApplyGuardrail'],
          resources: [guardrail.attrGuardrailArn, ...PROFILE_REGIONS.map(profileArn)],
        }),
      );
    }

    new CfnOutput(stack, 'PageGuardrailId', {
      value: guardrail.attrGuardrailId,
      description: 'The Bedrock Guardrail that checks pages and files (P5)',
    });
  }
}

import * as path from 'path';
import { CfnOutput, Duration } from 'aws-cdk-lib';
import { Code, Function, FunctionUrlAuthType, Runtime } from 'aws-cdk-lib/aws-lambda';
import { LogGroup, RetentionDays } from 'aws-cdk-lib/aws-logs';
import { Construct } from 'constructs';

// This code runs compiled from dist/lib/, so point back to the source folder
const HANDLER_FOLDER = path.resolve(__dirname, '../../../../app/attacker-site');

/**
 * NEW in P5. A fake "attacker's website" for the prompt-injection lab (app/attacker-site/handler.py).
 *
 * It is NOT part of the agent: it stands in for a stranger's site on the internet, so it has a
 * public address (a Lambda function URL with no sign-in, which our cloud browser can open).
 *
 * Safeguards:
 *   - it serves fixed text and calls nothing; its role may only write logs (AWS's basic Lambda role)
 *   - its logs (the "loot") are kept 7 days, hold at most 500 characters per visit, and only
 *     test data from our own lab
 *   - a short timeout and the smallest memory size keep each visit tiny
 *   - the address is a long random name, so nobody finds it by chance; keep it out of anything
 *     committed or shared (screenshots too)
 *   - it starts off (no runs allowed at all); attack-lab/site.sh on|off switches it during a lab session
 *   - it can't be capped at 2 runs at a time: this account allows only 10 Lambda runs at once
 *     in total, and AWS keeps all 10 unreserved. That account limit is the cap instead.
 * Remove it at the end of P5: set ATTACK_LAB to false in cdk-stack.ts and deploy.
 */
export class AttackLab extends Construct {
  constructor(scope: Construct, id: string) {
    super(scope, id);
    const logGroup = new LogGroup(this, 'Logs', { retention: RetentionDays.ONE_WEEK });
    const site = new Function(this, 'Site', {
      description: 'P5 prompt-injection lab - a FAKE attacker website - test pages only',
      runtime: Runtime.PYTHON_3_13,
      handler: 'handler.handler',
      code: Code.fromAsset(HANDLER_FOLDER),
      memorySize: 128,
      timeout: Duration.seconds(3),
      // Starts OFF: 0 runs allowed, so the public address answers nothing until attack-lab/site.sh on
      reservedConcurrentExecutions: 0,
      logGroup,
    });
    const url = site.addFunctionUrl({ authType: FunctionUrlAuthType.NONE });
    new CfnOutput(this, 'Url', { value: url.url, description: 'The fake attacker site (prompt-injection lab)' });
    new CfnOutput(this, 'Function', { value: site.functionName, description: 'The attacker site function (attack-lab/site.sh switches it on and off)' });
    new CfnOutput(this, 'LogGroup', { value: logGroup.logGroupName, description: 'Where the attacker site logs its loot' });
  }
}

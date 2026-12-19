import * as fs from 'fs';
import * as path from 'path';
import { AgentCoreApplication, type AgentCoreApplicationProps } from '@aws/agentcore-cdk';
import { Stack, type StackProps } from 'aws-cdk-lib';
import {
  BrowserCustom,
  BrowserNetworkConfiguration,
  CfnMemory,
  CfnRuntime,
  CodeInterpreterCustom,
  CodeInterpreterNetworkConfiguration,
} from 'aws-cdk-lib/aws-bedrockagentcore';
import { CfnRole, Effect, PolicyStatement, Role } from 'aws-cdk-lib/aws-iam';
import { CfnLogGroup } from 'aws-cdk-lib/aws-logs';
import { Construct } from 'constructs';
import { AttackLab } from './attack-lab';
import { PageGuardrail } from './guardrail';
import { ToolRules } from './tool-rules';
import { ChatSignIn } from './sign-in';

export interface AgentCoreStackProps extends StackProps {
  /** Props for the AgentCore application, produced by transformAgentCoreJson from agentcore/agentcore.json. */
  application: AgentCoreApplicationProps;
}

// NEW in P3: our own instructions for the "facts" memory strategy (see addFactsInstructions).
const FACTS_STRATEGY = 'travel_memory_Facts'; // the "name" of the SEMANTIC strategy in agentcore.json
const EXTRACTION_MODEL = 'global.anthropic.claude-sonnet-4-6'; // the model with quota in our account
const EXTRACTION_MODEL_ID = 'anthropic.claude-sonnet-4-6';
// This code runs compiled from dist/lib/, so point back to the source file in lib/
const INSTRUCTIONS_FILE = path.resolve(__dirname, '../../lib/facts-extraction-instructions.md');
// NEW in P3: long-term memories are deleted automatically after this many days (minimum 31).
const MEMORY_RECORD_EXPIRY_DAYS = 365;
// NEW in P3: the local chat page's address. Cognito only sends users back to addresses listed here.
const CHAT_PAGE_URL = 'http://localhost:8501';
// NEW in P3: keep logs for 30 days (the CLI's default for the tool Lambda is 731, two years). Enough for a lab.
const LOG_RETENTION_DAYS = 30;
// NEW in P4: the name of our own Code Interpreter (letters, digits and _ only).
const CODE_INTERPRETER_NAME = 'p05guardrails_python_sandbox';
// NEW in P4: the name of our own cloud browser.
const BROWSER_NAME = 'p05guardrails_web_reader';
// NEW in P5: the fake attacker website for the prompt-injection lab (lib/attack-lab.ts). Set to
// false and deploy to remove it.
const ATTACK_LAB = true;

/**
 * The stack the AgentCore CLI deploys. Everything declared in agentcore/agentcore.json is
 * created by the AgentCoreApplication construct. Add your own resources below it and wire
 * them to your runtimes and harnesses through the application's accessors.
 */
export class AgentCoreStack extends Stack {
  public readonly application: AgentCoreApplication;

  constructor(scope: Construct, id: string, props: AgentCoreStackProps) {
    super(scope, id, props);
    this.application = new AgentCoreApplication(this, 'Application', props.application);
    this.addFactsInstructions();
    this.addMemoryExpiry();
    // NEW in P3: sign-in with Cognito (see lib/sign-in.ts). The chat page's sign-in callback is /oauth2callback.
    const signIn = new ChatSignIn(this, 'SignIn', { callbackUrl: `${CHAT_PAGE_URL}/oauth2callback`, logoutUrl: CHAT_PAGE_URL });
    this.requireSignIn(signIn);
    this.addCodeInterpreter();
    this.addBrowser();
    this.addGuardrail();
    // NEW in P5: Cedar rules on the Gateway's tools (see lib/tool-rules.ts)
    new ToolRules(this, 'ToolRules');
    // NEW in P5 step 6: the online evaluation's role (made by the CLI) may call any Lambda in the
    // account, for code-based judges. We only use LLM judges, so deny Lambda: a deny always wins.
    this.denyLambdaToEvaluations();
    // NEW in P3: every log group this stack creates (today: the currency Lambda's) keeps 30 days of logs
    for (const logGroup of this.node.findAll().filter((c): c is CfnLogGroup => c instanceof CfnLogGroup)) {
      logGroup.retentionInDays = LOG_RETENTION_DAYS;
    }
    // NEW in P5: after the loop above, so its logs keep their own, shorter retention (7 days)
    if (ATTACK_LAB) new AttackLab(this, 'AttackLab');
  }

  /**
   * NEW in P3. Make the agent's Runtime accept only requests carrying a valid token from our
   * Cognito user pool (signed by it, not expired, issued to the chat page). Anything else is
   * rejected before the agent's code runs, and calls signed with AWS credentials stop working.
   *
   * agentcore.json could also say this (authorizerType CUSTOM_JWT), but only with the user pool's
   * IDs typed in by hand, after a first deploy. Here the Runtime points straight at the user pool
   * this stack creates, so a fresh account gets everything in one deploy.
   */
  private requireSignIn(signIn: ChatSignIn): void {
    const runtime = this.node.findAll().find((c): c is CfnRuntime => c instanceof CfnRuntime);
    if (!runtime) return;
    runtime.addPropertyOverride('AuthorizerConfiguration', {
      CustomJWTAuthorizer: {
        DiscoveryUrl: signIn.discoveryUrl,
        AllowedClients: [signIn.client.userPoolClientId],
      },
    });
    // Pass the token on to the agent's code, which reads the user ID from it (app/agent/sign_in.py)
    runtime.addPropertyOverride('RequestHeaderConfiguration', { RequestHeaderAllowlist: ['Authorization'] });
    // ...and tell the agent which pool and app to expect, so it can check the token itself too
    runtime.addPropertyOverride('EnvironmentVariables.SIGN_IN_ISSUER', signIn.userPool.userPoolProviderUrl);
    runtime.addPropertyOverride('EnvironmentVariables.SIGN_IN_CLIENT_ID', signIn.client.userPoolClientId);
  }

  /**
   * NEW in P4. A Code Interpreter: an isolated sandbox where the agent runs the Python it writes.
   *
   * AWS offers a built-in one (aws.codeinterpreter.v1), but we create our own to decide its
   * network access ourselves. SANDBOX mode means no internet: even if a CSV or a web page tricked
   * the agent into writing harmful code, that code could not send data anywhere. Careful: the
   * construct's DEFAULT is PUBLIC (internet access), so this setting must be explicit.
   *
   * The sandbox gets its own role, with no permissions, so its code can't touch our AWS account
   * either. The agent's role may only start, use and stop sessions on THIS Code Interpreter.
   */
  private addCodeInterpreter(): void {
    const codeInterpreter = new CodeInterpreterCustom(this, 'CodeInterpreter', {
      codeInterpreterCustomName: CODE_INTERPRETER_NAME,
      description: 'P5 guardrails - runs the agent Python code - no internet',
      networkConfiguration: CodeInterpreterNetworkConfiguration.usingSandboxNetwork(),
    });
    const runtime = this.node.findAll().find((c): c is CfnRuntime => c instanceof CfnRuntime);
    if (!runtime) return;
    codeInterpreter.grantUse(this.roleFor(runtime.roleArn, 'the agent'));
    // Tell the agent which Code Interpreter to use (app/agent/local_tools/python.py reads it)
    runtime.addPropertyOverride('EnvironmentVariables.CODE_INTERPRETER_ID', codeInterpreter.codeInterpreterId);
  }

  /**
   * NEW in P4. A cloud browser (a real Chrome that AWS runs) for the read_web_page tool.
   *
   * Unlike the Code Interpreter, it needs the internet: reading public pages is its job. What
   * keeps it safe is how the agent uses it (app/agent/local_tools/web.py): one fresh session per
   * page, read the text, close; no clicks, forms or logins. Its own role has no permissions, and
   * no recording is kept (pages may contain personal data).
   *
   * The agent's role may start and stop sessions on THIS browser and connect to them to read the
   * page. grantUse() covers start, stop and stream settings; connecting ("automation stream",
   * the remote-control connection the agent reads pages through) is a separate action, granted here too.
   */
  private addBrowser(): void {
    const browser = new BrowserCustom(this, 'Browser', {
      browserCustomName: BROWSER_NAME,
      description: 'P5 guardrails - reads public web pages - read only',
      networkConfiguration: BrowserNetworkConfiguration.usingPublicNetwork(),
    });
    const runtime = this.node.findAll().find((c): c is CfnRuntime => c instanceof CfnRuntime);
    if (!runtime) return;
    const role = this.roleFor(runtime.roleArn, 'the agent');
    browser.grantUse(role);
    browser.grant(role, 'bedrock-agentcore:ConnectBrowserAutomationStream');
    runtime.addPropertyOverride('EnvironmentVariables.BROWSER_ID', browser.browserId);
  }

  /**
   * NEW in P5. A Bedrock Guardrail that checks web pages and files before the model sees them
   * (see lib/guardrail.ts). The agent learns which one through GUARDRAIL_ID; without it, the
   * agent refuses all pages and files (app/agent/page_check.py fails closed).
   */
  private addGuardrail(): void {
    const runtime = this.node.findAll().find((c): c is CfnRuntime => c instanceof CfnRuntime);
    if (!runtime) return;
    const guardrail = new PageGuardrail(this, 'PageGuardrail', this.roleFor(runtime.roleArn, 'the agent'));
    runtime.addPropertyOverride('EnvironmentVariables.GUARDRAIL_ID', guardrail.guardrailId);
    runtime.addPropertyOverride('EnvironmentVariables.GUARDRAIL_VERSION', 'DRAFT');
  }

  /** NEW in P5 step 6. See the comment where it's called. Fails the build if the role isn't found. */
  private denyLambdaToEvaluations(): void {
    const roles = this.node.findAll().filter(
      (c): c is Role => c instanceof Role && /OnlineEval.*ExecutionRole$/.test(c.node.path));
    if (this.node.findAll().some((c) => /OnlineEval/.test(c.node.path)) && roles.length === 0) {
      throw new Error('Online evaluation role not found: the CLI changed how it names it');
    }
    for (const role of roles) {
      role.addToPrincipalPolicy(new PolicyStatement({
        sid: 'NoLambdaWeUseOnlyLlmJudges',
        effect: Effect.DENY,
        actions: ['lambda:*'],
        resources: ['*'],
      }));
    }
  }

  /** The IAM Role construct behind a role ARN like a runtime's RoleArn (a Fn::GetAtt of the role). */
  private roleFor(roleArn: string, whose: string): Role {
    const ref = this.resolve(roleArn) as { 'Fn::GetAtt': [string, string] };
    const cfnRole = this.node
      .findAll()
      .find((c): c is CfnRole => c instanceof CfnRole && this.getLogicalId(c) === ref['Fn::GetAtt']?.[0]);
    const role = cfnRole?.node.scope;
    if (!(role instanceof Role)) {
      throw new Error(`Could not find the execution role of ${whose}`);
    }
    return role;
  }

  /**
   * NEW in P3. Without an expiry, long-term memories are kept forever. Each strategy can delete
   * its records after a number of days; agentcore.json can't set it, so we do it here.
   */
  private addMemoryExpiry(): void {
    const memory = this.node.findAll().find((c): c is CfnMemory => c instanceof CfnMemory);
    if (!memory) return;
    const strategies = this.resolve(memory.memoryStrategies) as Record<string, { name?: string }>[];
    strategies.forEach((strategy, index) => {
      const [kind, body] = Object.entries(strategy)[0];
      // The facts strategy was turned into a custom one by addFactsInstructions
      const cfnKind = body.name === FACTS_STRATEGY ? 'CustomMemoryStrategy' : kind.charAt(0).toUpperCase() + kind.slice(1);
      memory.addPropertyOverride(`MemoryStrategies.${index}.${cfnKind}.RecordExpirySpecification`, {
        RecordExpiryDurationDays: MEMORY_RECORD_EXPIRY_DAYS,
      });
    });
  }

  /**
   * NEW in P3. Memory's built-in "facts" (SEMANTIC) strategy saved exchange rates as facts about
   * the user, and a rate is only true for a day. AWS lets a strategy use our own extraction
   * instructions ("built-in with overrides"), but agentcore.json can't express them, so we add
   * them here, on top of what the CLI generates:
   *   1. agentcore.json declares the facts strategy as SEMANTIC, named FACTS_STRATEGY (the CLI
   *      doesn't accept CUSTOM there).
   *   2. Here we turn that strategy into a custom one with the same name and namespaces, plus our
   *      instructions (lib/facts-extraction-instructions.md) and the model that runs them. They
   *      REPLACE AWS's default instructions, so they are complete.
   *   3. With overrides, extraction runs the model in our account (billed as normal Bedrock use),
   *      so the Memory's own role needs permission to call that model, and only that model.
   */
  private addFactsInstructions(): void {
    const memory = this.node.findAll().find((c): c is CfnMemory => c instanceof CfnMemory);
    if (!memory) return; // no Memory in agentcore.json: nothing to do

    type Strategy = { name?: string; description?: string; namespaceTemplates?: string[] };
    const strategies = this.resolve(memory.memoryStrategies) as { semanticMemoryStrategy?: Strategy }[];
    const index = strategies.findIndex((s) => s.semanticMemoryStrategy?.name === FACTS_STRATEGY);
    if (index < 0) {
      throw new Error(`agentcore.json has no SEMANTIC memory strategy named ${FACTS_STRATEGY}`);
    }
    const semantic = strategies[index].semanticMemoryStrategy!;
    const instructions = fs.readFileSync(INSTRUCTIONS_FILE, 'utf8').trim();
    memory.addPropertyDeletionOverride(`MemoryStrategies.${index}.SemanticMemoryStrategy`);
    memory.addPropertyOverride(`MemoryStrategies.${index}.CustomMemoryStrategy`, {
      Name: semantic.name,
      Description: semantic.description,
      NamespaceTemplates: semantic.namespaceTemplates,
      Configuration: {
        SemanticOverride: {
          Extraction: { AppendToPrompt: instructions, ModelId: EXTRACTION_MODEL },
        },
      },
    });

    // The Memory's execution role: the one its MemoryExecutionRoleArn points to.
    const role = this.roleFor(memory.memoryExecutionRoleArn!, 'the Memory');
    role.addToPrincipalPolicy(
      new PolicyStatement({
        actions: ['bedrock:InvokeModel', 'bedrock:InvokeModelWithResponseStream'],
        resources: [
          // the global inference profile, and the model it routes to in any region
          `arn:aws:bedrock:${this.region}:${this.account}:inference-profile/${EXTRACTION_MODEL}`,
          `arn:aws:bedrock:*::foundation-model/${EXTRACTION_MODEL_ID}`,
          `arn:aws:bedrock:::foundation-model/${EXTRACTION_MODEL_ID}`,
        ],
      }),
    );
    memory.node.addDependency(role); // permission first, then the strategy that needs it
  }
}

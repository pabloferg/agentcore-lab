import * as fs from 'fs';
import * as path from 'path';
import { AgentCoreApplication, type AgentCoreApplicationProps } from '@aws/agentcore-cdk';
import { RemovalPolicy, Stack, type StackProps } from 'aws-cdk-lib';
import { AttributeType, Billing, TableV2 } from 'aws-cdk-lib/aws-dynamodb';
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
const CODE_INTERPRETER_NAME = 'p08actions_python_sandbox';
// NEW in P4: the name of our own cloud browser.
const BROWSER_NAME = 'p08actions_web_reader';
// NEW in P7: the trip planner's skills (one folder per skill, each with a SKILL.md), uploaded to a private
// bucket. Compiled code runs from dist/lib/, so this points back to the source folder.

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
    // NEW in P8: the agent may add events to a Google calendar, with your OK (app/agent/calendar_actions.py)
    this.addGoogleCalendar();
    // NEW in P5: Cedar rules on the Gateway's tools (see lib/tool-rules.ts)
    new ToolRules(this, 'ToolRules');
    // P6's hourly news job stays in P6, and P7's trip planners stay in P7; P8 starts from P7's chat agent.
    // NEW in P5 step 6: the online evaluation's role (made by the CLI) may call any Lambda in the
    // account, for code-based judges. We only use LLM judges, so deny Lambda: a deny always wins.
    this.denyLambdaToEvaluations();
    // NEW in P3: every log group this stack creates (today: the currency Lambda's) keeps 30 days of logs
    for (const logGroup of this.node.findAll().filter((c): c is CfnLogGroup => c instanceof CfnLogGroup)) {
      logGroup.retentionInDays = LOG_RETENTION_DAYS;
    }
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
    const runtime = this.runtimeNamed('agent'); // the chat runtime only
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
      description: 'P8 actions - runs the agent Python code - no internet',
      networkConfiguration: CodeInterpreterNetworkConfiguration.usingSandboxNetwork(),
    });
    const runtime = this.runtimeNamed('agent');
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
      description: 'P8 actions - reads public web pages - read only',
      networkConfiguration: BrowserNetworkConfiguration.usingPublicNetwork(),
    });
    for (const runtime of [this.runtimeNamed('agent')]) {
      const role = this.roleFor(runtime.roleArn, runtime.agentRuntimeName);
      browser.grantUse(role);
      browser.grant(role, 'bedrock-agentcore:ConnectBrowserAutomationStream');
      runtime.addPropertyOverride('EnvironmentVariables.BROWSER_ID', browser.browserId);
    }
  }

  /**
   * NEW in P5. A Bedrock Guardrail that checks web pages and files before the model sees them
   * (see lib/guardrail.ts). The agent learns which one through GUARDRAIL_ID; without it, the
   * agent refuses all pages and files (app/agent/page_check.py fails closed).
   */
  private addGuardrail(): void {
    const runtimes = [this.runtimeNamed('agent')];
    const guardrail = new PageGuardrail(this, 'PageGuardrail',
      runtimes.map((runtime) => this.roleFor(runtime.roleArn, runtime.agentRuntimeName)));
    for (const runtime of runtimes) {
      runtime.addPropertyOverride('EnvironmentVariables.GUARDRAIL_ID', guardrail.guardrailId);
      runtime.addPropertyOverride('EnvironmentVariables.GUARDRAIL_VERSION', 'DRAFT');
    }
  }

  /**
   * NEW in P8. The CLI already lets the agent fetch Google keys from the token vault (because
   * agentcore.json has the google_calendar credential). Two additions:
   * - CompleteResourceTokenAuth: after you agree at Google, the agent ties that consent to your
   *   sign-in (AgentCore checks your Cognito token), so a consent can't land on someone else's account.
   * - GOOGLE_RETURN_URL: where Google's reply comes back (the chat page). AgentCore also needs it on
   *   the agent's workload identity, set once after the deploy (LAB.md step 4).
   */
  private addGoogleCalendar(): void {
    const runtime = this.runtimeNamed('agent');
    const role = this.roleFor(runtime.roleArn, runtime.agentRuntimeName);
    role.addToPrincipalPolicy(new PolicyStatement({
      sid: 'TieGoogleConsentToTheSignedInUser',
      effect: Effect.ALLOW,
      actions: ['bedrock-agentcore:CompleteResourceTokenAuth'],
      // REVIEW: only this agent's own workload identity and the default token vault, not the account's
      resources: [
        // AWS names it <runtime name>-<random>. Named by pattern: pointing at the runtime itself would
        // make a loop (the runtime waits for this policy, and the policy would wait for the runtime).
        `arn:aws:bedrock-agentcore:${this.region}:${this.account}:workload-identity-directory/default/workload-identity/${this.resolve(runtime.agentRuntimeName)}-*`,
        `arn:aws:bedrock-agentcore:${this.region}:${this.account}:workload-identity-directory/default`,
        `arn:aws:bedrock-agentcore:${this.region}:${this.account}:token-vault/default`,
        `arn:aws:bedrock-agentcore:${this.region}:${this.account}:token-vault/default/*`,
      ],
    }));
    runtime.addPropertyOverride('EnvironmentVariables.GOOGLE_RETURN_URL', `${CHAT_PAGE_URL}/google/return`);
    // Run 1: our narrow Google permission can't LIST calendars, so the agent remembers each user's
    // "AgentCore Lab" calendar id here: one row per signed-in user (their Cognito id -> calendar id).
    // Pay per request (a fraction of a cent), deleted with the stack, encrypted by AWS.
    const calendars = new TableV2(this, 'UserCalendars', {
      partitionKey: { name: 'user', type: AttributeType.STRING },
      billing: Billing.onDemand({ maxReadRequestUnits: 50, maxWriteRequestUnits: 20 }),
      removalPolicy: RemovalPolicy.DESTROY,
    });
    role.addToPrincipalPolicy(new PolicyStatement({
      sid: 'RememberEachUsersCalendar',
      effect: Effect.ALLOW,
      actions: ['dynamodb:GetItem', 'dynamodb:PutItem'],
      resources: [calendars.tableArn],
    }));
    runtime.addPropertyOverride('EnvironmentVariables.CALENDAR_TABLE', calendars.tableName);
  }

  /** NEW in P6: the runtime named `name` in agentcore.json (its full name ends with _name). */
  private runtimeNamed(name: string): CfnRuntime {
    const runtime = this.node.findAll().find((c): c is CfnRuntime =>
      c instanceof CfnRuntime && String(this.resolve(c.agentRuntimeName)).endsWith(`_${name}`));
    if (!runtime) {
      throw new Error(`agentcore.json has no runtime named ${name}`);
    }
    return runtime;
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

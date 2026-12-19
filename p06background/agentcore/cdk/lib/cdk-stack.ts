import * as fs from 'fs';
import * as path from 'path';
import { AgentCoreApplication, type AgentCoreApplicationProps } from '@aws/agentcore-cdk';
import { CfnOutput, Duration, Stack, type StackProps } from 'aws-cdk-lib';
import { Alarm, ComparisonOperator, Metric, TreatMissingData } from 'aws-cdk-lib/aws-cloudwatch';
import { SnsAction } from 'aws-cdk-lib/aws-cloudwatch-actions';
import { Topic } from 'aws-cdk-lib/aws-sns';
import { StringParameter } from 'aws-cdk-lib/aws-ssm';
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
import { NewsWatcher } from './news-watcher';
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
const CODE_INTERPRETER_NAME = 'p06background_python_sandbox';
// NEW in P4: the name of our own cloud browser.
const BROWSER_NAME = 'p06background_web_reader';
// NEW in P6: the hourly news watcher's schedule (lib/news-watcher.ts). false = paused.
const NEWS_SCHEDULE_ON = true;
// NEW in P6: where the news job's settings live (SSM Parameter Store), set by hand, never in the repo:
//   <NEWS_SETTINGS>/user  = the Cognito user ID (sub) whose Memory the news job reads
//   <NEWS_SETTINGS>/email = the one address the news goes to (verified in SES; step 4)
const NEWS_SETTINGS = '/p06background/news';
const NEWS_PROBLEMS = 'AgentCoreLab/P6News'; // CloudWatch namespace for counted problems (news.py, handler.py)
// A NotAction deny refuses everything NOT listed, in every service. The news job's other services
// (the model, the Guardrail, logs, traces, its settings, its code) stay allowed through these:
// kms and sts: the Runtime unlocks its code (in an encrypted bucket) and its own credentials with them.
const NOT_AGENTCORE = ['bedrock:*', 'logs:*', 'xray:*', 'cloudwatch:*', 'ssm:*', 's3:*', 'kms:*', 'sts:*', 'ecr:*'];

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
    // NEW in P6: every hour, a small Lambda looks for new cybersecurity stories (lib/news-watcher.ts)
    const watcher = new NewsWatcher(this, 'NewsWatcher', { scheduleOn: NEWS_SCHEDULE_ON });
    this.addNewsJob(watcher);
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
    const runtime = this.runtimeNamed('agent'); // NEW in P6: the chat runtime only, never the news job's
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
      description: 'P6 background - runs the agent Python code - no internet',
      networkConfiguration: CodeInterpreterNetworkConfiguration.usingSandboxNetwork(),
    });
    const runtime = this.runtimeNamed('agent'); // the news job runs no code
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
      description: 'P6 background - reads public web pages - read only',
      networkConfiguration: BrowserNetworkConfiguration.usingPublicNetwork(),
    });
    // NEW in P6: both runtimes read pages (the news job reads the articles it reports on)
    for (const runtime of [this.runtimeNamed('agent'), this.runtimeNamed('news')]) {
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
    // NEW in P6: both runtimes check outside text before their model sees it
    const runtimes = [this.runtimeNamed('agent'), this.runtimeNamed('news')];
    const guardrail = new PageGuardrail(this, 'PageGuardrail',
      runtimes.map((runtime) => this.roleFor(runtime.roleArn, runtime.agentRuntimeName)));
    for (const runtime of runtimes) {
      runtime.addPropertyOverride('EnvironmentVariables.GUARDRAIL_ID', guardrail.guardrailId);
      runtime.addPropertyOverride('EnvironmentVariables.GUARDRAIL_VERSION', 'DRAFT');
    }
  }

  /**
   * NEW in P6. The background news job: its own Runtime ("news" in agentcore.json, running
   * app/agent/news.py), started only by the news watcher Lambda.
   *
   * It has no sign-in setting, so it uses AWS's default: only callers with an AWS permission to
   * invoke it (IAM) get in. We give that permission to the watcher alone (plus account admins).
   *
   * The CLI gives every runtime the same powers (Memory, the Gateway, the model). The news job
   * needs less, so a DENY (which always wins) takes away what it must never do: call the currency
   * tools, run code, or WRITE to Memory. Articles are outside text: like files in P4, nothing in
   * them may become a memory about the user. It may read Memory, and read its own settings.
   */
  private addNewsJob(watcher: NewsWatcher): void {
    const news = this.runtimeNamed('news');
    const role = this.roleFor(news.roleArn, 'the news job');
    news.addPropertyOverride('EnvironmentVariables.NEWS_USER_PARAMETER', `${NEWS_SETTINGS}/user`);
    role.addToPrincipalPolicy(new PolicyStatement({
      sid: 'ReadNewsSettings',
      actions: ['ssm:GetParameter'],
      resources: [`arn:aws:ssm:${this.region}:${this.account}:parameter${NEWS_SETTINGS}/*`],
    }));
    // Security review: a list of forbidden actions misses whatever the CLI grants next. So the
    // news job is refused EVERY AgentCore action except the few it uses (NotAction = "all but").
    role.addToPrincipalPolicy(new PolicyStatement({
      sid: 'NewsJobOnlyReads',
      effect: Effect.DENY,
      notActions: [
        'bedrock-agentcore:RetrieveMemoryRecords', // search the user's memories (read only)
        'bedrock-agentcore:StartBrowserSession', // read the article in our cloud browser
        'bedrock-agentcore:StopBrowserSession',
        'bedrock-agentcore:UpdateBrowserStream',
        'bedrock-agentcore:ConnectBrowserAutomationStream',
        'bedrock-agentcore:GetWorkloadAccessToken', // the Runtime's own identity plumbing
        'bedrock-agentcore:GetWorkloadAccessTokenForJWT',
        'bedrock-agentcore:GetWorkloadAccessTokenForUserId',
        'ses:SendEmail', // step 4: the news email
        'dynamodb:UpdateItem', // step 4: mark a story as emailed, count emails per day
      ].concat(NOT_AGENTCORE),
      resources: ['*'],
    }));
    // ...and it may call one model only (the CLI allows every model)
    role.addToPrincipalPolicy(new PolicyStatement({
      sid: 'NewsJobOneModel',
      effect: Effect.DENY,
      actions: ['bedrock:InvokeModel', 'bedrock:InvokeModelWithResponseStream'],
      notResources: [
        `arn:aws:bedrock:${this.region}:${this.account}:inference-profile/${EXTRACTION_MODEL}`,
        `arn:aws:bedrock:*::foundation-model/${EXTRACTION_MODEL_ID}`,
        `arn:aws:bedrock:::foundation-model/${EXTRACTION_MODEL_ID}`,
      ],
    }));
    // NEW in step 4: the email. SES sends only from and to verified addresses (sandbox mode), and the
    // code reads the one address from NEWS_SETTINGS/email. The job may update rows in the watcher's
    // table (to mark a story as emailed) but not add or delete any.
    news.addPropertyOverride('EnvironmentVariables.NEWS_EMAIL_PARAMETER', `${NEWS_SETTINGS}/email`);
    news.addPropertyOverride('EnvironmentVariables.SEEN_TABLE', watcher.table.tableName);
    // Review: only the fields the email step uses (a story's emailed_at; the day's email count),
    // never a story's status, and never the watcher's own daily count (quota#...).
    role.addToPrincipalPolicy(new PolicyStatement({
      sid: 'MarkEmailedStories',
      actions: ['dynamodb:UpdateItem'],
      resources: [watcher.table.tableArn],
      conditions: {
        'ForAllValues:StringEquals': { 'dynamodb:Attributes': ['id', 'emailed_at', 'used', 'expires_at'] },
        StringEqualsIfExists: { 'dynamodb:ReturnValues': ['NONE'] },
      },
    }));
    role.addToPrincipalPolicy(new PolicyStatement({
      sid: 'NotTheWatchersCount',
      effect: Effect.DENY,
      actions: ['dynamodb:UpdateItem'],
      resources: [watcher.table.tableArn],
      conditions: { 'ForAnyValue:StringLike': { 'dynamodb:LeadingKeys': ['quota#*'] } },
    }));
    // Review: send only from and to the one address. CloudFormation reads it from Parameter Store
    // at deploy time, so it is never in the repo; if the setting is missing, the deploy stops.
    const address = StringParameter.valueForStringParameter(this, `${NEWS_SETTINGS}/email`);
    role.addToPrincipalPolicy(new PolicyStatement({
      sid: 'SendTheNewsEmail',
      actions: ['ses:SendEmail'],
      resources: [`arn:aws:ses:${this.region}:${this.account}:identity/${address}`],
      conditions: {
        StringEquals: { 'ses:FromAddress': address },
        'ForAllValues:StringEquals': { 'ses:Recipients': [address] },
      },
    }));
    // Problems (no settings, a failed story or email, a failed handover) are counted in CloudWatch;
    // an alarm sends a message to an SNS topic. Its email subscription is added by hand (LAB.md),
    // so the address never goes in the repo.
    const countProblems = new PolicyStatement({
      actions: ['cloudwatch:PutMetricData'],
      resources: ['*'], // PutMetricData has no resource; the condition limits it to our namespace
      conditions: { StringEquals: { 'cloudwatch:namespace': NEWS_PROBLEMS } },
    });
    role.addToPrincipalPolicy(countProblems);
    watcher.function.addToRolePolicy(countProblems);
    const alarms = new Topic(this, 'NewsAlarms', { topicName: 'p06background-news-alarms', enforceSSL: true });
    const problems = new Alarm(this, 'NewsProblems', {
      alarmName: 'p06background-news-problems',
      alarmDescription: 'P6: the news job or the watcher had a problem in the last hour (see their logs)',
      metric: new Metric({ namespace: NEWS_PROBLEMS, metricName: 'Problems', statistic: 'Sum', period: Duration.hours(1) }),
      threshold: 1,
      evaluationPeriods: 1,
      comparisonOperator: ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
      treatMissingData: TreatMissingData.NOT_BREACHING,
    });
    const watcherErrors = new Alarm(this, 'NewsWatcherErrors', {
      alarmName: 'p06background-news-watcher-errors',
      alarmDescription: 'P6: the hourly news watcher Lambda crashed (see its log)',
      metric: watcher.function.metricErrors({ period: Duration.hours(1) }),
      threshold: 1,
      evaluationPeriods: 1,
      comparisonOperator: ComparisonOperator.GREATER_THAN_OR_EQUAL_TO_THRESHOLD,
      treatMissingData: TreatMissingData.NOT_BREACHING,
    });
    for (const alarm of [problems, watcherErrors]) alarm.addAlarmAction(new SnsAction(alarms));
    new CfnOutput(this, 'NewsAlarmsTopic', { value: alarms.topicArn, description: 'Subscribe your email to it (LAB.md)' });

    // The watcher may start the news job, and nothing else in AgentCore
    watcher.function.addEnvironment('NEWS_RUNTIME_ARN', news.attrAgentRuntimeArn);
    watcher.function.addToRolePolicy(new PolicyStatement({
      actions: ['bedrock-agentcore:InvokeAgentRuntime'],
      resources: [news.attrAgentRuntimeArn, `${news.attrAgentRuntimeArn}/*`],
    }));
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

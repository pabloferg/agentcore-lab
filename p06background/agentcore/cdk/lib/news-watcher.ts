import * as path from 'path';
import { CfnOutput, Duration, RemovalPolicy } from 'aws-cdk-lib';
import { AttributeType, Billing, TableV2 } from 'aws-cdk-lib/aws-dynamodb';
import { Code, Function, Runtime } from 'aws-cdk-lib/aws-lambda';
import { LogGroup, RetentionDays } from 'aws-cdk-lib/aws-logs';
import { Schedule, ScheduleExpression } from 'aws-cdk-lib/aws-scheduler';
import { LambdaInvoke } from 'aws-cdk-lib/aws-scheduler-targets';
import { Construct } from 'constructs';

// This code runs compiled from dist/lib/, so point back to the source folder
const HANDLER_FOLDER = path.resolve(__dirname, '../../../../app/watcher');

export interface NewsWatcherProps {
  /** false = the schedule exists but doesn't run (switch it off without deleting anything) */
  readonly scheduleOn: boolean;
}

/**
 * NEW in P6. The cheap half of the background agent: every hour, a small Lambda reads the BBC
 * Technology feed and picks out new cybersecurity stories (app/watcher/handler.py). No model runs
 * unless it finds one, which is what keeps a watcher affordable.
 *
 *   EventBridge Scheduler --every hour--> watcher Lambda --> DynamoDB "seen stories"
 *
 * Safeguards:
 *   - nobody can call the Lambda from outside: no public address; only the schedule's own role
 *     may invoke it (and account admins)
 *   - its role may only add and update rows in the seen-stories table (plus write its own logs):
 *     not read, scan or delete
 *   - it reads one fixed feed address: no redirects, at most 1 MB, 15 s in total; runs at most 30 s
 *   - at most 5 new stories per run and 10 per day, whatever the feed holds
 *   - the table forgets each story after 30 days (DynamoDB's time-to-live), so it can't grow forever
 *   - a failed run is not retried, by the schedule or by Lambda: the next hour's run looks again
 */
export class NewsWatcher extends Construct {
  public readonly function: Function;
  public readonly table: TableV2; // NEW in step 4: the news job marks emailed stories here

  constructor(scope: Construct, id: string, props: NewsWatcherProps) {
    super(scope, id);

    const seen = this.table = new TableV2(this, 'SeenStories', {
      partitionKey: { name: 'id', type: AttributeType.STRING },
      billing: Billing.onDemand(), // pay per read/write: a few hundred a day here, fractions of a cent
      timeToLiveAttribute: 'expires_at',
      removalPolicy: RemovalPolicy.DESTROY, // a lab: deleting the stack deletes the table
    });

    this.function = new Function(this, 'Function', {
      description: 'P6 news watcher - reads the BBC Technology feed, picks new cybersecurity stories',
      runtime: Runtime.PYTHON_3_13,
      handler: 'handler.handler',
      code: Code.fromAsset(HANDLER_FOLDER),
      memorySize: 128,
      timeout: Duration.seconds(90), // NEW in step 3: feed (25 s at most) + news job's answer (50 s at most)
      environment: { SEEN_TABLE: seen.tableName },
      logGroup: new LogGroup(this, 'Logs', { retention: RetentionDays.ONE_MONTH, removalPolicy: RemovalPolicy.DESTROY }),
      retryAttempts: 0, // the schedule starts it "asynchronously", and Lambda would otherwise retry twice
    });
    // Only what handler.py does: add a row if new (PutItem) and count the day's quota (UpdateItem)
    seen.grant(this.function, 'dynamodb:PutItem', 'dynamodb:UpdateItem');

    new Schedule(this, 'Hourly', {
      description: 'P6: run the news watcher every hour',
      schedule: ScheduleExpression.rate(Duration.hours(1)),
      target: new LambdaInvoke(this.function, { retryAttempts: 0, maxEventAge: Duration.minutes(15) }),
      enabled: props.scheduleOn,
    });

    new CfnOutput(scope, 'NewsWatcherFunction', {
      description: 'The news watcher Lambda (aws lambda invoke runs it once by hand)',
      value: this.function.functionName,
    });
  }
}

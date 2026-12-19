import { createHash } from 'crypto';
import { CfnOutput, Duration, RemovalPolicy, Stack } from 'aws-cdk-lib';
import * as cognito from 'aws-cdk-lib/aws-cognito';
import { Construct } from 'constructs';

export interface ChatSignInProps {
  /** Where Cognito sends the browser back after sign-in (the chat page's callback). */
  readonly callbackUrl: string;
  /** Where Cognito sends the browser after sign-out. */
  readonly logoutUrl: string;
}

/**
 * NEW in P3: sign-in for the chat page, with Amazon Cognito.
 *
 * Cognito is a user directory: it keeps the users and their passwords, shows the sign-in page,
 * and hands out signed tokens ("this is user X") that the agent's Runtime can check.
 * agentcore.json can't create one, so it lives here. Choices, most secure first:
 *
 * - Nobody can sign up. Only an admin (you) creates users, so strangers can't make accounts
 *   and run up the bill.
 * - Cognito's own sign-in page ("managed login"). The chat page never sees a password: it sends
 *   the browser to Cognito and gets back a one-time code, which it swaps for tokens (the OAuth
 *   "authorization code" flow, with PKCE and a client secret kept on your laptop).
 * - A second factor is required for everyone: a 6-digit code from an authenticator app (TOTP).
 *   No SMS: it costs money and can be stolen by SIM swapping.
 * - Long passwords (14+ characters, all four kinds of character).
 * - Threat protection (Cognito "Plus" plan, about $0.02 per active user per month): blocks
 *   passwords known from data breaches and sign-ins that look like account takeovers.
 * - No email or phone number is stored, so there's no self-service "forgot password":
 *   an admin resets it. Less personal data, and no recovery channel to attack.
 * - Short-lived tokens (1 hour), which can be revoked.
 */
export class ChatSignIn extends Construct {
  public readonly userPool: cognito.UserPool;
  public readonly client: cognito.UserPoolClient;
  /** The address where the Runtime finds Cognito's public keys to check token signatures. */
  public readonly discoveryUrl: string;

  constructor(scope: Construct, id: string, props: ChatSignInProps) {
    super(scope, id);
    const stack = Stack.of(this);

    this.userPool = new cognito.UserPool(this, 'Users', {
      selfSignUpEnabled: false,
      signInAliases: { username: true },
      signInCaseSensitive: false,
      mfa: cognito.Mfa.REQUIRED,
      mfaSecondFactor: { sms: false, otp: true },
      passwordPolicy: {
        minLength: 14,
        requireLowercase: true,
        requireUppercase: true,
        requireDigits: true,
        requireSymbols: true,
        tempPasswordValidity: Duration.days(1),
      },
      accountRecovery: cognito.AccountRecovery.NONE,
      featurePlan: cognito.FeaturePlan.PLUS,
      standardThreatProtectionMode: cognito.StandardThreatProtectionMode.FULL_FUNCTION,
      // A lab: the users go when the stack is torn down. In production you'd RETAIN them.
      deletionProtection: false,
      removalPolicy: RemovalPolicy.DESTROY,
    });

    // The sign-in page's web address. It must be unique across all of AWS, so add a short hash
    // of the account, region and stack (not the account number itself).
    const suffix = createHash('sha256')
      .update(`${stack.account}/${stack.region}/${stack.stackName}`)
      .digest('hex')
      .slice(0, 10);
    const domain = this.userPool.addDomain('Login', {
      cognitoDomain: { domainPrefix: `travel-helper-${suffix}` },
      managedLoginVersion: cognito.ManagedLoginVersion.NEWER_MANAGED_LOGIN,
    });

    // The "app client": the chat page's identity towards Cognito. Only the browser sign-in flow
    // is allowed; passwords can't be sent to Cognito's API directly.
    this.client = this.userPool.addClient('ChatPage', {
      generateSecret: true,
      authFlows: { user: false, userSrp: false, userPassword: false, adminUserPassword: false, custom: false },
      oAuth: {
        flows: { authorizationCodeGrant: true },
        scopes: [cognito.OAuthScope.OPENID, cognito.OAuthScope.PROFILE],
        callbackUrls: [props.callbackUrl],
        logoutUrls: [props.logoutUrl],
      },
      supportedIdentityProviders: [cognito.UserPoolClientIdentityProvider.COGNITO],
      preventUserExistenceErrors: true, // "wrong username or password", never "no such user"
      enableTokenRevocation: true,
      accessTokenValidity: Duration.hours(1),
      idTokenValidity: Duration.hours(1),
      refreshTokenValidity: Duration.hours(1),
      authSessionValidity: Duration.minutes(3),
    });

    // The look of the sign-in page: Cognito's default style (required by the newer managed login).
    new cognito.CfnManagedLoginBranding(this, 'LoginStyle', {
      userPoolId: this.userPool.userPoolId,
      clientId: this.client.userPoolClientId,
      useCognitoProvidedValues: true,
    });

    // What threat protection does when it spots trouble. Notifications are off: users have no email.
    new cognito.CfnUserPoolRiskConfigurationAttachment(this, 'ThreatProtection', {
      userPoolId: this.userPool.userPoolId,
      clientId: 'ALL',
      compromisedCredentialsRiskConfiguration: { actions: { eventAction: 'BLOCK' } },
      accountTakeoverRiskConfiguration: {
        actions: {
          highAction: { eventAction: 'BLOCK', notify: false },
          mediumAction: { eventAction: 'MFA_REQUIRED', notify: false },
          lowAction: { eventAction: 'NO_ACTION', notify: false },
        },
      },
    });

    this.discoveryUrl =
      `https://cognito-idp.${stack.region}.amazonaws.com/${this.userPool.userPoolId}` +
      '/.well-known/openid-configuration';

    // Printed after `agentcore deploy` and visible in the CloudFormation console. None of these
    // are secrets; the client secret stays in Cognito and is fetched by ui/setup_sign_in.py.
    new CfnOutput(stack, 'SignInUserPoolId', { value: this.userPool.userPoolId });
    new CfnOutput(stack, 'SignInClientId', { value: this.client.userPoolClientId });
    new CfnOutput(stack, 'SignInDiscoveryUrl', { value: this.discoveryUrl });
    new CfnOutput(stack, 'SignInPage', { value: domain.baseUrl() });
  }
}

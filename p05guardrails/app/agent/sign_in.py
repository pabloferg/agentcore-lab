"""NEW in P3: who is asking? The user ID comes from a signed Cognito token, never from the message.

The chat page signs the user in with Cognito and sends the resulting "access token" in the
Authorization header: `Authorization: Bearer <token>`. A token is a short text with three parts:
who the user is ("claims", such as `sub`, the user's permanent ID), and a signature that only
Cognito can make.

The Runtime already rejects requests without a valid token (its CUSTOM_JWT authorizer, set up in
agentcore/cdk/lib/cdk-stack.ts), so a bad token never reaches this code. We still check it here
too ("defence in depth"): if the Runtime were ever misconfigured, this check fails closed rather
than letting anyone pick their own user ID.

SIGN_IN_ISSUER and SIGN_IN_CLIENT_ID are set on the Runtime by the deploy. If either is missing,
every request is refused.
"""
import os
from functools import lru_cache

import jwt

ISSUER = os.environ.get("SIGN_IN_ISSUER")  # https://cognito-idp.<region>.amazonaws.com/<user pool id>
CLIENT_ID = os.environ.get("SIGN_IN_CLIENT_ID")  # the chat page's app client


class NotSignedIn(Exception):
    """The request has no valid sign-in token. The message is safe to log: it never holds the token."""


@lru_cache(maxsize=1)
def _public_keys() -> jwt.PyJWKClient:
    # Cognito's public keys, used to check signatures. Fetched once, then cached.
    return jwt.PyJWKClient(f"{ISSUER}/.well-known/jwks.json", cache_keys=True)


def user_id(headers: dict | None) -> str:
    """The signed-in user's permanent Cognito ID (`sub`), or NotSignedIn."""
    if not ISSUER or not CLIENT_ID:
        raise NotSignedIn("sign-in is not configured on this agent")
    auth = next((value for name, value in (headers or {}).items() if name.lower() == "authorization"), "")
    scheme, _, token = auth.partition(" ")
    if scheme.lower() != "bearer" or not token:
        raise NotSignedIn("no sign-in token")
    try:
        key = _public_keys().get_signing_key_from_jwt(token)
        claims = jwt.decode(
            token,
            key.key,
            algorithms=["RS256"],  # Cognito's algorithm; never accept "none" or another one
            issuer=ISSUER,  # made by our user pool, not another one
            options={"require": ["exp", "iat", "sub", "token_use", "client_id"]},  # exp: not expired
        )
    except jwt.PyJWTError as error:
        raise NotSignedIn(f"invalid sign-in token ({type(error).__name__})") from None
    # An access token (not an ID token), issued to our chat page (not another app of the pool)
    if claims["token_use"] != "access" or claims["client_id"] != CLIENT_ID:
        raise NotSignedIn("token is not an access token for this app")
    return claims["sub"]

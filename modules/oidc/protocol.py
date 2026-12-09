"""! @file
@brief OIDC / OAuth2 pieces with no Flask in them: PKCE, the authorization URL,
the ID token's claims and their checks, claim lookups.

The ID token's signature is not verified: the token comes straight from the
token endpoint over TLS in the authorization code flow, where OpenID Connect
Core 1.0 section 3.1.3.7 (6) lets the TLS server check stand in for it. The
claims that matter (iss, aud, azp, exp, nonce) are still checked here.
"""
import base64
import hashlib
import json
import secrets
import time
from urllib.parse import urlencode

## @brief Seconds of clock difference allowed between this server and the provider.
SKEW = 120


def b64url(raw):
    """! @brief base64url without padding."""
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def new_pkce():
    """! @brief A PKCE pair (RFC 7636, S256): (verifier, challenge)."""
    verifier = b64url(secrets.token_bytes(48))
    challenge = b64url(hashlib.sha256(verifier.encode("ascii")).digest())
    return verifier, challenge


def authorize_url(endpoint, *, client_id, redirect_uri, scopes, state, nonce, challenge):
    """! @brief The provider URL the browser is sent to."""
    q = {"response_type": "code", "client_id": client_id, "redirect_uri": redirect_uri,
         "scope": scopes, "state": state,
         "code_challenge": challenge, "code_challenge_method": "S256"}
    if "openid" in scopes.split():
        q["nonce"] = nonce
    return endpoint + ("&" if "?" in endpoint else "?") + urlencode(q)


def jwt_claims(token):
    """! @brief The payload of a JWT (signature not checked, see the file comment).
    @throws ValueError for something that is not a JWT with a JSON object payload.
    """
    parts = str(token or "").split(".")
    if len(parts) != 3:
        raise ValueError("the id_token is not a JWT")
    pad = "=" * (-len(parts[1]) % 4)
    try:
        claims = json.loads(base64.urlsafe_b64decode(parts[1] + pad))
    except Exception:
        raise ValueError("the id_token payload is not JSON")
    if not isinstance(claims, dict):
        raise ValueError("the id_token payload is not an object")
    return claims


def check_id_token(claims, *, issuer, client_id, nonce, now=None):
    """! @brief The ID token checks of OIDC Core 3.1.3.7 that apply without the
    signature: issuer, audience, authorized party, expiry, nonce.
    @param issuer  the expected iss; "" skips the check (no discovery document).
    @throws ValueError naming the first failed check.
    """
    now = time.time() if now is None else now
    if issuer and claims.get("iss") != issuer:
        raise ValueError(f"id_token issuer {claims.get('iss')!r} is not {issuer!r}")
    aud = claims.get("aud")
    auds = aud if isinstance(aud, list) else [aud]
    if client_id not in auds:
        raise ValueError("id_token audience is not this client")
    if len(auds) > 1 and claims.get("azp") != client_id:
        raise ValueError("id_token authorized party is not this client")
    try:
        exp = float(claims.get("exp"))
    except (TypeError, ValueError):
        raise ValueError("id_token has no expiry")
    if exp + SKEW < now:
        raise ValueError("id_token expired")
    if claims.get("nonce") != nonce:
        raise ValueError("id_token nonce does not match this sign-in")


def claim(claims, path):
    """! @brief A claim by name, or a dotted path into nested objects
    ("realm_access.roles" for Keycloak); None when missing."""
    cur = claims
    for part in str(path or "").split("."):
        if not part or not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def as_list(value):
    """! @brief A claim as a list of non-empty strings: a list, or a string split on
    commas / whitespace (some providers send groups as "a b" or "a,b")."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)):
        return [str(v).strip() for v in value if str(v).strip()]
    return [p for p in str(value).replace(",", " ").split() if p]
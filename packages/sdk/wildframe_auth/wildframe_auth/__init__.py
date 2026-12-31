"""Public entry point of the shared auth package.

Every service imports token checks (``verify_token_with_jwks``), the error types and
the logout list helpers from here, not from the inner modules. Keep ``__all__`` in step
with the imports below.
"""

from wildframe_auth.revocation import (
    RevocationStoreError,
    revoke_entry,
    revoke_token,
    session_entry,
    token_entry,
)
from wildframe_auth.verifier import (
    ExpiredSignatureError,
    InvalidJWKSError,
    JWKSUnavailableError,
    JWTError,
    RevocationUnavailableError,
    TokenRevokedError,
    UnknownKidError,
    ensure_not_revoked,
    get_jwk_for_kid,
    verify_token,
    verify_token_with_jwks,
)

__all__ = [
    "ExpiredSignatureError",
    "InvalidJWKSError",
    "JWKSUnavailableError",
    "JWTError",
    "RevocationStoreError",
    "RevocationUnavailableError",
    "TokenRevokedError",
    "UnknownKidError",
    "ensure_not_revoked",
    "revoke_token",
    "revoke_entry",
    "session_entry",
    "token_entry",
    "get_jwk_for_kid",
    "verify_token",
    "verify_token_with_jwks",
]

"""Per-job capability issuance and constant-time verification.

A capability is a 256-bit random value shown once to the creator. Only its
SHA-256 digest is retained with the in-memory job record. The digest is not a
password hash because the token already has full 256-bit entropy and is never
chosen by a user; a fast digest keeps verification cheap while the job lives
only in memory.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets

CAPABILITY_BYTES = 32
JOB_COOKIE_NAME = "tubemax_job_capability"
_MAX_CAPABILITY_LENGTH = 256
_DUMMY_DIGEST = hashlib.sha256(b"tubemax-capability-placeholder").digest()


def issue_capability() -> tuple[str, bytes]:
    """Return ``(token, digest)`` using a secure 256-bit random token."""
    token = secrets.token_urlsafe(CAPABILITY_BYTES)
    return token, capability_digest(token)


def capability_digest(token: str) -> bytes:
    """Hash a capability for storage or comparison."""
    return hashlib.sha256(token.encode("utf-8", "surrogatepass")).digest()


def verify_capability(token: str | None, expected_digest: bytes | None) -> bool:
    """Compare a presented capability in constant time.

    Missing and malformed values still perform a comparison so callers do not
    create an obvious timing distinction between absent and wrong tokens.
    """
    candidate = token if isinstance(token, str) else ""
    if len(candidate) > _MAX_CAPABILITY_LENGTH:
        candidate = ""
    supplied = capability_digest(candidate) if candidate else _DUMMY_DIGEST
    expected = expected_digest if expected_digest else _DUMMY_DIGEST
    matches = hmac.compare_digest(supplied, expected)
    return bool(candidate) and bool(expected_digest) and matches

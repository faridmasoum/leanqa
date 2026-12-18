"""Time-based one-time codes (RFC 6238), for apps that ask for an authenticator code at every sign-in.

The secret is the one the app shows when two-step verification is set up (the base32 text under its QR code, or
the ``secret=`` of an ``otpauth://`` link). LeanQA reads it from a secret (``LEANQA_SIGNIN_TOTP_SECRET``, a role's
``totp_env``, or ``${totp:NAME}`` in a scenario), makes a fresh code each time one is needed, and never stores it.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import hmac
import struct
import time
from urllib.parse import parse_qs, urlsplit

ALGORITHMS = {"SHA1": hashlib.sha1, "SHA256": hashlib.sha256, "SHA512": hashlib.sha512}


class BadSecret(ValueError):
    pass


def parse(secret: str) -> tuple[bytes, int, int, str]:
    """The key, digits, period and algorithm of a base32 secret or an ``otpauth://totp/...`` link."""
    text = str(secret or "").strip()
    digits, period, algorithm = 6, 30, "SHA1"
    if text.lower().startswith("otpauth://"):
        query = {k: v[0] for k, v in parse_qs(urlsplit(text).query).items()}
        text = query.get("secret", "")
        digits = int(query.get("digits") or 6)
        period = int(query.get("period") or 30)
        algorithm = str(query.get("algorithm") or "SHA1").upper()
    cleaned = text.replace(" ", "").replace("-", "").upper()
    if not cleaned or algorithm not in ALGORITHMS:
        raise BadSecret("the TOTP secret is empty or uses an unknown algorithm")
    try:
        key = base64.b32decode(cleaned + "=" * (-len(cleaned) % 8))
    except (binascii.Error, ValueError) as exc:
        raise BadSecret("the TOTP secret is not base32 text (A-Z, 2-7), as an authenticator app takes it") from exc
    return key, digits, period, algorithm


def code(secret: str, at: float | None = None) -> str:
    """The code an authenticator app shows for ``secret`` at time ``at`` (now by default)."""
    key, digits, period, algorithm = parse(secret)
    counter = int((time.time() if at is None else at) // period)
    digest = hmac.new(key, struct.pack(">Q", counter), ALGORITHMS[algorithm]).digest()
    offset = digest[-1] & 0x0F
    value = struct.unpack(">I", digest[offset:offset + 4])[0] & 0x7FFFFFFF
    return str(value % 10 ** digits).zfill(digits)


def seconds_left(secret: str) -> float:
    """How long the current code stays valid. Near the end of its period, wait for the next code: a code sent just
    before it changes may arrive too late."""
    _key, _digits, period, _algorithm = parse(secret)
    return period - (time.time() % period)

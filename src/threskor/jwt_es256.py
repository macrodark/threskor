"""Creates the short lived token for the App Store Connect API, using only local tools.

The token is signed with ES256. Signing uses the openssl program that ships with macOS, so no
third party Python package is needed. The private key is read by openssl straight from the file
the user names. Its contents are never printed, logged or copied.
"""

import base64
import json
import os
import shutil
import subprocess
import time

from .errors import ConfigError

AUDIENCE = "appstoreconnect-v1"
TOKEN_LIFETIME_SECONDS = 19 * 60


def b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def der_to_raw(der: bytes) -> bytes:
    """Convert an ECDSA signature in DER form to the raw 64 byte form that JWT ES256 uses."""
    if len(der) < 8 or der[0] != 0x30:
        raise ConfigError("The signature returned by openssl has an unexpected format.")
    idx = 2
    if der[1] & 0x80:
        idx = 2 + (der[1] & 0x7F)
    parts = []
    for _ in range(2):
        if idx >= len(der) or der[idx] != 0x02:
            raise ConfigError("The signature returned by openssl has an unexpected format.")
        length = der[idx + 1]
        value = der[idx + 2 : idx + 2 + length]
        idx = idx + 2 + length
        value = value.lstrip(b"\x00")
        if len(value) > 32:
            raise ConfigError("The signature returned by openssl has an unexpected length.")
        parts.append(value.rjust(32, b"\x00"))
    return parts[0] + parts[1]


def find_openssl() -> str:
    for candidate in ("/usr/bin/openssl", shutil.which("openssl")):
        if candidate and os.path.exists(candidate):
            return candidate
    raise ConfigError("openssl was not found. On macOS it is included with the system.")


def check_key_file(key_path: str) -> None:
    if not key_path:
        raise ConfigError("No API key file is configured. Run: threskor configure")
    if not os.path.isfile(key_path):
        raise ConfigError("The API key file was not found at the configured location.")
    if not os.access(key_path, os.R_OK):
        raise ConfigError("The API key file cannot be read by this user.")
    try:
        mode = os.stat(key_path).st_mode
    except OSError:
        raise ConfigError("The API key file permissions could not be inspected.")
    if mode & 0o077:
        raise ConfigError(
            "The API key file permissions are too open for a private key. "
            "Restrict it to owner only with: chmod 600 <key_file>"
        )
    openssl = find_openssl()
    result = subprocess.run(
        [openssl, "pkey", "-in", key_path, "-noout"],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        check=False,
    )
    if result.returncode != 0:
        raise ConfigError("The API key file is not a valid private key in .p8 format.")


def make_token(key_path: str, key_id: str, issuer_id: str, now: int | None = None) -> str:
    if not key_id or not issuer_id:
        raise ConfigError("The key id or the issuer id is missing. Run: threskor configure")
    issued = int(time.time() if now is None else now)
    header = {"alg": "ES256", "kid": key_id, "typ": "JWT"}
    payload = {
        "iss": issuer_id,
        "iat": issued,
        "exp": issued + TOKEN_LIFETIME_SECONDS,
        "aud": AUDIENCE,
    }
    signing_input = (
        b64url(json.dumps(header, separators=(",", ":")).encode())
        + "."
        + b64url(json.dumps(payload, separators=(",", ":")).encode())
    )
    openssl = find_openssl()
    result = subprocess.run(
        [openssl, "dgst", "-sha256", "-sign", key_path],
        input=signing_input.encode("ascii"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if result.returncode != 0:
        raise ConfigError("Signing the API token failed. Check that the key file is a valid .p8 key.")
    signature = der_to_raw(result.stdout)
    return signing_input + "." + b64url(signature)

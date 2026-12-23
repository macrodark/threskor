"""Cryptographic signing and XML helpers for customer storage providers.

Uses only the Python standard library (hmac, hashlib, base64, datetime, email.utils,
xml.etree.ElementTree). For Google Cloud Storage service account RS256 OAuth2 tokens, uses the
system /usr/bin/openssl binary, the same declared dependency Threskor uses for ES256.
"""

import base64
import datetime
import email.utils
import hashlib
import hmac
import json
import os
import stat
import subprocess
import tempfile
import time
import urllib.parse
import xml.etree.ElementTree as ET

from .errors import StorageError

OPENSSL = "/usr/bin/openssl"


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _quote(text: str, safe: str = "/") -> str:
    return urllib.parse.quote(text, safe=safe)


def s3_sign_headers(
    method: str,
    url: str,
    access_key_id: str,
    secret_access_key: str,
    region: str,
    payload: bytes = b"",
    extra_headers: dict | None = None,
    session_token: str = "",
    now: datetime.datetime | None = None,
) -> dict:
    """Produce AWS Signature Version 4 headers for S3 and S3 compatible providers."""
    parts = urllib.parse.urlparse(url)
    host = parts.netloc
    dt = now or datetime.datetime.now(datetime.timezone.utc)
    amz_date = dt.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = dt.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(payload or b"").hexdigest()

    canonical_uri = _quote(urllib.parse.unquote(parts.path or "/"), safe="/-_.~")
    if not canonical_uri.startswith("/"):
        canonical_uri = "/" + canonical_uri
    q_pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    q_pairs.sort(key=lambda kv: (kv[0], kv[1]))
    canonical_query = "&".join(
        "%s=%s" % (_quote(k, safe="-_.~"), _quote(v, safe="-_.~")) for k, v in q_pairs
    )

    headers = {
        "host": host,
        "x-amz-content-sha256": payload_hash,
        "x-amz-date": amz_date,
    }
    if session_token:
        headers["x-amz-security-token"] = session_token
    for k, v in (extra_headers or {}).items():
        headers[k.lower().strip()] = str(v).strip()

    sorted_keys = sorted(headers.keys())
    canonical_headers = "".join("%s:%s\n" % (k, headers[k]) for k in sorted_keys)
    signed_headers = ";".join(sorted_keys)
    canonical_request = "\n".join([
        method.upper(),
        canonical_uri,
        canonical_query,
        canonical_headers,
        signed_headers,
        payload_hash,
    ])

    scope = "%s/%s/s3/aws4_request" % (date_stamp, region)
    string_to_sign = "\n".join([
        "AWS4-HMAC-SHA256",
        amz_date,
        scope,
        hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
    ])

    k_date = _hmac_sha256(("AWS4" + secret_access_key).encode("utf-8"), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, "s3")
    k_signing = _hmac_sha256(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    out = {
        "x-amz-date": amz_date,
        "x-amz-content-sha256": payload_hash,
        "Authorization": "AWS4-HMAC-SHA256 Credential=%s/%s, SignedHeaders=%s, Signature=%s"
        % (access_key_id, scope, signed_headers, signature),
    }
    if session_token:
        out["x-amz-security-token"] = session_token
    for k, v in (extra_headers or {}).items():
        if k.lower().strip() != "host":
            out[k] = str(v).strip()
    return out


def azure_sign_headers(
    method: str,
    url: str,
    account_name: str,
    account_key: str,
    payload: bytes = b"",
    extra_headers: dict | None = None,
    now_ts: float | None = None,
) -> dict:
    """Produce Azure Blob Storage SharedKey HMAC SHA256 headers."""
    try:
        key_bytes = base64.b64decode(account_key)
    except Exception:
        raise StorageError("The Azure storage account key is not valid base64.")
    parts = urllib.parse.urlparse(url)
    x_ms_date = email.utils.formatdate(now_ts if now_ts is not None else time.time(), usegmt=True)
    x_ms_version = "2023-11-03"
    content_length = str(len(payload)) if payload else ""
    content_type = ""

    hdrs = {
        "x-ms-date": x_ms_date,
        "x-ms-version": x_ms_version,
    }
    for k, v in (extra_headers or {}).items():
        lk = k.lower().strip()
        if lk == "content-type":
            content_type = str(v).strip()
        else:
            hdrs[lk] = str(v).strip()

    ms_keys = sorted(k for k in hdrs if k.startswith("x-ms-"))
    canonical_headers = "\n".join("%s:%s" % (k, hdrs[k]) for k in ms_keys)

    q_pairs = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    q_map: dict = {}
    for k, v in q_pairs:
        q_map.setdefault(k.lower(), []).append(v)
    canonical_resource = "/%s%s" % (account_name, parts.path or "/")
    for k in sorted(q_map.keys()):
        canonical_resource += "\n%s:%s" % (k, ",".join(sorted(q_map[k])))

    string_to_sign = "\n".join([
        method.upper(),
        "",  # Content-Encoding
        "",  # Content-Language
        content_length,
        "",  # Content-MD5
        content_type,
        "",  # Date
        "",  # If-Modified-Since
        "",  # If-Match
        "",  # If-None-Match
        "",  # If-Unmodified-Since
        "",  # Range
        canonical_headers,
        canonical_resource,
    ])
    sig = base64.b64encode(
        hmac.new(key_bytes, string_to_sign.encode("utf-8"), hashlib.sha256).digest()
    ).decode("ascii")

    out = dict(hdrs)
    if content_type:
        out["Content-Type"] = content_type
    out["Authorization"] = "SharedKey %s:%s" % (account_name, sig)
    return out


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def load_gcs_service_account(path: str) -> dict:
    expanded = os.path.abspath(os.path.expanduser(path or ""))
    if not expanded or not os.path.isfile(expanded):
        raise StorageError("The Google Cloud service account JSON file was not found.")
    if os.path.islink(expanded):
        raise StorageError("The Google Cloud service account file must not be a symbolic link.")
    mode = os.stat(expanded).st_mode
    if mode & (stat.S_IRWXG | stat.S_IRWXO):
        raise StorageError(
            "The Google Cloud service account file is readable by others. Run: chmod 600 %s" % expanded
        )
    try:
        with open(expanded, "r", encoding="utf-8") as fh:
            data = json.load(fh)
    except (OSError, ValueError):
        raise StorageError("The Google Cloud service account JSON file could not be read.")
    if not isinstance(data, dict) or not data.get("client_email") or not data.get("private_key"):
        raise StorageError("The Google Cloud service account JSON file is missing client_email or private_key.")
    return data


def gcs_sign_jwt(sa: dict, scope: str = "https://www.googleapis.com/auth/devstorage.read_write", token_uri: str = "") -> str:
    """Create an RS256 signed OAuth2 JWT assertion using /usr/bin/openssl."""
    if not os.path.isfile(OPENSSL):
        raise StorageError("The system OpenSSL binary was not found at %s." % OPENSSL)
    aud = token_uri or sa.get("token_uri") or "https://oauth2.googleapis.com/token"
    now = int(time.time())
    header = _b64url(json.dumps({"alg": "RS256", "typ": "JWT"}, separators=(",", ":")).encode("utf-8"))
    claims = _b64url(json.dumps({
        "iss": sa["client_email"],
        "scope": scope,
        "aud": aud,
        "iat": now,
        "exp": now + 3600,
    }, separators=(",", ":")).encode("utf-8"))
    signing_input = (header + "." + claims).encode("ascii")

    fd, key_tmp = tempfile.mkstemp(prefix="threskor-gcs-", suffix=".pem")
    try:
        os.chmod(key_tmp, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(sa["private_key"])
        proc = subprocess.run(
            [OPENSSL, "dgst", "-sha256", "-sign", key_tmp],
            input=signing_input,
            capture_output=True,
            timeout=30,
        )
        if proc.returncode != 0 or not proc.stdout:
            raise StorageError("OpenSSL could not sign the Google Cloud authentication token.")
        sig = _b64url(proc.stdout)
        return "%s.%s.%s" % (header, claims, sig)
    finally:
        try:
            os.unlink(key_tmp)
        except OSError:
            pass


def parse_xml_tags(xml_bytes: bytes, tag_name: str) -> list:
    """Extract text values of all XML elements matching tag_name, ignoring namespaces."""
    if not xml_bytes:
        return []
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return []
    out = []
    for elem in root.iter():
        local = elem.tag.rsplit("}", 1)[-1]
        if local == tag_name and elem.text:
            out.append(elem.text.strip())
    return out

"""Adapters for the eight supported customer storage providers.

All HTTP calls go through transport.provider_request so only the configured provider host is
ever contacted. Only the Python standard library is used (plus /usr/bin/openssl for Google
Cloud Storage RS256 service account tokens, declared in the documentation).
"""

import io
import json
import os
import re
import tarfile
import urllib.parse

from . import storage_catalog, storage_secrets, storage_signing, transport
from .errors import StorageError

ARCHIVE_SUFFIX = ".threskor.tgz"


def pack_package(folder: str) -> bytes:
    """Archive a local delivery package folder into an in memory gzip tar stream."""
    if not os.path.isdir(folder):
        raise StorageError("Delivery package folder does not exist: %s" % folder)
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for root, dirs, files in os.walk(folder):
            dirs.sort()
            files.sort()
            for name in files:
                full = os.path.join(root, name)
                if os.path.islink(full):
                    continue
                rel = os.path.relpath(full, folder)
                tf.add(full, arcname=rel)
    return buf.getvalue()


def unpack_package(raw: bytes, dest_folder: str) -> str:
    """Safely extract a package archive into dest_folder without path traversal."""
    os.makedirs(dest_folder, mode=0o700, exist_ok=True)
    base = os.path.abspath(dest_folder)
    try:
        with tarfile.open(fileobj=io.BytesIO(raw), mode="r:gz") as tf:
            for member in tf.getmembers():
                if not member.isfile() and not member.isdir():
                    continue
                target = os.path.abspath(os.path.join(base, member.name))
                if not (target == base or target.startswith(base + os.sep)):
                    raise StorageError("Unsafe archive path rejected: %s" % member.name)
            tf.extractall(base, filter="data")
    except (tarfile.TarError, OSError) as exc:
        raise StorageError("Could not extract package archive: %s" % exc)
    return base


def _clean_prefix(prefix: str) -> str:
    p = (prefix or "").strip().strip("/")
    return (p + "/") if p else ""


def _safe_name(name: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", (name or "").strip())
    return cleaned.strip("._") or "package"


def _package_key(prefix: str, bundle_id: str, package_name: str, folder: str = "packages") -> str:
    return "%s%s/%s/%s%s" % (
        _clean_prefix(prefix),
        _safe_name(bundle_id),
        folder,
        _safe_name(package_name),
        ARCHIVE_SUFFIX,
    )


def _extract_package_name(key: str) -> str:
    base = key.rsplit("/", 1)[-1]
    if base.endswith(ARCHIVE_SUFFIX):
        return base[: -len(ARCHIVE_SUFFIX)]
    return base


class BaseProviderAdapter:
    def __init__(self, provider: str, fields: dict, secrets: dict, allow_loopback: bool = False):
        self.provider = provider
        self.fields = dict(fields or {})
        self.secrets = dict(secrets or {})
        self.allow_loopback = allow_loopback

    def _req(self, method: str, url: str, headers: dict | None = None, body: bytes | None = None):
        try:
            return transport.provider_request(
                self.provider,
                method,
                url,
                headers=headers,
                body=body,
                allow_loopback=self.allow_loopback,
            )
        except StorageError as exc:
            raise StorageError(storage_secrets.redact(str(exc), self.secrets))

    def autofill(self) -> dict:
        raise NotImplementedError

    def upload_bytes(self, key: str, data: bytes) -> str:
        raise NotImplementedError

    def download_bytes(self, key: str) -> bytes:
        raise NotImplementedError

    def list_keys(self, prefix: str) -> list:
        raise NotImplementedError

    def delete_key(self, key: str) -> None:
        raise NotImplementedError


class S3CompatibleAdapter(BaseProviderAdapter):
    """Covers Cloudflare R2, Amazon S3, Backblaze B2, DigitalOcean Spaces and Wasabi."""

    def _region(self) -> str:
        spec = storage_catalog.get_spec(self.provider) or {}
        region = (self.fields.get("region") or "").strip()
        if region:
            return region
        if self.provider == "backblaze_b2":
            ep = (self.fields.get("endpoint") or "").strip()
            m = re.search(r"s3\.([a-z0-9-]+)\.backblazeb2\.com", ep.lower())
            if m:
                return m.group(1)
        return spec.get("default_region") or "us-east-1"

    def _endpoint(self) -> str:
        override = (self.fields.get("endpoint") or "").strip().rstrip("/")
        if override:
            if not override.startswith(("http://", "https://")):
                override = "https://" + override
            return override
        if self.provider == "cloudflare":
            acct = (self.fields.get("account_id") or "").strip()
            if not acct:
                raise StorageError("Cloudflare R2 requires account_id.")
            return "https://%s.r2.cloudflarestorage.com" % acct
        region = self._region()
        if self.provider == "amazon_s3":
            return "https://s3.%s.amazonaws.com" % region
        if self.provider == "digitalocean_spaces":
            return "https://%s.digitaloceanspaces.com" % region
        if self.provider == "wasabi":
            if region == "us-east-1":
                return "https://s3.wasabisys.com"
            return "https://s3.%s.wasabisys.com" % region
        if self.provider == "backblaze_b2":
            raise StorageError("Backblaze B2 requires the S3 endpoint URL.")
        raise StorageError("No endpoint configured for %s." % self.provider)

    def _creds(self) -> tuple:
        ak = (self.secrets.get("access_key_id") or "").strip()
        sk = (self.secrets.get("secret_access_key") or "").strip()
        st = (self.secrets.get("session_token") or "").strip()
        if not ak or not sk:
            raise StorageError("Missing access_key_id or secret_access_key for %s." % self.provider)
        return ak, sk, st

    def _bucket(self) -> str:
        b = (self.fields.get("bucket") or "").strip()
        if not b:
            raise StorageError("Bucket name is required for %s." % self.provider)
        return b

    def _signed_req(self, method: str, url: str, body: bytes = b"", extra: dict | None = None):
        ak, sk, st = self._creds()
        hdrs = storage_signing.s3_sign_headers(
            method, url, ak, sk, self._region(), payload=body, extra_headers=extra, session_token=st
        )
        return self._req(method, url, headers=hdrs, body=body if body else None)

    def autofill(self) -> dict:
        endpoint = self._endpoint()
        _, _, raw = self._signed_req("GET", endpoint + "/")
        buckets = storage_signing.parse_xml_tags(raw, "Name")
        discovered = {}
        if buckets and not (self.fields.get("bucket") or "").strip():
            discovered["bucket"] = buckets[0]
        if self.provider == "backblaze_b2" and not (self.fields.get("region") or "").strip():
            discovered["region"] = self._region()
        if self.provider == "amazon_s3" and not (self.fields.get("region") or "").strip():
            discovered["region"] = self._region()
        return {"discovered": discovered, "buckets": buckets}

    def upload_bytes(self, key: str, data: bytes) -> str:
        url = "%s/%s/%s" % (self._endpoint(), urllib.parse.quote(self._bucket(), safe=""), urllib.parse.quote(key, safe="/"))
        self._signed_req("PUT", url, body=data, extra={"Content-Type": "application/gzip"})
        return key

    def download_bytes(self, key: str) -> bytes:
        url = "%s/%s/%s" % (self._endpoint(), urllib.parse.quote(self._bucket(), safe=""), urllib.parse.quote(key, safe="/"))
        _, _, raw = self._signed_req("GET", url)
        return raw

    def list_keys(self, prefix: str) -> list:
        qs = urllib.parse.urlencode({"list-type": "2", "prefix": prefix})
        url = "%s/%s?%s" % (self._endpoint(), urllib.parse.quote(self._bucket(), safe=""), qs)
        _, _, raw = self._signed_req("GET", url)
        return storage_signing.parse_xml_tags(raw, "Key")

    def delete_key(self, key: str) -> None:
        url = "%s/%s/%s" % (self._endpoint(), urllib.parse.quote(self._bucket(), safe=""), urllib.parse.quote(key, safe="/"))
        self._signed_req("DELETE", url)


class VercelBlobAdapter(BaseProviderAdapter):
    """Vercel Blob HTTP API using BLOB_READ_WRITE_TOKEN."""

    def _endpoint(self) -> str:
        override = (self.fields.get("endpoint") or "").strip().rstrip("/")
        return override or "https://blob.vercel-storage.com"

    def _token(self) -> str:
        tok = (self.secrets.get("blob_read_write_token") or "").strip()
        if not tok:
            raise StorageError("Missing BLOB_READ_WRITE_TOKEN for Vercel Blob.")
        return tok

    def _auth(self, extra: dict | None = None) -> dict:
        h = {"Authorization": "Bearer " + self._token()}
        if extra:
            h.update(extra)
        return h

    def _store_id_from_token(self) -> str:
        m = re.match(r"^vercel_blob_rw_([A-Za-z0-9]+)_", self._token())
        return ("store_" + m.group(1)) if m else ""

    def autofill(self) -> dict:
        url = self._endpoint() + "/?limit=1"
        _, hdrs, raw = self._req("GET", url, headers=self._auth())
        discovered = {}
        store_id = ""
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
            store_id = str(payload.get("storeId") or payload.get("store_id") or "")
        except ValueError:
            payload = {}
        if not store_id:
            store_id = hdrs.get("x-vercel-blob-store-id", "") or self._store_id_from_token()
        if store_id and not (self.fields.get("store_id") or "").strip():
            discovered["store_id"] = store_id
        return {"discovered": discovered, "buckets": [store_id] if store_id else []}

    def upload_bytes(self, key: str, data: bytes) -> str:
        url = "%s/%s" % (self._endpoint(), urllib.parse.quote(key, safe="/"))
        self._req(
            "PUT",
            url,
            headers=self._auth({"x-add-random-suffix": "0", "Content-Type": "application/gzip"}),
            body=data,
        )
        return key

    def download_bytes(self, key: str) -> bytes:
        url = "%s/%s" % (self._endpoint(), urllib.parse.quote(key, safe="/"))
        _, _, raw = self._req("GET", url, headers=self._auth())
        return raw

    def list_keys(self, prefix: str) -> list:
        qs = urllib.parse.urlencode({"prefix": prefix, "limit": "100"})
        url = "%s/?%s" % (self._endpoint(), qs)
        _, _, raw = self._req("GET", url, headers=self._auth())
        try:
            payload = json.loads(raw.decode("utf-8")) if raw else {}
        except ValueError:
            return []
        blobs = payload.get("blobs") if isinstance(payload, dict) else []
        out = []
        for item in blobs or []:
            if isinstance(item, dict) and item.get("pathname"):
                out.append(str(item["pathname"]))
        return out

    def delete_key(self, key: str) -> None:
        url = self._endpoint() + "/delete"
        blob_url = "%s/%s" % (self._endpoint(), urllib.parse.quote(key, safe="/"))
        body = json.dumps({"urls": [blob_url]}).encode("utf-8")
        self._req("POST", url, headers=self._auth({"Content-Type": "application/json"}), body=body)


class GoogleCloudStorageAdapter(BaseProviderAdapter):
    """Google Cloud Storage JSON API using a service account JSON file and RS256 via openssl."""

    def _endpoint(self) -> str:
        override = (self.fields.get("endpoint") or "").strip().rstrip("/")
        return override or "https://storage.googleapis.com"

    def _bucket(self) -> str:
        b = (self.fields.get("bucket") or "").strip()
        if not b:
            raise StorageError("Bucket name is required for Google Cloud Storage.")
        return b

    def _service_account(self) -> dict:
        return storage_signing.load_gcs_service_account(self.fields.get("service_account_path") or "")

    def _access_token(self, sa: dict) -> str:
        token_url = (self.fields.get("token_endpoint") or "").strip() or sa.get("token_uri") or "https://oauth2.googleapis.com/token"
        assertion = storage_signing.gcs_sign_jwt(sa, token_uri=token_url)
        body = urllib.parse.urlencode({
            "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
            "assertion": assertion,
        }).encode("utf-8")
        _, _, raw = self._req(
            "POST",
            token_url,
            headers={"Content-Type": "application/x-www-form-urlencoded"},
            body=body,
        )
        try:
            payload = json.loads(raw.decode("utf-8"))
            tok = str(payload.get("access_token") or "")
        except ValueError:
            tok = ""
        if not tok:
            raise StorageError("Google Cloud token endpoint did not return an access token.")
        return tok

    def autofill(self) -> dict:
        sa = self._service_account()
        project = (self.fields.get("project_id") or "").strip() or str(sa.get("project_id") or "").strip()
        discovered = {}
        if project and not (self.fields.get("project_id") or "").strip():
            discovered["project_id"] = project
        tok = self._access_token(sa)
        buckets = []
        if project:
            qs = urllib.parse.urlencode({"project": project})
            url = "%s/storage/v1/b?%s" % (self._endpoint(), qs)
            _, _, raw = self._req("GET", url, headers={"Authorization": "Bearer " + tok})
            try:
                payload = json.loads(raw.decode("utf-8"))
                buckets = [str(i["name"]) for i in payload.get("items", []) if isinstance(i, dict) and i.get("name")]
            except ValueError:
                buckets = []
        if buckets and not (self.fields.get("bucket") or "").strip():
            discovered["bucket"] = buckets[0]
        return {"discovered": discovered, "buckets": buckets}

    def upload_bytes(self, key: str, data: bytes) -> str:
        sa = self._service_account()
        tok = self._access_token(sa)
        qs = urllib.parse.urlencode({"uploadType": "media", "name": key})
        url = "%s/upload/storage/v1/b/%s/o?%s" % (
            self._endpoint(), urllib.parse.quote(self._bucket(), safe=""), qs
        )
        self._req("POST", url, headers={"Authorization": "Bearer " + tok, "Content-Type": "application/gzip"}, body=data)
        return key

    def download_bytes(self, key: str) -> bytes:
        sa = self._service_account()
        tok = self._access_token(sa)
        url = "%s/storage/v1/b/%s/o/%s?alt=media" % (
            self._endpoint(),
            urllib.parse.quote(self._bucket(), safe=""),
            urllib.parse.quote(key, safe=""),
        )
        _, _, raw = self._req("GET", url, headers={"Authorization": "Bearer " + tok})
        return raw

    def list_keys(self, prefix: str) -> list:
        sa = self._service_account()
        tok = self._access_token(sa)
        qs = urllib.parse.urlencode({"prefix": prefix})
        url = "%s/storage/v1/b/%s/o?%s" % (
            self._endpoint(), urllib.parse.quote(self._bucket(), safe=""), qs
        )
        _, _, raw = self._req("GET", url, headers={"Authorization": "Bearer " + tok})
        try:
            payload = json.loads(raw.decode("utf-8"))
            return [str(i["name"]) for i in payload.get("items", []) if isinstance(i, dict) and i.get("name")]
        except ValueError:
            return []

    def delete_key(self, key: str) -> None:
        sa = self._service_account()
        tok = self._access_token(sa)
        url = "%s/storage/v1/b/%s/o/%s" % (
            self._endpoint(),
            urllib.parse.quote(self._bucket(), safe=""),
            urllib.parse.quote(key, safe=""),
        )
        self._req("DELETE", url, headers={"Authorization": "Bearer " + tok})


class AzureBlobAdapter(BaseProviderAdapter):
    """Azure Blob Storage REST API with SharedKey HMAC SHA256."""

    def _account(self) -> str:
        acct = (self.fields.get("account_name") or "").strip()
        if not acct:
            raise StorageError("Storage account name is required for Azure Blob.")
        return acct

    def _key(self) -> str:
        k = (self.secrets.get("account_key") or "").strip()
        if not k:
            raise StorageError("Storage account key is required for Azure Blob.")
        return k

    def _container(self) -> str:
        c = (self.fields.get("container") or "").strip()
        if not c:
            raise StorageError("Container name is required for Azure Blob.")
        return c

    def _endpoint(self) -> str:
        override = (self.fields.get("endpoint") or "").strip().rstrip("/")
        return override or ("https://%s.blob.core.windows.net" % self._account())

    def _signed_req(self, method: str, url: str, body: bytes = b"", extra: dict | None = None):
        hdrs = storage_signing.azure_sign_headers(
            method, url, self._account(), self._key(), payload=body, extra_headers=extra
        )
        return self._req(method, url, headers=hdrs, body=body if body else None)

    def autofill(self) -> dict:
        url = self._endpoint() + "/?comp=list"
        _, _, raw = self._signed_req("GET", url)
        containers = storage_signing.parse_xml_tags(raw, "Name")
        discovered = {}
        if containers and not (self.fields.get("container") or "").strip():
            discovered["container"] = containers[0]
        return {"discovered": discovered, "buckets": containers}

    def upload_bytes(self, key: str, data: bytes) -> str:
        url = "%s/%s/%s" % (self._endpoint(), urllib.parse.quote(self._container(), safe=""), urllib.parse.quote(key, safe="/"))
        self._signed_req(
            "PUT",
            url,
            body=data,
            extra={"x-ms-blob-type": "BlockBlob", "Content-Type": "application/gzip"},
        )
        return key

    def download_bytes(self, key: str) -> bytes:
        url = "%s/%s/%s" % (self._endpoint(), urllib.parse.quote(self._container(), safe=""), urllib.parse.quote(key, safe="/"))
        _, _, raw = self._signed_req("GET", url)
        return raw

    def list_keys(self, prefix: str) -> list:
        qs = urllib.parse.urlencode({"restype": "container", "comp": "list", "prefix": prefix})
        url = "%s/%s?%s" % (self._endpoint(), urllib.parse.quote(self._container(), safe=""), qs)
        _, _, raw = self._signed_req("GET", url)
        return storage_signing.parse_xml_tags(raw, "Name")

    def delete_key(self, key: str) -> None:
        url = "%s/%s/%s" % (self._endpoint(), urllib.parse.quote(self._container(), safe=""), urllib.parse.quote(key, safe="/"))
        self._signed_req("DELETE", url)


def adapter_for(provider: str, fields: dict, secrets: dict, allow_loopback: bool = False) -> BaseProviderAdapter:
    spec = storage_catalog.get_spec(provider)
    if not spec:
        raise StorageError("Unknown storage provider: %s" % provider)
    kind = spec["kind"]
    if kind == "s3":
        return S3CompatibleAdapter(spec["id"], fields, secrets, allow_loopback=allow_loopback)
    if kind == "vercel_blob":
        return VercelBlobAdapter(spec["id"], fields, secrets, allow_loopback=allow_loopback)
    if kind == "gcs":
        return GoogleCloudStorageAdapter(spec["id"], fields, secrets, allow_loopback=allow_loopback)
    if kind == "azure_blob":
        return AzureBlobAdapter(spec["id"], fields, secrets, allow_loopback=allow_loopback)
    raise StorageError("Unsupported provider kind: %s" % kind)


def upload_package(adapter: BaseProviderAdapter, bundle_id: str, package_dir: str, package_name: str, folder: str = "packages") -> str:
    prefix = adapter.fields.get("prefix", "")
    key = _package_key(prefix, bundle_id, package_name, folder=folder)
    raw = pack_package(package_dir)
    return adapter.upload_bytes(key, raw)


def list_packages(adapter: BaseProviderAdapter, bundle_id: str, folder: str = "packages") -> list:
    prefix = "%s%s/%s/" % (_clean_prefix(adapter.fields.get("prefix", "")), _safe_name(bundle_id), folder)
    keys = adapter.list_keys(prefix)
    out = []
    for k in keys:
        if k.endswith(ARCHIVE_SUFFIX):
            out.append({"key": k, "name": _extract_package_name(k)})
    return out


def download_package(adapter: BaseProviderAdapter, key: str, dest_folder: str) -> str:
    raw = adapter.download_bytes(key)
    return unpack_package(raw, dest_folder)

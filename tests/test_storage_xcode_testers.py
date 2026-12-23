"""Tests for storage modes (Mac, Server, Dual), all eight customer storage providers against
local simulated HTTP servers, manual and automatic API fill, secret isolation, visual setup
panel CSRF protection, terminal wizard, local Xcode build and TestFlight testers in mock mode.

No external network is ever contacted. Zero real accounts or App Store Connect calls.
"""

import base64
import json
import os
import shutil
import socket
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_threskor import NoNetwork, make_ipa  # noqa: E402


def make_package(folder, bundle="com.example.demo", build="1", version="1.0.0"):
    os.makedirs(folder, exist_ok=True)
    make_ipa(os.path.join(folder, "Demo.ipa"), bundle=bundle, version=version, build=build)
    package_check.write_sums(folder)
    return folder
from threskor import contract, migrations, monitor, package_check, storage_catalog, storage_secrets, storage_sync, transport, xcode_build  # noqa: E402
from threskor.errors import StorageError  # noqa: E402

CLI = os.path.join(ROOT, "bin", "threskor")
PREVIOUS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "previous_version_0_1_0.tgz")


def free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class MockStorageServer:
    """Local loopback HTTP server simulating S3, Vercel Blob, Google Cloud Storage and Azure Blob."""

    def __init__(self, kind: str = "s3", buckets: list | None = None):
        self.kind = kind
        self.buckets = list(buckets or ["demo-bucket"])
        self.objects: dict = {}
        self.requests: list = []
        self.fail_writes = False
        self.server = None
        self.thread = None
        self.port = 0

    def start(self) -> str:
        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, fmt, *args):
                return

            def _send(self, code: int, body: bytes, ctype: str = "application/xml", extra: dict | None = None):
                self.send_response(code)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                for k, v in (extra or {}).items():
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(body)

            def _record(self):
                parent.requests.append((self.command, self.path, {k.lower(): v for k, v in self.headers.items()}))

            def do_GET(self):
                self._record()
                parsed = urllib.parse.urlparse(self.path)
                q = urllib.parse.parse_qs(parsed.query)
                auth = self.headers.get("Authorization", "")
                if parent.kind == "s3":
                    if not auth.startswith("AWS4-HMAC-SHA256 "):
                        self._send(403, b"missing sigv4")
                        return
                    if parsed.path in ("/", ""):
                        xml = "<ListAllMyBucketsResult><Buckets>" + "".join(
                            "<Bucket><Name>%s</Name></Bucket>" % b for b in parent.buckets
                        ) + "</Buckets></ListAllMyBucketsResult>"
                        self._send(200, xml.encode("utf-8"))
                        return
                    parts = parsed.path.lstrip("/").split("/", 1)
                    if len(parts) == 1 or q.get("list-type") == ["2"]:
                        prefix = (q.get("prefix") or [""])[0]
                        keys = [k for k in sorted(parent.objects) if k.startswith(prefix)]
                        xml = "<ListBucketResult>" + "".join("<Contents><Key>%s</Key></Contents>" % k for k in keys) + "</ListBucketResult>"
                        self._send(200, xml.encode("utf-8"))
                        return
                    key = urllib.parse.unquote(parts[1])
                    if key not in parent.objects:
                        self._send(404, b"not found")
                        return
                    self._send(200, parent.objects[key], "application/gzip")
                    return

                if parent.kind == "vercel_blob":
                    if not auth.startswith("Bearer "):
                        self._send(401, b"missing bearer")
                        return
                    if parsed.path in ("/", ""):
                        prefix = (q.get("prefix") or [""])[0]
                        blobs = [{"pathname": k} for k in sorted(parent.objects) if k.startswith(prefix)]
                        payload = json.dumps({"storeId": "store_demo123", "blobs": blobs}).encode("utf-8")
                        self._send(200, payload, "application/json")
                        return
                    key = urllib.parse.unquote(parsed.path.lstrip("/"))
                    if key not in parent.objects:
                        self._send(404, b"not found")
                        return
                    self._send(200, parent.objects[key], "application/gzip")
                    return

                if parent.kind == "gcs":
                    if not auth.startswith("Bearer "):
                        self._send(401, b"missing bearer")
                        return
                    if parsed.path == "/storage/v1/b":
                        payload = json.dumps({"items": [{"name": b} for b in parent.buckets]}).encode("utf-8")
                        self._send(200, payload, "application/json")
                        return
                    if parsed.path.endswith("/o"):
                        prefix = (q.get("prefix") or [""])[0]
                        items = [{"name": k} for k in sorted(parent.objects) if k.startswith(prefix)]
                        self._send(200, json.dumps({"items": items}).encode("utf-8"), "application/json")
                        return
                    if "/o/" in parsed.path:
                        key = urllib.parse.unquote(parsed.path.split("/o/", 1)[1])
                        if key not in parent.objects:
                            self._send(404, b"not found")
                            return
                        self._send(200, parent.objects[key], "application/gzip")
                        return
                    self._send(404, b"not found")
                    return

                if parent.kind == "azure_blob":
                    if not auth.startswith("SharedKey "):
                        self._send(403, b"missing sharedkey")
                        return
                    if parsed.path in ("/", "") and q.get("comp") == ["list"]:
                        xml = "<EnumerationResults><Containers>" + "".join(
                            "<Container><Name>%s</Name></Container>" % b for b in parent.buckets
                        ) + "</Containers></EnumerationResults>"
                        self._send(200, xml.encode("utf-8"))
                        return
                    if q.get("restype") == ["container"] and q.get("comp") == ["list"]:
                        prefix = (q.get("prefix") or [""])[0]
                        xml = "<EnumerationResults><Blobs>" + "".join(
                            "<Blob><Name>%s</Name></Blob>" % k for k in sorted(parent.objects) if k.startswith(prefix)
                        ) + "</Blobs></EnumerationResults>"
                        self._send(200, xml.encode("utf-8"))
                        return
                    parts = parsed.path.lstrip("/").split("/", 1)
                    key = urllib.parse.unquote(parts[1]) if len(parts) > 1 else ""
                    if key not in parent.objects:
                        self._send(404, b"not found")
                        return
                    self._send(200, parent.objects[key], "application/gzip")

            def do_PUT(self):
                self._record()
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                if parent.fail_writes:
                    self._send(503, b"simulated server outage")
                    return
                parsed = urllib.parse.urlparse(self.path)
                if parent.kind in ("s3", "azure_blob"):
                    parts = parsed.path.lstrip("/").split("/", 1)
                    key = urllib.parse.unquote(parts[1]) if len(parts) > 1 else parts[0]
                    parent.objects[key] = body
                    self._send(200, b"")
                    return
                if parent.kind == "vercel_blob":
                    key = urllib.parse.unquote(parsed.path.lstrip("/"))
                    parent.objects[key] = body
                    self._send(200, json.dumps({"pathname": key}).encode("utf-8"), "application/json")
                    return
                self._send(404, b"")

            def do_POST(self):
                self._record()
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                parsed = urllib.parse.urlparse(self.path)
                q = urllib.parse.parse_qs(parsed.query)
                if parent.kind == "gcs" and parsed.path == "/token":
                    self._send(200, json.dumps({"access_token": "mock_gcs_token", "expires_in": 3600}).encode("utf-8"), "application/json")
                    return
                if parent.fail_writes:
                    self._send(503, b"simulated server outage")
                    return
                if parent.kind == "gcs" and parsed.path.startswith("/upload/storage/v1/b/"):
                    key = (q.get("name") or [""])[0]
                    parent.objects[key] = body
                    self._send(200, json.dumps({"name": key}).encode("utf-8"), "application/json")
                    return
                if parent.kind == "vercel_blob" and parsed.path == "/delete":
                    data = json.loads(body.decode("utf-8"))
                    for u in data.get("urls", []):
                        k = urllib.parse.unquote(urllib.parse.urlparse(u).path.lstrip("/"))
                        parent.objects.pop(k, None)
                    self._send(200, b"{}", "application/json")
                    return
                self._send(404, b"")

            def do_DELETE(self):
                self._record()
                parsed = urllib.parse.urlparse(self.path)
                if parent.kind in ("s3", "azure_blob"):
                    parts = parsed.path.lstrip("/").split("/", 1)
                    key = urllib.parse.unquote(parts[1]) if len(parts) > 1 else parts[0]
                    parent.objects.pop(key, None)
                    self._send(204, b"")
                    return
                if parent.kind == "gcs" and "/o/" in parsed.path:
                    key = urllib.parse.unquote(parsed.path.split("/o/", 1)[1])
                    parent.objects.pop(key, None)
                    self._send(204, b"")
                    return
                self._send(404, b"")

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        return "http://127.0.0.1:%d" % self.port

    def stop(self):
        if self.server:
            self.server.shutdown()
            self.server.server_close()


def make_gcs_sa_file(folder: str, token_url: str) -> str:
    key_path = os.path.join(folder, "rsa_key.pem")
    subprocess.run(
        ["/usr/bin/openssl", "genpkey", "-algorithm", "RSA", "-pkeyopt", "rsa_keygen_bits:2048", "-out", key_path],
        check=True, capture_output=True,
    )
    with open(key_path, "r", encoding="utf-8") as fh:
        priv = fh.read()
    sa_path = os.path.join(folder, "gcs_sa.json")
    with open(sa_path, "w", encoding="utf-8") as fh:
        json.dump({
            "type": "service_account",
            "project_id": "demo-gcp-project",
            "client_email": "bot@demo-gcp-project.iam.gserviceaccount.com",
            "private_key": priv,
            "token_uri": token_url,
        }, fh)
    os.chmod(sa_path, 0o600)
    return sa_path


class BaseStorageTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.join(self.tmp.name, "home")
        self.stage = os.path.join(self.tmp.name, "stage")
        os.makedirs(self.stage)
        self.env = dict(os.environ, THRESKOR_HOME=self.home, THRESKOR_ALLOW_LOOPBACK_STORAGE="1")

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args, expect=0, stdin_text=None, env=None, cli=CLI):
        r = subprocess.run(
            [sys.executable, cli, *args],
            env=env or self.env,
            input=stdin_text,
            capture_output=True,
            text=True,
            timeout=120,
        )
        if expect is not None:
            self.assertEqual(r.returncode, expect, msg=r.stdout + r.stderr)
        return r


class TestStorageModesAndProviders(BaseStorageTest):
    def test_mac_mode_default_makes_no_network_calls(self):
        self.run_cli("init")
        self.run_cli("apps", "add", "com.example.alpha")
        r = self.run_cli("storage", "show", "--bundle-id", "com.example.alpha", "--json")
        data = json.loads(r.stdout)
        self.assertEqual(data["mode"], "mac")
        self.assertEqual(data["sync_state"], "local_only")
        pkg = make_package(os.path.join(self.stage, "p1"), bundle="com.example.alpha", build="1")
        shutil.copytree(pkg, os.path.join(self.home, "inbox", "p1"))
        os.environ["THRESKOR_HOME"] = self.home
        try:
            from threskor import cli as cli_mod
            with NoNetwork():
                cli_mod.main(["inbox", "--mock"]); self.assertEqual(cli_mod.main(["inbox", "--approve", "--mock"]), 0)
        finally:
            os.environ.pop("THRESKOR_HOME", None)
        self.assertTrue(os.path.isdir(os.path.join(self.home, "done", "p1")))

    def test_all_eight_providers_manual_and_autofill_and_roundtrip(self):
        self.run_cli("init")
        azure_key = base64.b64encode(b"0123456789abcdef0123456789abcdef").decode("ascii")
        cases = [
            ("cloudflare", "s3", {"account_id": "acct123"}, {"access_key_id": "AK_CF", "secret_access_key": "SECRET_CF_VAL"}, "bucket"),
            ("vercel", "vercel_blob", {}, {"blob_read_write_token": "vercel_blob_rw_DEMO123_SECRET_TOKEN"}, "store_id"),
            ("amazon_s3", "s3", {"region": "us-east-1"}, {"access_key_id": "AK_AWS", "secret_access_key": "SECRET_AWS_VAL", "session_token": "SESS_TOK"}, "bucket"),
            ("google_cloud_storage", "gcs", {}, {}, "bucket"),
            ("azure_blob", "azure_blob", {"account_name": "demoazure"}, {"account_key": azure_key}, "container"),
            ("backblaze_b2", "s3", {}, {"access_key_id": "AK_B2", "secret_access_key": "SECRET_B2_VAL"}, "bucket"),
            ("digitalocean_spaces", "s3", {"region": "nyc3"}, {"access_key_id": "AK_DO", "secret_access_key": "SECRET_DO_VAL"}, "bucket"),
            ("wasabi", "s3", {"region": "us-east-1"}, {"access_key_id": "AK_WS", "secret_access_key": "SECRET_WS_VAL"}, "bucket"),
        ]
        for idx, (prov, kind, fields, secrets, auto_key) in enumerate(cases, 1):
            srv = MockStorageServer(kind=kind, buckets=["auto-%s-bucket" % prov])
            url = srv.start()
            self.addCleanup(srv.stop)
            bundle = "com.example.p%d" % idx
            f = dict(fields)
            f["endpoint"] = url
            if prov == "google_cloud_storage":
                sa_dir = os.path.join(self.stage, "sa%d" % idx)
                os.makedirs(sa_dir, exist_ok=True)
                sa_path = make_gcs_sa_file(sa_dir, url + "/token")
                f["service_account_path"] = sa_path
                f["token_endpoint"] = url + "/token"

            args = ["storage", "set", bundle, "--mode", "dual", "--provider", prov]
            for k, v in f.items():
                args += ["--field", "%s=%s" % (k, v)]
            for k, v in secrets.items():
                args += ["--secret", "%s=%s" % (k, v)]
            self.run_cli(*args)

            # Automatic fill via provider API discovers bucket / container / store_id / project_id.
            r_auto = self.run_cli("storage", "autofill", bundle, "--json")
            auto_data = json.loads(r_auto.stdout)
            self.assertIn(auto_key, auto_data["discovered"], msg=prov)
            self.assertTrue(auto_data["applied"], msg=prov)

            # Push a real package and verify it landed on the simulated provider server.
            pkg = make_package(os.path.join(self.stage, "pkg_%s" % prov), bundle=bundle, build=str(idx))
            r_push = self.run_cli("storage", "push", bundle, pkg, "--json")
            push_data = json.loads(r_push.stdout)
            self.assertEqual(push_data["state"], "synced")
            self.assertEqual(len(srv.objects), 1, msg=prov)

            # Secrets never appear in config.json or storage show output.
            cfg_text = open(os.path.join(self.home, "config.json"), encoding="utf-8").read()
            show_out = self.run_cli("storage", "show", "--bundle-id", bundle, "--json").stdout
            for sv in secrets.values():
                self.assertNotIn(sv, cfg_text, msg="secret leaked in config for " + prov)
                self.assertNotIn(sv, show_out, msg="secret leaked in show for " + prov)

        # secrets.json has strict 0600 permissions.
        sec_path = os.path.join(self.home, "secrets.json")
        self.assertEqual(os.stat(sec_path).st_mode & 0o777, 0o600)

    def test_server_only_mode_pulls_delivers_archives_and_leaves_no_local_copy(self):
        srv = MockStorageServer(kind="s3", buckets=["server-only-bucket"])
        url = srv.start()
        self.addCleanup(srv.stop)
        self.run_cli("init")
        self.run_cli("apps", "add", "com.example.alpha")
        self.run_cli(
            "storage", "set", "com.example.alpha",
            "--mode", "server", "--provider", "cloudflare",
            "--field", "account_id=acct1",
            "--field", "endpoint=" + url,
            "--field", "bucket=server-only-bucket",
            "--secret", "access_key_id=AK1",
            "--secret", "secret_access_key=SK1_HIDDEN",
        )
        pkg = make_package(os.path.join(self.stage, "srvpkg1"), bundle="com.example.alpha", build="5")
        self.run_cli("storage", "push", "com.example.alpha", pkg)
        self.assertTrue(any("/packages/" in k for k in srv.objects))

        self.run_cli("inbox", "--mock", "--sync")
        r = self.run_cli("inbox", "--approve", "--mock", "--sync")
        self.assertIn("1 package(s), 0 failed", r.stdout)
        # Application lives only on server: done/ has no local copy, server has done/ archive.
        self.assertEqual(os.listdir(os.path.join(self.home, "done")), [])
        self.assertTrue(any("/done/" in k for k in srv.objects))
        self.assertFalse(any("/packages/" in k for k in srv.objects))
        st = self.run_cli("status", "--bundle-id", "com.example.alpha")
        self.assertIn("build 5  state canary", st.stdout)

    def test_dual_mode_server_failure_keeps_local_working_and_retries_later(self):
        srv = MockStorageServer(kind="s3", buckets=["dual-bucket"])
        url = srv.start()
        self.addCleanup(srv.stop)
        self.run_cli("init")
        self.run_cli("apps", "add", "com.example.alpha")
        self.run_cli(
            "storage", "set", "com.example.alpha",
            "--mode", "dual", "--provider", "amazon_s3",
            "--field", "region=us-east-1",
            "--field", "bucket=dual-bucket",
            "--field", "endpoint=" + url,
            "--secret", "access_key_id=AK_DUAL",
            "--secret", "secret_access_key=SK_DUAL_SECRET",
        )
        # Simulate server outage during delivery.
        srv.fail_writes = True
        pkg = make_package(os.path.join(self.stage, "dualpkg"), bundle="com.example.alpha", build="11")
        shutil.copytree(pkg, os.path.join(self.home, "inbox", "dualpkg"))
        self.run_cli("inbox", "--mock")
        r = self.run_cli("inbox", "--approve", "--mock")
        self.assertIn("1 package(s), 0 failed", r.stdout)
        self.assertIn("queued for retry", r.stdout)
        # Local Mac copy succeeded!
        self.assertTrue(os.path.isdir(os.path.join(self.home, "done", "dualpkg")))
        st_json = json.loads(self.run_cli("storage", "show", "--bundle-id", "com.example.alpha", "--json").stdout)
        self.assertEqual(st_json["sync_state"], "retry_pending")
        self.assertEqual(st_json["pending_retries"], 1)

        # Server recovers -> retry succeeds and clears queue!
        srv.fail_writes = False
        r_retry = self.run_cli("storage", "retry", "--bundle-id", "com.example.alpha")
        self.assertIn("1 synced, 0 failed", r_retry.stdout)
        st_after = json.loads(self.run_cli("storage", "show", "--bundle-id", "com.example.alpha", "--json").stdout)
        self.assertEqual(st_after["sync_state"], "synced")
        self.assertEqual(st_after["pending_retries"], 0)
        self.assertEqual(len(srv.objects), 1)

    def test_provider_host_allowlist_blocks_foreign_hosts(self):
        for prov, bad_url in (
            ("cloudflare", "https://example.com/bucket"),
            ("cloudflare", "http://acct.r2.cloudflarestorage.com/bucket"),
            ("vercel", "https://evil-vercel-storage.com/"),
            ("amazon_s3", "https://user:pass@s3.us-east-1.amazonaws.com/b"),
            ("azure_blob", "https://evil.windows.net/c"),
        ):
            with self.assertRaises(StorageError, msg=bad_url):
                transport._check_provider_url(prov, bad_url, allow_loopback=False)
        transport._check_provider_url("cloudflare", "https://abc123.r2.cloudflarestorage.com/", allow_loopback=False)
        transport._check_provider_url("vercel", "https://blob.vercel-storage.com/", allow_loopback=False)

    def test_visual_monitor_shows_mode_hides_secrets_and_protects_setup_with_csrf(self):
        srv = MockStorageServer(kind="vercel_blob")
        url = srv.start()
        self.addCleanup(srv.stop)
        self.run_cli("init")
        self.run_cli("apps", "add", "com.example.alpha")
        secret_tok = "vercel_blob_rw_TEST99_SUPER_SECRET_VALUE"
        self.run_cli(
            "storage", "set", "com.example.alpha",
            "--mode", "dual", "--provider", "vercel",
            "--field", "endpoint=" + url,
            "--secret", "blob_read_write_token=" + secret_tok,
        )

        # Start monitor with --allow-setup on loopback.
        port = free_port()
        proc = subprocess.Popen(
            [sys.executable, CLI, "monitor", "--port", str(port), "--allow-setup"],
            env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
        )
        self.addCleanup(lambda: (proc.terminate(), proc.wait(timeout=10)))
        for _ in range(80):
            try:
                urllib.request.urlopen("http://127.0.0.1:%d/api/overview" % port, timeout=1).read()
                break
            except Exception:
                time.sleep(0.1)

        # Overview and detail show mode & provider, NEVER secrets.
        ov = json.loads(urllib.request.urlopen("http://127.0.0.1:%d/api/overview" % port, timeout=5).read())
        self.assertEqual(ov["applications"][0]["storage_mode"], "dual")
        self.assertEqual(ov["applications"][0]["storage_provider"], "vercel")
        page = urllib.request.urlopen("http://127.0.0.1:%d/" % port, timeout=5).read().decode("utf-8")
        self.assertNotIn(secret_tok, page)
        self.assertNotIn(secret_tok, json.dumps(ov))

        # Extract CSRF token from page.
        marker = 'const CSRF = "'
        i = page.index(marker) + len(marker)
        csrf = page[i : page.index('"', i)]
        self.assertTrue(len(csrf) >= 20)

        # POST without token -> 403.
        req_no_tok = urllib.request.Request(
            "http://127.0.0.1:%d/api/storage/save" % port,
            data=json.dumps({"bundle_id": "com.example.beta", "mode": "mac"}).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req_no_tok, timeout=5)
        self.assertEqual(cm.exception.code, 403)

        # POST with cross-origin header -> 403.
        req_cross = urllib.request.Request(
            "http://127.0.0.1:%d/api/storage/save" % port,
            data=json.dumps({"bundle_id": "com.example.beta", "mode": "mac"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Threskor-Token": csrf, "Origin": "https://evil.example"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req_cross, timeout=5)
        self.assertEqual(cm.exception.code, 403)

        # POST to /api/overview is still refused with 405.
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:%d/api/overview" % port, method="POST"), timeout=5)
        self.assertEqual(cm.exception.code, 405)

        # Valid same-origin POST with CSRF token saves & autofills without returning secrets.
        req_auto = urllib.request.Request(
            "http://127.0.0.1:%d/api/storage/autofill" % port,
            data=json.dumps({"bundle_id": "com.example.alpha"}).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Threskor-Token": csrf, "Origin": "http://127.0.0.1:%d" % port},
            method="POST",
        )
        resp_body = urllib.request.urlopen(req_auto, timeout=5).read().decode("utf-8")
        self.assertNotIn(secret_tok, resp_body)
        resp_json = json.loads(resp_body)
        self.assertEqual(resp_json["discovered"].get("store_id"), "store_demo123")

    def test_terminal_wizard_saves_mac_mode(self):
        self.run_cli("init")
        r = self.run_cli("storage", "wizard", "com.example.wizard", "--lang", "es", stdin_text="1\n")
        self.assertIn("solo en esta Mac", r.stdout)
        st = json.loads(self.run_cli("storage", "show", "--bundle-id", "com.example.wizard", "--json").stdout)
        self.assertEqual(st["mode"], "mac")

    def test_migration_from_previous_version_preserves_pending_and_defaults_to_mac(self):
        dest = os.path.join(self.tmp.name, "prev")
        with tarfile.open(PREVIOUS) as tf:
            tf.extractall(dest, filter="data")
        old_cli = os.path.join(dest, "bin", "threskor")
        self.run_cli("init", cli=old_cli)
        self.run_cli("configure", "--app-id", "MOCKAPP1", "--non-interactive", cli=old_cli)
        pkg = make_package(os.path.join(self.stage, "oldpkg"), bundle="com.example.demo", build="1")
        shutil.copytree(pkg, os.path.join(self.home, "inbox", "oldpkg"))

        # Upgrade: run migrate & inbox with new version.
        self.run_cli("migrate")
        backups = [f for f in os.listdir(self.home) if f.startswith("config.json.backup.")]
        self.assertTrue(len(backups) >= 1)
        with open(os.path.join(self.home, "config.json"), encoding="utf-8") as fh:
            cfg = json.load(fh)
        self.assertEqual(cfg["schema"], 4)
        self.run_cli("inbox", "--mock")
        r_ib = self.run_cli("inbox", "--approve", "--mock")
        self.assertIn("1 package(s), 0 failed", r_ib.stdout)


class TestXcodeBuildAndTesters(BaseStorageTest):
    def _make_sim_xcodebuild(self, fail_archive: bool = False) -> str:
        script = os.path.join(self.stage, "sim_xcodebuild.py")
        body = f"""#!{sys.executable}
import os, sys
sys.path.insert(0, {os.path.dirname(os.path.abspath(__file__))!r})
from test_threskor import make_ipa
args = sys.argv[1:]
if "-version" in args:
    print("Xcode 17.0 (simulated)")
    sys.exit(0)
if "archive" in args:
    if {fail_archive!r}:
        print("simulated compile error", file=sys.stderr)
        sys.exit(65)
    idx = args.index("-archivePath")
    os.makedirs(args[idx + 1], exist_ok=True)
    sys.exit(0)
if "-exportArchive" in args:
    idx = args.index("-exportPath")
    out_dir = args[idx + 1]
    os.makedirs(out_dir, exist_ok=True)
    make_ipa(os.path.join(out_dir, "DemoApp.ipa"), bundle="com.example.alpha", version="2.0.0", build="77")
    sys.exit(0)
sys.exit(1)
"""
        with open(script, "w", encoding="utf-8") as fh:
            fh.write(body)
        os.chmod(script, 0o755)
        return script

    def test_xcode_unavailable_reported_honestly(self):
        if sys.platform != "darwin":
            r = self.run_cli("build", "--check", expect=3)
            self.assertIn("not available", r.stdout.lower())

    def test_xcode_build_and_deliver_with_local_simulator(self):
        self.run_cli("init")
        self.run_cli("apps", "add", "com.example.alpha")
        proj = os.path.join(self.stage, "Demo.xcodeproj")
        os.makedirs(proj)
        sim = self._make_sim_xcodebuild(fail_archive=False)
        env = dict(self.env, THRESKOR_XCODEBUILD_BIN=sim)
        r = self.run_cli("build", proj, "--scheme", "Demo", "--deliver", "--mock", env=env)
        self.assertIn("Build verified: com.example.alpha version 2.0.0 build 77", r.stdout)
        self.assertIn("in quarantine in the internal canary group", r.stdout)
        st = self.run_cli("status", "--bundle-id", "com.example.alpha", env=env)
        self.assertIn("build 77  state canary", st.stdout)

    def test_xcode_build_failure_is_isolated(self):
        self.run_cli("init")
        proj = os.path.join(self.stage, "Broken.xcodeproj")
        os.makedirs(proj)
        sim = self._make_sim_xcodebuild(fail_archive=True)
        env = dict(self.env, THRESKOR_XCODEBUILD_BIN=sim)
        r = self.run_cli("build", proj, "--scheme", "Broken", expect=3, env=env)
        self.assertIn("archive failed", r.stderr.lower())

    def test_testers_and_groups_management_in_mock_mode(self):
        self.run_cli("init")
        self.run_cli("apps", "add", "com.example.alpha")
        r_g = self.run_cli("testers", "groups", "--bundle-id", "com.example.alpha", "--mock")
        self.assertIn("Canary (internal)", r_g.stdout)
        self.assertIn("Fleet (internal)", r_g.stdout)

        r_add = self.run_cli(
            "testers", "add", "qa@example.com",
            "--first-name", "Ada", "--last-name", "Lovelace",
            "--group", "Canary", "--bundle-id", "com.example.alpha", "--mock",
        )
        self.assertIn("Tester added: qa@example.com", r_add.stdout)

        r_list = self.run_cli("testers", "list", "--group", "Canary", "--bundle-id", "com.example.alpha", "--mock")
        self.assertIn("qa@example.com", r_list.stdout)

        r_assign = self.run_cli("testers", "assign", "qa@example.com", "Fleet", "--bundle-id", "com.example.alpha", "--mock")
        self.assertIn("assigned to group Fleet", r_assign.stdout)

        r_rem_g = self.run_cli("testers", "remove", "qa@example.com", "--group", "Canary", "--bundle-id", "com.example.alpha", "--mock")
        self.assertIn("removed from group Canary", r_rem_g.stdout)
        self.assertNotIn("qa@example.com", self.run_cli("testers", "list", "--group", "Canary", "--bundle-id", "com.example.alpha", "--mock").stdout)
        self.assertIn("qa@example.com", self.run_cli("testers", "list", "--group", "Fleet", "--bundle-id", "com.example.alpha", "--mock").stdout)

        self.run_cli("testers", "remove", "qa@example.com", "--bundle-id", "com.example.alpha", "--mock")
        self.assertIn("No testers recorded", self.run_cli("testers", "list", "--bundle-id", "com.example.alpha", "--mock").stdout)

        # Invalid email is rejected cleanly.
        self.run_cli("testers", "add", "not-an-email", "--mock", expect=5)


if __name__ == "__main__":
    unittest.main(verbosity=2)

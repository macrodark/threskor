"""Tests for Threskor. They run in test mode and never contact App Store Connect."""

import base64
import hashlib
import json
import os
import plistlib
import shutil
import socket
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from threskor import apple, jwt_es256, license_gate, mock_apple, package_check, registry, transport  # noqa: E402
from threskor.errors import AppleError  # noqa: E402

CLI = os.path.join(ROOT, "bin", "threskor")


def make_ipa(path, bundle="com.example.demo", version="1.0.0", build="1", sign_on_macos=True):
    info = {
        "CFBundleIdentifier": bundle,
        "CFBundleShortVersionString": version,
        "CFBundleVersion": build,
        "CFBundleExecutable": "Demo",
        "CFBundlePackageType": "APPL",
    }
    if sys.platform == "darwin" and sign_on_macos and package_check.find_codesign():
        with tempfile.TemporaryDirectory(prefix="threskor-test-ipa-") as tmp:
            app_dir = os.path.join(tmp, "Payload", "Demo.app")
            os.makedirs(app_dir, exist_ok=True)
            with open(os.path.join(app_dir, "Info.plist"), "wb") as fh:
                fh.write(plistlib.dumps(info))
            exe = os.path.join(app_dir, "Demo")
            shutil.copyfile("/usr/bin/true", exe)
            os.chmod(exe, 0o755)
            subprocess.run(
                [package_check.find_codesign(), "--force", "--sign", "-", app_dir],
                check=True,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            with zipfile.ZipFile(path, "w") as zf:
                for root_dir, _, files in os.walk(os.path.join(tmp, "Payload")):
                    for fname in sorted(files):
                        full = os.path.join(root_dir, fname)
                        rel = os.path.relpath(full, tmp)
                        zf.write(full, rel)
        return
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("Payload/Demo.app/Info.plist", plistlib.dumps(info))
        zf.writestr("Payload/Demo.app/Demo", b"binary")


def make_package(folder, build="1", version="1.0.0", sign_on_macos=True):
    os.makedirs(folder, exist_ok=True)
    make_ipa(os.path.join(folder, "Demo.ipa"), version=version, build=build, sign_on_macos=sign_on_macos)
    with open(os.path.join(folder, "package.json"), "w") as fh:
        json.dump({"notes": "sample"}, fh)
    package_check.write_sums(folder)
    return folder


class NoNetwork:
    """Fails the test if any network connection is attempted."""

    def __enter__(self):
        self.orig = socket.socket.connect
        self.orig_create = socket.create_connection

        def blocked(*a, **k):
            raise AssertionError("network connection attempted")

        socket.socket.connect = blocked
        socket.create_connection = blocked
        return self

    def __exit__(self, *exc):
        socket.socket.connect = self.orig
        socket.create_connection = self.orig_create


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.join(self.tmp.name, "home")
        self.env = dict(os.environ, THRESKOR_HOME=self.home)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args, expect=0):
        r = subprocess.run([sys.executable, CLI, *args], env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, expect, msg=r.stdout + r.stderr)
        return r


class TestPackage(Base):
    def test_valid_package(self):
        p = make_package(os.path.join(self.tmp.name, "pkg"))
        info = package_check.verify(p)
        self.assertEqual(info["bundle_id"], "com.example.demo")
        self.assertEqual(info["build"], "1")
        sig = info["code_signature"]
        if sys.platform == "darwin":
            self.assertTrue(sig["checked"])
            self.assertTrue(sig["valid"])
        else:
            self.assertFalse(sig["checked"])
            self.assertIsNone(sig["valid"])

    def test_unsigned_ipa_behavior(self):
        p = make_package(os.path.join(self.tmp.name, "pkg_unsigned"), sign_on_macos=False)
        if sys.platform == "darwin":
            with self.assertRaises(package_check.PackageError):
                package_check.verify(p)
        else:
            info = package_check.verify(p)
            self.assertEqual(info["code_signature"]["status"], "unverified_non_macos")
            self.assertIsNone(info["code_signature"]["valid"])

    def test_md5_removed(self):
        self.assertFalse(hasattr(package_check, "md5_of"))

    def test_tampered_package(self):
        p = make_package(os.path.join(self.tmp.name, "pkg"))
        with open(os.path.join(p, "Demo.ipa"), "ab") as fh:
            fh.write(b"x")
        with self.assertRaises(package_check.PackageError):
            package_check.verify(p)

    def test_missing_sums(self):
        p = make_package(os.path.join(self.tmp.name, "pkg"))
        os.remove(os.path.join(p, "SHA256SUMS"))
        r = self.run_cli("verify", p, expect=3)
        self.assertIn("SHA256SUMS", r.stderr)


class TestJwt(Base):
    def test_token_verifies(self):
        key = os.path.join(self.tmp.name, "test_key.p8")
        pub = os.path.join(self.tmp.name, "test_pub.pem")
        subprocess.run(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", key], check=True)
        os.chmod(key, 0o600)
        subprocess.run(["openssl", "pkey", "-in", key, "-pubout", "-out", pub], check=True)
        jwt_es256.check_key_file(key)
        token = jwt_es256.make_token(key, "TESTKEYID", "test-issuer", now=1_700_000_000)
        h, p, s = token.split(".")
        header = json.loads(base64.urlsafe_b64decode(h + "=="))
        payload = json.loads(base64.urlsafe_b64decode(p + "=="))
        self.assertEqual(header["alg"], "ES256")
        self.assertEqual(payload["aud"], "appstoreconnect-v1")
        self.assertEqual(payload["exp"] - payload["iat"], 19 * 60)
        raw = base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
        self.assertEqual(len(raw), 64)

        def enc_int(b):
            b = b.lstrip(b"\x00") or b"\x00"
            if b[0] & 0x80:
                b = b"\x00" + b
            return b"\x02" + bytes([len(b)]) + b

        body = enc_int(raw[:32]) + enc_int(raw[32:])
        der = b"\x30" + bytes([len(body)]) + body
        sig = os.path.join(self.tmp.name, "sig.der")
        data = os.path.join(self.tmp.name, "data.txt")
        with open(sig, "wb") as fh:
            fh.write(der)
        with open(data, "wb") as fh:
            fh.write((h + "." + p).encode())
        v = subprocess.run(["openssl", "dgst", "-sha256", "-verify", pub, "-signature", sig, data], capture_output=True, text=True)
        self.assertIn("Verified OK", v.stdout)

    def test_bad_key_rejected(self):
        bad = os.path.join(self.tmp.name, "bad.p8")
        with open(bad, "w") as fh:
            fh.write("not a key")
        os.chmod(bad, 0o600)
        with self.assertRaises(jwt_es256.ConfigError):
            jwt_es256.check_key_file(bad)

    def test_world_readable_key_rejected(self):
        key = os.path.join(self.tmp.name, "open_key.p8")
        subprocess.run(["openssl", "ecparam", "-name", "prime256v1", "-genkey", "-noout", "-out", key], check=True)
        os.chmod(key, 0o644)
        with self.assertRaises(jwt_es256.ConfigError) as ctx:
            jwt_es256.check_key_file(key)
        self.assertIn("600", str(ctx.exception))


class TestLicense(Base):
    def test_own_use_allowed(self):
        self.assertTrue(license_gate.evaluate({"offering_mode": "own_use"})["allowed"])
        self.assertTrue(license_gate.evaluate({})["allowed"])

    def test_service_without_license_blocked_and_logged(self):
        os.environ["THRESKOR_HOME"] = self.home
        d = license_gate.evaluate({"offering_mode": "service_to_others"})
        self.assertFalse(d["allowed"])
        log_path = os.path.join(self.home, "license_events.log")
        with open(log_path) as fh:
            self.assertIn("BLOCKED", fh.read())
        self.assertEqual(os.stat(log_path).st_mode & 0o777, 0o600)

    def test_service_with_unverifiable_license_blocked(self):
        lic = os.path.join(self.tmp.name, "lic.json")
        with open(lic, "w") as fh:
            json.dump({"payload": base64.b64encode(b"{}").decode(), "signature": base64.b64encode(b"x").decode()}, fh)
        d = license_gate.evaluate({"offering_mode": "service_to_others", "commercial_license_path": lic})
        self.assertFalse(d["allowed"])

    def test_unknown_mode_blocked(self):
        self.assertFalse(license_gate.evaluate({"offering_mode": "reseller"})["allowed"])

    def test_cli_blocks_service_mode_but_not_personal(self):
        p = make_package(os.path.join(self.tmp.name, "pkg"))
        self.run_cli("configure", "--non-interactive", "--offering-mode", "service_to_others")
        r = self.run_cli("deliver", p, "--mock", expect=4)
        self.assertIn("license", r.stderr.lower())
        self.run_cli("verify", p)
        self.run_cli("configure", "--non-interactive", "--offering-mode", "own_use")
        self.run_cli("deliver", p, "--mock")


class TestFlow(Base):
    def test_full_cycle_in_mock_mode_without_network(self):
        p1 = make_package(os.path.join(self.tmp.name, "pkg1"), build="1")
        p2 = make_package(os.path.join(self.tmp.name, "pkg2"), build="2", version="1.1.0")
        self.run_cli("init")
        self.run_cli("doctor", "--mock", "--check-apple")
        self.run_cli("groups", "--mock", "--bundle-id", "com.example.demo")
        r = self.run_cli("deliver", p1, "--mock")
        self.assertIn("canary", r.stdout)
        self.run_cli("release", "com.example.demo", "1", "--mock", expect=7)
        self.run_cli("smoke", "com.example.demo", "1", "pass")
        self.run_cli("release", "com.example.demo", "1", "--mock")
        self.run_cli("deliver", p2, "--mock")
        self.run_cli("smoke", "com.example.demo", "2", "fail", "--note", "crash on launch")
        r = self.run_cli("rollback", "com.example.demo", "2", "--mock")
        self.assertIn("previous stable build 1", r.stdout)
        r = self.run_cli("status")
        self.assertIn("build 1  state fleet", r.stdout)
        self.assertIn("build 2  state rolled_back", r.stdout)
        mock_path = os.path.join(self.home, "mock_apple.json")
        self.assertEqual(os.stat(mock_path).st_mode & 0o777, 0o600)
        with open(mock_path) as fh:
            mock = json.load(fh)
        self.assertTrue(mock["builds"]["MOCKBUILD2"]["expired"])
        self.assertIn("MOCKBUILD1", mock["groups"]["G_FLEET"]["builds"])
        self.assertNotIn("MOCKBUILD2", mock["groups"]["G_FLEET"]["builds"])
        with open(os.path.join(self.home, "registry.json")) as fh:
            reg = json.load(fh)
        b2 = [b for b in reg["builds"] if b["build"] == "2"][0]
        hist_states = [h["state"] for h in b2["history"]]
        self.assertIn("verified", hist_states)
        self.assertIn("expired", hist_states)
        self.assertEqual(hist_states[-1], "rolled_back")

    def test_rollback_refuses_active_fleet_build(self):
        p1 = make_package(os.path.join(self.tmp.name, "pkg1"), build="1")
        self.run_cli("deliver", p1, "--mock")
        self.run_cli("smoke", "com.example.demo", "1", "pass")
        self.run_cli("release", "com.example.demo", "1", "--mock")
        r = self.run_cli("rollback", "com.example.demo", "1", "--mock", expect=7)
        self.assertIn("active stable fleet build", r.stderr)
        with open(os.path.join(self.home, "mock_apple.json")) as fh:
            mock = json.load(fh)
        self.assertFalse(mock["builds"]["MOCKBUILD1"]["expired"])

    def test_group_validation_rejects_external_auto_and_unknown(self):
        p1 = make_package(os.path.join(self.tmp.name, "pkg1"), build="1")
        self.run_cli("init")
        mock_path = os.path.join(self.home, "mock_apple.json")
        for bad_group, expected_text in (
            ({"app": "MOCKAPP1", "name": "Canary", "internal": False, "auto": False, "builds": []}, "internal"),
            ({"app": "MOCKAPP1", "name": "Canary", "internal": True, "auto": True, "builds": []}, "automatic distribution"),
            ({"app": "MOCKAPP1", "name": "Canary", "internal": True, "auto": None, "builds": []}, "unknown"),
        ):
            data = {
                "apps": {"com.example.demo": {"id": "MOCKAPP1", "name": "Demo"}},
                "uploads": {},
                "builds": {},
                "groups": {
                    "G_CANARY": bad_group,
                    "G_FLEET": {"app": "MOCKAPP1", "name": "Fleet", "internal": True, "auto": False, "builds": []},
                },
                "checks_before_processed": 1,
            }
            with open(mock_path, "w") as fh:
                json.dump(data, fh)
            r = self.run_cli("deliver", p1, "--mock", expect=6)
            self.assertIn(expected_text, r.stderr.lower())

    def test_non_valid_processing_not_assigned_to_canary(self):
        p1 = make_package(os.path.join(self.tmp.name, "pkg1"), build="42")
        self.run_cli("init")
        mock_path = os.path.join(self.home, "mock_apple.json")
        data = {
            "apps": {"com.example.demo": {"id": "MOCKAPP1", "name": "Demo"}},
            "uploads": {},
            "builds": {
                "MOCKBUILD42": {
                    "app": "MOCKAPP1", "version": "1.0.0", "build": "42",
                    "processing": "PROCESSING", "expired": False,
                }
            },
            "groups": {
                "G_CANARY": {"app": "MOCKAPP1", "name": "Canary", "internal": True, "auto": False, "builds": []},
                "G_FLEET": {"app": "MOCKAPP1", "name": "Fleet", "internal": True, "auto": False, "builds": []},
            },
            "checks_before_processed": 1,
        }
        with open(mock_path, "w") as fh:
            json.dump(data, fh)
        r = self.run_cli("deliver", p1, "--mock", expect=0)
        self.assertIn("not valid for distribution yet", r.stdout)
        status = self.run_cli("status")
        self.assertIn("build 42  state processing", status.stdout)
        with open(mock_path) as fh:
            mock = json.load(fh)
        self.assertEqual(mock["groups"]["G_CANARY"]["builds"], [])

    def test_find_build_uses_marketing_version(self):
        os.environ["THRESKOR_HOME"] = self.home
        client = mock_apple.MockAppleClient()
        data = client._load()
        data["builds"]["B_OLD"] = {"app": "MOCKAPP1", "version": "1.0.0", "build": "10", "processing": "VALID", "expired": False}
        data["builds"]["B_NEW"] = {"app": "MOCKAPP1", "version": "2.0.0", "build": "10", "processing": "VALID", "expired": False}
        client._save(data)
        self.assertEqual(client.find_build("MOCKAPP1", "1.0.0", "10")["id"], "B_OLD")
        self.assertEqual(client.find_build("MOCKAPP1", "2.0.0", "10")["id"], "B_NEW")
        self.assertIsNone(client.find_build("MOCKAPP1", "3.0.0", "10"))

        seen_paths = []

        class FakeApple(apple.AppleClient):
            def call(self, method, path, body=None):
                seen_paths.append(path)
                return {
                    "data": [
                        {
                            "id": "B1",
                            "attributes": {"version": "10", "processingState": "VALID", "expired": False},
                            "relationships": {"preReleaseVersion": {"data": {"id": "PRV1"}}},
                        },
                        {
                            "id": "B2",
                            "attributes": {"version": "10", "processingState": "VALID", "expired": False},
                            "relationships": {"preReleaseVersion": {"data": {"id": "PRV2"}}},
                        },
                    ],
                    "included": [
                        {"type": "preReleaseVersions", "id": "PRV1", "attributes": {"version": "1.0.0"}},
                        {"type": "preReleaseVersions", "id": "PRV2", "attributes": {"version": "2.0.0"}},
                    ],
                }

        fake = FakeApple("k", "kid", "iss")
        found = fake.find_build("APP1", "2.0.0", "10")
        self.assertEqual(found["id"], "B2")
        self.assertIn("filter[preReleaseVersion.version]=2.0.0", seen_paths[0])
        self.assertIn("include=preReleaseVersion", seen_paths[0])

    def test_duplicate_delivery_refused(self):
        p1 = make_package(os.path.join(self.tmp.name, "pkg1"), build="1")
        self.run_cli("deliver", p1, "--mock")
        self.run_cli("deliver", p1, "--mock", expect=7)

    def test_mock_mode_makes_no_network_calls_in_process(self):
        p1 = make_package(os.path.join(self.tmp.name, "pkg1"), build="1")
        os.environ["THRESKOR_HOME"] = self.home
        from threskor import cli
        with NoNetwork():
            self.assertEqual(cli.main(["deliver", p1, "--mock"]), 0)
            self.assertEqual(cli.main(["smoke", "com.example.demo", "1", "pass"]), 0)
            self.assertEqual(cli.main(["release", "com.example.demo", "1", "--mock"]), 0)


class TestPrivacy(unittest.TestCase):
    def test_network_only_in_transport_module(self):
        src = os.path.join(ROOT, "src", "threskor")
        for name in os.listdir(src):
            if not name.endswith(".py") or name == "transport.py":
                continue
            with open(os.path.join(src, name)) as fh:
                text = fh.read()
            for needle in ("urllib.request", "from urllib import", "http.client", "socket", "requests", "smtplib", "ftplib"):
                if name == "monitor.py" and needle == "socket":
                    # The visual monitor only listens on the loopback address of this computer.
                    self.assertIn("DEFAULT_HOST = '127.0.0.1'".replace("'", chr(34)), text)
                    self.assertIn("LOOPBACK = ('127.0.0.1', '::1', 'localhost')".replace("'", chr(34)), text)
                    continue
                self.assertNotIn(needle, text, msg="%s uses %s" % (name, needle))

    def test_transport_allows_only_https_and_apple_hosts(self):
        with self.assertRaises(AppleError):
            transport.api_request("GET", "https://example.com/v1/apps", "t")
        with self.assertRaises(AppleError):
            transport.api_request("GET", "http://api.appstoreconnect.apple.com/v1/apps", "t")
        with self.assertRaises(AppleError):
            transport.put_part("http://store-001.blobstore.apple.com/part", "PUT", [], b"")
        for bad_upload_url in (
            "https://example.com/part",
            "https://apple.com.example.org/part",
            "https://evil-apple.com/part",
            "https://api.appstoreconnect.apple.com@example.com/part",
            "https://user:pass@store-001.blobstore.apple.com/part",
        ):
            with self.assertRaises(AppleError, msg=bad_upload_url):
                transport.put_part(bad_upload_url, "PUT", [], b"")
        # Valid Apple upload hosts pass URL validation without making a network call.
        transport._check_url("https://store-001.blobstore.apple.com/upload/part1", api_call=False)
        transport._check_url("https://api.appstoreconnect.apple.com/v1/apps", api_call=True)

    def test_no_telemetry_words_as_endpoints(self):
        src = os.path.join(ROOT, "src")
        for base, _, files in os.walk(src):
            for f in files:
                if f.endswith(".py"):
                    with open(os.path.join(base, f)) as fh:
                        text = fh.read().lower()
                    self.assertNotIn("telemetry.", text)
                    self.assertNotIn("analytics.", text)


class TestInbox(Base):
    def test_inbox_processes_bot_packages_and_isolates_failures(self):
        self.run_cli("init")
        inbox = os.path.join(self.home, "inbox")
        make_package(os.path.join(inbox, "a-good"), build="7")
        bad = make_package(os.path.join(inbox, "b-bad"), build="8")
        with open(os.path.join(bad, "Demo.ipa"), "ab") as fh:
            fh.write(b"tampered")
        make_package(os.path.join(inbox, "c-good"), build="9")
        make_package(os.path.join(inbox, "d-writing.partial"), build="10")
        self.run_cli("inbox", "--mock")
        r = self.run_cli("inbox", "--approve", "--mock", expect=8)
        self.assertIn("3 package(s), 1 failed", r.stdout)
        self.assertTrue(os.path.isdir(os.path.join(self.home, "done", "a-good")))
        self.assertTrue(os.path.isdir(os.path.join(self.home, "done", "c-good")))
        self.assertTrue(os.path.isdir(os.path.join(self.home, "failed", "b-bad")))
        self.assertTrue(os.path.isdir(os.path.join(inbox, "d-writing.partial")))
        r = self.run_cli("status")
        self.assertIn("build 7  state canary", r.stdout)
        self.assertIn("build 9  state canary", r.stdout)
        self.run_cli("inbox", "--mock")
        r = self.run_cli("inbox", "--mock")
        self.assertIn("empty", r.stdout)
        r = self.run_cli("inbox", "--approve", "--mock")
        self.assertIn("No packages are waiting", r.stdout)


class TestDependencies(unittest.TestCase):
    STDLIB_OK = {
        "argparse", "base64", "datetime", "getpass", "hashlib", "json", "os", "plistlib",
        "shutil", "subprocess", "ast", "sys", "time", "urllib", "zipfile", "socket", "tempfile", "unittest",
        "contextlib", "threading", "concurrent", "fcntl", "errno", "msvcrt", "fnmatch", "html",
        "http", "io", "copy", "contextvars", "tarfile", "test_threskor", "hmac", "secrets", "xml", "re", "email", "stat",
    }

    def test_only_standard_library_imports(self):
        import ast
        for base in ("src", "tests", "bin"):
            for root, _, files in os.walk(os.path.join(ROOT, base)):
                for f in files:
                    if not (f.endswith(".py") or f == "threskor"):
                        continue
                    tree = ast.parse(open(os.path.join(root, f)).read())
                    for node in ast.walk(tree):
                        names = []
                        if isinstance(node, ast.Import):
                            names = [a.name.split(".")[0] for a in node.names]
                        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                            names = [node.module.split(".")[0]]
                        for n in names:
                            self.assertTrue(n in self.STDLIB_OK or n == "threskor", msg="%s imports %s" % (f, n))

    def test_installer_downloads_nothing(self):
        for s in ("install.sh", "uninstall.sh"):
            text = open(os.path.join(ROOT, "scripts", s)).read()
            for needle in ("curl", "wget", "pip", "npm", "brew", "gem ", "git clone"):
                self.assertNotIn(needle, text)


if __name__ == "__main__":
    unittest.main(verbosity=2)

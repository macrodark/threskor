"""Tests for Threskor. They run in test mode and never contact App Store Connect."""

import base64
import hashlib
import json
import os
import plistlib
import socket
import subprocess
import sys
import tempfile
import unittest
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))

from threskor import jwt_es256, license_gate, package_check  # noqa: E402

CLI = os.path.join(ROOT, "bin", "threskor")


def make_ipa(path, bundle="com.example.demo", version="1.0.0", build="1"):
    info = {"CFBundleIdentifier": bundle, "CFBundleShortVersionString": version, "CFBundleVersion": build}
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr("Payload/Demo.app/Info.plist", plistlib.dumps(info))
        zf.writestr("Payload/Demo.app/Demo", b"binary")


def make_package(folder, build="1", version="1.0.0"):
    os.makedirs(folder, exist_ok=True)
    make_ipa(os.path.join(folder, "Demo.ipa"), version=version, build=build)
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
        subprocess.run(["openssl", "pkey", "-in", key, "-pubout", "-out", pub], check=True)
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
        with self.assertRaises(jwt_es256.ConfigError):
            jwt_es256.check_key_file(bad)


class TestLicense(Base):
    def test_own_use_allowed(self):
        self.assertTrue(license_gate.evaluate({"offering_mode": "own_use"})["allowed"])
        self.assertTrue(license_gate.evaluate({})["allowed"])

    def test_service_without_license_blocked_and_logged(self):
        os.environ["THRESKOR_HOME"] = self.home
        d = license_gate.evaluate({"offering_mode": "service_to_others"})
        self.assertFalse(d["allowed"])
        with open(os.path.join(self.home, "license_events.log")) as fh:
            self.assertIn("BLOCKED", fh.read())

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
        with open(os.path.join(self.home, "mock_apple.json")) as fh:
            mock = json.load(fh)
        self.assertTrue(mock["builds"]["MOCKBUILD2"]["expired"])
        self.assertIn("MOCKBUILD1", mock["groups"]["G_FLEET"]["builds"])
        self.assertNotIn("MOCKBUILD2", mock["groups"]["G_FLEET"]["builds"])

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
                self.assertNotIn(needle, text, msg="%s uses %s" % (name, needle))

    def test_transport_allows_only_https_and_apple_api_host(self):
        from threskor import transport
        from threskor.errors import AppleError
        with self.assertRaises(AppleError):
            transport.api_request("GET", "https://example.com/v1/apps", "t")
        with self.assertRaises(AppleError):
            transport.api_request("GET", "http://api.appstoreconnect.apple.com/v1/apps", "t")
        with self.assertRaises(AppleError):
            transport.put_part("http://example.com/part", "PUT", [], b"")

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
        r = self.run_cli("inbox", "--mock", expect=8)
        self.assertIn("3 package(s), 1 failed", r.stdout)
        self.assertTrue(os.path.isdir(os.path.join(self.home, "done", "a-good")))
        self.assertTrue(os.path.isdir(os.path.join(self.home, "done", "c-good")))
        self.assertTrue(os.path.isdir(os.path.join(self.home, "failed", "b-bad")))
        self.assertTrue(os.path.isdir(os.path.join(inbox, "d-writing.partial")))
        r = self.run_cli("status")
        self.assertIn("build 7  state canary", r.stdout)
        self.assertIn("build 9  state canary", r.stdout)
        r = self.run_cli("inbox", "--mock")
        self.assertIn("empty", r.stdout)


class TestDependencies(unittest.TestCase):
    STDLIB_OK = {
        "argparse", "base64", "datetime", "getpass", "hashlib", "json", "os", "plistlib",
        "shutil", "subprocess", "ast", "sys", "time", "urllib", "zipfile", "socket", "tempfile", "unittest",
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

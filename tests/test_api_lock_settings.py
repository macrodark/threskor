"""Tests for contract 1.3: bot tokens, assignments and the lock of one bot per application,
the general bot API, per project sub APIs, the functionality field, settings, held inbox
packages and App Store preparation. Everything runs in mock mode on this computer."""

import json
import os
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_threskor import make_ipa  # noqa: E402
from threskor import assignments, bot_tokens, config as config_mod, contract, monitor, project_docs, settings  # noqa: E402

CLI = os.path.join(ROOT, "bin", "threskor")
A = "com.example.alpha"
B = "com.example.beta"


def make_pkg(folder, bundle=A, build="1", token=None):
    os.makedirs(folder, exist_ok=True)
    make_ipa(os.path.join(folder, "Demo.ipa"), bundle=bundle, build=build)
    with open(os.path.join(folder, "package.json"), "w") as fh:
        json.dump({"provider": "grokbot"}, fh)
    if token:
        with open(os.path.join(folder, "bot.token"), "w") as fh:
            fh.write(token)
    from threskor import package_check
    package_check.write_sums(folder)
    return folder


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def http(method, url, token=None, body=None, headers=None):
    data = json.dumps(body).encode() if body is not None else (b"{}" if method == "POST" else None)
    req = urllib.request.Request(url, data=data, method=method)
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    for k, v in (headers or {}).items():
        req.add_header(k, v)
    try:
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.status, json.loads(r.read().decode() or "{}")
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode()
        try:
            return exc.code, json.loads(raw or "{}")
        except ValueError:
            return exc.code, {"raw": raw}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.join(self.tmp.name, "home")
        self.env = dict(os.environ, THRESKOR_HOME=self.home)
        self.env.pop("THRESKOR_BOT_TOKEN", None)
        self.procs = []
        self.run_cli("init")
        self._old_home = os.environ.get("THRESKOR_HOME")
        os.environ["THRESKOR_HOME"] = self.home

    def tearDown(self):
        for p in self.procs:
            try:
                p.terminate()
                p.wait(timeout=10)
            except Exception:
                pass
        try:
            from threskor import project_api
            for row in project_api.load_ports().get("projects", {}).values():
                pid = row.get("pid")
                if pid:
                    try:
                        os.kill(int(pid), 15)
                    except OSError:
                        pass
        except Exception:
            pass
        if self._old_home is None:
            os.environ.pop("THRESKOR_HOME", None)
        else:
            os.environ["THRESKOR_HOME"] = self._old_home
        self.tmp.cleanup()

    def run_cli(self, *args, expect=0, token=None):
        env = dict(self.env)
        if token:
            env["THRESKOR_BOT_TOKEN"] = token
        r = subprocess.run([sys.executable, CLI, *args], env=env, capture_output=True, text=True, timeout=180)
        if expect is not None:
            self.assertEqual(r.returncode, expect, msg=r.stdout + r.stderr)
        return r

    def token_for(self, bot, apps=None, perms=None):
        args = ["tokens", "create", "--bot", bot, "--json"]
        if apps:
            args += ["--apps", ",".join(apps)]
        if perms:
            args += ["--permissions", ",".join(perms)]
        return json.loads(self.run_cli(*args).stdout)

    def assign(self, bundle, bot):
        return json.loads(self.run_cli("assign", "set", bundle, "--bot", bot, "--json").stdout)

    def mode(self, path):
        return stat.S_IMODE(os.stat(path).st_mode)


class TestTokens(Base):
    def test_tokens_store_only_hash_with_private_permissions(self):
        out = self.token_for("alpha")
        path = os.path.join(self.home, "bot_tokens.json")
        text = open(path).read()
        self.assertNotIn(out["token"], text)
        self.assertEqual(self.mode(path), 0o600)
        listed = self.run_cli("tokens", "list").stdout
        self.assertNotIn(out["token"], listed)
        self.assertIn("alpha", listed)
        self.assertEqual(bot_tokens.authenticate(out["token"])["bot"], "alpha")
        self.assertIsNone(bot_tokens.authenticate(out["token"] + "x"))

    def test_revoked_and_expired_tokens_are_refused(self):
        out = self.token_for("alpha")
        self.run_cli("tokens", "revoke", out["id"])
        self.assertIsNone(bot_tokens.authenticate(out["token"]))
        exp = self.token_for("beta")
        data = json.load(open(os.path.join(self.home, "bot_tokens.json")))
        for t in data["tokens"]:
            if t["id"] == exp["id"]:
                t["expires_at"] = "2000-01-01T00:00:00Z"
        json.dump(data, open(os.path.join(self.home, "bot_tokens.json"), "w"))
        self.assertIsNone(bot_tokens.authenticate(exp["token"]))
        self.run_cli("tokens", "create", "--bot", "x", "--expires", "not a date", expect=5)

    def test_bot_cannot_manage_tokens_or_assignments(self):
        out = self.token_for("alpha")
        self.run_cli("tokens", "list", token=out["token"], expect=10)
        self.run_cli("assign", "set", A, "--bot", "alpha", token=out["token"], expect=10)
        self.run_cli("inbox", "--approve", "--mock", token=out["token"], expect=10)


class TestAssignmentsAndLock(Base):
    def test_one_bot_per_application_and_owner_assignment(self):
        a = self.token_for("alpha")
        b = self.token_for("beta")
        self.run_cli("apps", "add", A)
        first = assignments.take(assignments.identity_from_token(a["token"]), A)
        with self.assertRaises(assignments.AssignmentError):
            assignments.take(assignments.identity_from_token(b["token"]), A)
        assignments.release(A, bot_identity=first_ident(first, a))
        with self.assertRaises(assignments.AssignmentError):
            assignments.take(assignments.identity_from_token(b["token"]), A)
        res = self.assign(A, "beta")
        self.assertEqual(res["bot"], "beta")
        self.assertIsNone(bot_tokens.authenticate(first["token"]))

    def test_unassigned_bot_cannot_read_or_change_and_owner_keeps_access(self):
        self.run_cli("apps", "add", A)
        a = self.token_for("alpha")
        b = self.token_for("beta")
        pa = self.assign(A, "alpha")["token"]
        pkg = make_pkg(os.path.join(self.tmp.name, "pkg"), A, "1")
        self.run_cli("deliver", pkg, "--mock", token=pa)
        for args in (["status", "--bundle-id", A], ["deliver", pkg, "--mock"], ["canary", A, "1", "--mock"],
                     ["smoke", A, "1", "pass"], ["release", A, "1", "--mock"], ["rollback", A, "1", "--mock"],
                     ["testers", "list", "--bundle-id", A, "--mock"], ["storage", "show", A],
                     ["storage", "set", A, "--mode", "mac"], ["apps", "remove", A], ["functionality", "show", A],
                     ["appstore-prepare", A, "1", "--mock"]):
            r = self.run_cli(*args, token=b["token"], expect=10)
            self.assertIn("APP_LOCKED_FOR_OTHER_BOT", r.stderr)
            self.assertIn("Rechazado", r.stderr)
        r = self.run_cli("status", token=b["token"])
        self.assertNotIn(A, r.stdout)
        r = self.run_cli("apps", "list", token=b["token"])
        self.assertNotIn(A, r.stdout)
        # the assigned bot and the owner keep access
        self.run_cli("status", "--bundle-id", A, token=pa)
        self.run_cli("status", "--bundle-id", A)
        self.run_cli("smoke", A, "1", "pass")
        rows = assignments.rejections(100)
        self.assertGreaterEqual(len(rows), 12)
        text = open(os.path.join(self.home, "lock_rejections.jsonl")).read()
        self.assertNotIn(b["token"], text)
        self.assertEqual(self.mode(os.path.join(self.home, "app_locks.json")), 0o600)

    def test_permission_limited_token(self):
        self.run_cli("apps", "add", A)
        pa = self.assign(A, "alpha")["token"]
        limited = self.token_for("alpha", perms=["status"])
        self.run_cli("status", "--bundle-id", A, token=limited["token"])
        pkg = make_pkg(os.path.join(self.tmp.name, "pkg"), A, "1")
        self.run_cli("deliver", pkg, "--mock", token=limited["token"], expect=10)
        self.run_cli("status", "--bundle-id", A, token=pa)

    def test_invalid_token_in_terminal_is_refused(self):
        self.run_cli("status", "--bundle-id", A, token="thk_invalid", expect=10)

    def test_reassignment_is_atomic_against_running_operation(self):
        self.run_cli("apps", "add", A)
        pa = self.assign(A, "alpha")["token"]
        ident = assignments.identity_from_token(pa)
        started = threading.Event()
        release = threading.Event()
        outcome = {}

        def op():
            os.environ["THRESKOR_HOME"] = self.home
            try:
                with assignments.guard(A, "deliver", "deliver", ident=ident):
                    started.set()
                    release.wait(10)
                    outcome["inside"] = assignments.holder(A)
            except Exception as exc:
                outcome["error"] = exc

        t = threading.Thread(target=op)
        t.start()
        started.wait(10)
        done = threading.Event()

        def reassign():
            os.environ["THRESKOR_HOME"] = self.home
            self.assign(A, "beta")
            done.set()

        r = threading.Thread(target=reassign)
        r.start()
        time.sleep(0.5)
        self.assertFalse(done.is_set(), "reassignment must wait for the running operation")
        release.set()
        t.join(10)
        r.join(20)
        self.assertEqual(outcome.get("inside"), "alpha")
        self.assertTrue(done.is_set())
        with self.assertRaises(assignments.AssignmentRejected):
            with assignments.guard(A, "deliver", "deliver", ident=ident):
                pass
        self.assertIsNone(bot_tokens.authenticate(pa))


def first_ident(result, general):
    return assignments.identity_from_token(result["token"])


class TestInboxIdentity(Base):
    def held(self):
        d = os.path.join(self.home, "held")
        return sorted(os.listdir(d)) if os.path.isdir(d) else []

    def test_package_without_identity_waits_and_is_not_lost(self):
        inbox = os.path.join(self.home, "inbox")
        make_pkg(os.path.join(inbox, "p1"), A, "1")
        r = self.run_cli("inbox", "--mock")
        self.assertIn("waiting for the owner", r.stdout)
        self.assertEqual(self.held(), ["p1"])
        self.assertEqual(os.listdir(inbox), [])
        self.assertIn("p1", self.run_cli("inbox", "--held").stdout)
        self.run_cli("inbox", "--approve", "--mock")
        self.assertTrue(os.path.isdir(os.path.join(self.home, "done", "p1")))
        self.assertEqual(self.held(), [])

    def test_package_with_assigned_bot_token_is_delivered_and_other_bot_is_held(self):
        self.run_cli("apps", "add", A)
        pa = self.assign(A, "alpha")["token"]
        pb = self.assign(B, "beta")["token"]
        self.run_cli("apps", "add", B)
        inbox = os.path.join(self.home, "inbox")
        make_pkg(os.path.join(inbox, "ok"), A, "1", token=pa)
        make_pkg(os.path.join(inbox, "bad"), A, "2", token=pb)
        self.run_cli("inbox", "--mock")
        self.assertTrue(os.path.isdir(os.path.join(self.home, "done", "ok")))
        self.assertEqual(self.held(), ["bad"])
        self.assertTrue(os.path.isfile(os.path.join(self.home, "held", "bad", "bot.token")))


class TestApisAndProjects(Base):
    def start_general(self):
        port = free_port()
        p = subprocess.Popen([sys.executable, CLI, "api", "serve", "--port", str(port)], env=self.env,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.procs.append(p)
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
                break
            except OSError:
                time.sleep(0.05)
        return port

    def test_general_api_creates_project_with_own_port_and_sub_api(self):
        port = self.start_general()
        base = "http://127.0.0.1:%d" % port
        code, _ = http("GET", base + "/bot/v1/status")
        self.assertEqual(code, 401)
        a = self.token_for("alpha")
        code, res = http("POST", base + "/bot/v1/projects", a["token"], {"bundle_id": A, "name": "Alpha"})
        self.assertEqual(code, 200, res)
        proj = res["project"]
        self.assertTrue(proj["project_api_started"])
        sub = proj["sub_api"]["port"]
        self.assertNotEqual(sub, 8765)
        self.assertGreaterEqual(sub, 8800)
        pt = proj["project_token"]
        b = self.token_for("beta")
        code, res2 = http("POST", base + "/bot/v1/projects", b["token"], {"bundle_id": A, "name": "Alpha"})
        self.assertNotEqual(code, 200)
        code, dup = http("POST", base + "/bot/v1/take", b["token"], {"bundle_id": A})
        self.assertNotEqual(code, 200)
        sbase = "http://127.0.0.1:%d" % sub
        code, st = http("GET", sbase + "/status", pt)
        self.assertEqual(code, 200, st)
        code, denied = http("GET", sbase + "/status", b["token"])
        self.assertEqual(code, 403)
        self.assertEqual(denied["code"], "APP_LOCKED_FOR_OTHER_BOT")
        self.assertIn("es", denied["message"])
        # second project gets a different port
        code, res3 = http("POST", base + "/bot/v1/projects", b["token"], {"bundle_id": B, "name": "Beta"})
        self.assertEqual(code, 200, res3)
        self.assertNotEqual(res3["project"]["sub_api"]["port"], sub)
        # functionality field
        code, f = http("POST", sbase + "/functionality", pt, {"structured": {"purpose": "demo"}, "text": "Alpha does things"})
        self.assertEqual(code, 200, f)
        code, f = http("GET", sbase + "/functionality", pt)
        self.assertEqual(f["functionality"]["text"], "Alpha does things")
        code, f = http("GET", sbase + "/functionality", b["token"])
        self.assertEqual(code, 403)
        code, f = http("POST", sbase + "/functionality", pt, {"text": "issuer_id: abc"})
        self.assertEqual(code, 400)
        # configuration never returns keys
        self.run_cli("configure", "--issuer-id", "ISSSECRET", "--key-id", "KEYSECRET", "--non-interactive")
        code, c = http("GET", sbase + "/config", pt)
        self.assertEqual(code, 200)
        self.assertTrue(c["config"]["app_store_connect"]["issuer_id_present"])
        self.assertNotIn("ISSSECRET", json.dumps(c))
        self.assertNotIn("KEYSECRET", json.dumps(c))
        # deliver through the sub API in mock mode
        pkg = make_pkg(os.path.join(self.tmp.name, "pkg"), A, "5")
        code, d = http("POST", sbase + "/deliver", pt, {"package": pkg})
        self.assertEqual(code, 200, d)
        self.assertTrue(d["ok"], d)
        # release stops the sub API and revokes the project token
        code, rel = http("POST", base + "/bot/v1/projects/%s/release" % A, pt, {"saved_state": {"step": 1}})
        self.assertEqual(code, 200, rel)
        time.sleep(0.5)
        self.assertIsNone(bot_tokens.authenticate(pt))
        rows = {r["bundle_id"]: r for r in project_api_status()}
        self.assertFalse(rows[A]["running"])
        # owner reassigns released app: new token, old revoked
        new = self.assign(A, "beta")
        self.assertNotEqual(new["token"], pt)
        self.assertTrue(new["project_api"]["started"])

    def test_functionality_module_rejects_secrets(self):
        project_docs.write(A, {"text": "hello", "structured": {"modules": ["m"]}})
        self.assertEqual(project_docs.read(A)["text"], "hello")
        with self.assertRaises(Exception):
            project_docs.write(A, {"text": "BEGIN PRIVATE KEY"})
        self.assertEqual(self.mode(project_docs.functionality_path(A)), 0o600)


def project_api_status():
    from threskor import project_api
    return project_api.status()


class TestSettingsContractAndAppStore(Base):
    def test_settings_page_and_actions_are_protected(self):
        server = monitor.make_server("127.0.0.1", 0, "en", allow_setup=True)
        port = server.server_address[1]
        th = threading.Thread(target=server.serve_forever, daemon=True)
        th.start()
        try:
            base = "http://127.0.0.1:%d" % port
            with urllib.request.urlopen(base + "/settings", timeout=10) as r:
                page = r.read().decode()
            self.assertIn("Threskor settings", page)
            csrf = server.csrf_token
            code, st = http("GET", base + "/api/settings")
            self.assertEqual(code, 200)
            for key in ("app_store_connect", "apps", "general", "license", "language", "catalog", "assignments",
                        "tokens", "real_upload"):
                self.assertIn(key, st)
            self.assertEqual(len(st["catalog"]["providers"]), 8)
            self.assertTrue(st["real_upload"]["authorized"])
            code, _ = http("POST", base + "/api/settings/save", body={"language": "es"})
            self.assertEqual(code, 403)
            h = {"X-Threskor-Token": csrf}
            code, out = http("POST", base + "/api/settings/save", body={
                "language": "es", "app_store_connect": {"issuer_id": "ISSSECRET", "key_id": "KID"},
                "general": {"poll_seconds": 12, "inbox_workers": 3}, "license": {"offering_mode": "own_use"}}, headers=h)
            self.assertEqual(code, 200, out)
            cfg = json.load(open(os.path.join(self.home, "config.json")))
            self.assertEqual(cfg["language"], "es")
            self.assertEqual(cfg["poll_seconds"], 12)
            self.assertEqual(cfg["schema"], 4)
            code, st = http("GET", base + "/api/settings")
            self.assertNotIn("ISSSECRET", json.dumps(st))
            self.assertTrue(st["app_store_connect"]["issuer_id_present"])
            code, out = http("POST", base + "/api/settings/app-save", body={
                "bundle_id": A, "name": "Alpha", "xcode": {"scheme": "Alpha", "team_id": "TEAM"}}, headers=h)
            self.assertEqual(code, 200, out)
            cfg = json.load(open(os.path.join(self.home, "config.json")))
            self.assertEqual(config_mod.find_app(cfg, A)["xcode"]["scheme"], "Alpha")
            self.run_cli("apps", "add", A, "--name", "Alpha 2")
            cfg = json.load(open(os.path.join(self.home, "config.json")))
            self.assertEqual(config_mod.find_app(cfg, A)["xcode"]["scheme"], "Alpha")
            code, out = http("POST", base + "/api/settings/storage-save", body={"bundle_id": A, "mode": "mac"}, headers=h)
            self.assertEqual(code, 200, out)
            code, out = http("POST", base + "/api/settings/token-create", body={"bot": "alpha"}, headers=h)
            self.assertEqual(code, 200, out)
            self.assertTrue(out["token"]["token"].startswith("thk_"))
            code, st = http("GET", base + "/api/settings")
            self.assertNotIn(out["token"]["token"], json.dumps(st))
            code, out2 = http("POST", base + "/api/settings/token-revoke", body={"id": out["token"]["id"]}, headers=h)
            self.assertEqual(out2["revoked"]["state"], "revoked")
            code, out = http("POST", base + "/api/settings/assign", body={"bundle_id": A, "bot": "alpha"}, headers=h)
            self.assertEqual(code, 200, out)
            code, out = http("POST", base + "/api/settings/release", body={"bundle_id": A}, headers=h)
            self.assertEqual(code, 200, out)
            code, out = http("POST", base + "/api/settings/real-upload", body={"authorized": False}, headers=h)
            self.assertEqual(code, 200, out)
            pkg = make_pkg(os.path.join(self.tmp.name, "pkg"), A, "3")
            r = self.run_cli("deliver", pkg, expect=5)
            self.assertIn("switched off", r.stderr)
            self.run_cli("deliver", pkg, "--mock")
            code, out = http("POST", base + "/api/settings/diagnostics", body={}, headers=h)
            self.assertIn("Problems found", out["report"])
        finally:
            server.shutdown()
            server.server_close()

    def test_settings_unavailable_without_allow_setup(self):
        server = monitor.make_server("127.0.0.1", 0, "en", allow_setup=False)
        port = server.server_address[1]
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            code, _ = http("GET", "http://127.0.0.1:%d/settings" % port)
            self.assertEqual(code, 404)
        finally:
            server.shutdown()
            server.server_close()

    def test_contract_13_and_schema_migration(self):
        info = contract.contract_info()
        self.assertEqual(info["contract_version"], "1.3")
        self.assertIn("1.2", info["supported_contract_versions"])
        self.assertEqual(info["exit_codes"]["assignment_rejected"], 10)
        path = os.path.join(self.home, "config.json")
        json.dump({"canary_group": "Canary", "apps": [{"bundle_id": A}]}, open(path, "w"))
        self.run_cli("migrate")
        cfg = json.load(open(path))
        self.assertEqual(cfg["schema"], 4)
        self.assertEqual(cfg["language"], "en")
        self.assertTrue(cfg["real_upload_authorized"])
        self.assertEqual(cfg["apps"][0]["bundle_id"], A)
        self.assertTrue([n for n in os.listdir(self.home) if n.startswith("config.json.backup.")])

    def test_appstore_prepare_never_submits(self):
        pkg = make_pkg(os.path.join(self.tmp.name, "pkg"), A, "1")
        self.run_cli("deliver", pkg, "--mock")
        self.run_cli("appstore-prepare", A, "1", "--mock", expect=7)
        self.run_cli("smoke", A, "1", "pass")
        self.run_cli("release", A, "1", "--mock")
        r = self.run_cli("appstore-prepare", A, "1", "--mock")
        self.assertIn("never submits", r.stdout)
        data = json.load(open(os.path.join(self.home, "appstore_prepared.json")))
        self.assertFalse(data["prepared"][0]["submitted_for_review"])
        src = os.path.join(ROOT, "src", "threskor")
        for name in os.listdir(src):
            if name.endswith(".py"):
                text = open(os.path.join(src, name)).read()
                self.assertNotIn("reviewSubmissions", text)
                self.assertNotIn("submit_for_review", text)

    def test_no_api_dedicated_to_a_named_bot(self):
        src = os.path.join(ROOT, "src", "threskor")
        self.assertFalse(os.path.exists(os.path.join(src, "access.py")))
        for name in os.listdir(src):
            self.assertNotIn("ardis", name.lower())


if __name__ == "__main__":
    unittest.main()

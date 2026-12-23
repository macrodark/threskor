"""Tests for several applications at once, concurrent bots, the visual monitor and the
versioned contract with controlled migrations. Everything runs in test mode with the local mock
backend. No network outside this computer is used."""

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
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from test_threskor import make_ipa  # noqa: E402
from threskor import contract, migrations, monitor, monitor_stats, package_check, registry  # noqa: E402

CLI = os.path.join(ROOT, "bin", "threskor")
PREVIOUS = os.path.join(os.path.dirname(os.path.abspath(__file__)), "fixtures", "previous_version_0_1_0.tgz")
APPS = ("com.example.alpha", "com.example.beta", "com.example.gamma", "com.example.delta")


def make_app_package(folder, bundle, build="1", version="1.0.0", provider="grokbot"):
    os.makedirs(folder, exist_ok=True)
    make_ipa(os.path.join(folder, "Demo.ipa"), bundle=bundle, version=version, build=build)
    with open(os.path.join(folder, "package.json"), "w") as fh:
        json.dump({"provider": provider}, fh)
    package_check.write_sums(folder)
    return folder


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = os.path.join(self.tmp.name, "home")
        self.env = dict(os.environ, THRESKOR_HOME=self.home)
        self.stage = os.path.join(self.tmp.name, "stage")
        os.makedirs(self.stage)

    def tearDown(self):
        self.tmp.cleanup()

    def run_cli(self, *args, expect=0, cli=CLI, env=None):
        r = subprocess.run([sys.executable, cli, *args], env=env or self.env, capture_output=True, text=True, timeout=180)
        if expect is not None:
            self.assertEqual(r.returncode, expect, msg=r.stdout + r.stderr)
        return r

    def inbox(self):
        d = os.path.join(self.home, "inbox")
        os.makedirs(d, exist_ok=True)
        return d

    def drop(self, name, bundle, build="1", provider="grokbot"):
        src = make_app_package(os.path.join(self.stage, name + bundle + build), bundle, build, provider=provider)
        shutil.copytree(src, os.path.join(self.inbox(), name))

    def builds(self):
        path = os.path.join(self.home, "registry.json")
        if not os.path.exists(path):
            return []
        with open(path) as fh:
            return json.load(fh)["builds"]

    def configure_apps(self, apps=APPS):
        self.run_cli("init")
        for a in apps:
            self.run_cli("apps", "add", a, "--name", a.rsplit(".", 1)[1].title())


class TestMultipleApplications(Base):
    def test_single_app_configuration_keeps_working(self):
        self.run_cli("init")
        self.run_cli("configure", "--app-id", "MOCKAPP1", "--non-interactive")
        pkg = make_app_package(os.path.join(self.stage, "demo"), "com.example.demo")
        self.run_cli("deliver", pkg, "--mock")
        self.assertEqual(self.builds()[0]["app_id"], "MOCKAPP1")

    def test_apps_list_add_remove(self):
        self.configure_apps(("com.example.alpha",))
        r = self.run_cli("apps", "list")
        self.assertIn("com.example.alpha", r.stdout)
        self.run_cli("apps", "remove", "com.example.alpha")
        self.assertNotIn("com.example.alpha", self.run_cli("apps", "list").stdout)
        self.run_cli("apps", "remove", "com.example.alpha", expect=5)

    def test_each_application_uses_its_own_app_and_groups(self):
        self.configure_apps(("com.example.alpha", "com.example.beta"))
        self.run_cli("apps", "add", "com.example.beta", "--canary-group", "Canary Beta", "--fleet-group", "Fleet Beta")
        for a in ("alpha", "beta"):
            self.drop(a, "com.example." + a)
        self.run_cli("inbox", "--mock")
        self.run_cli("inbox", "--approve", "--mock")
        by = {b["bundle_id"]: b for b in self.builds()}
        self.assertEqual(by["com.example.alpha"]["app_id"], "MOCKAPP_ALPHA")
        self.assertEqual(by["com.example.beta"]["app_id"], "MOCKAPP_BETA")
        self.run_cli("smoke", "com.example.beta", "1", "pass")
        r = self.run_cli("release", "com.example.beta", "1", "--mock")
        self.assertIn("Fleet Beta", r.stdout)
        with open(os.path.join(self.home, "mock_apple.json")) as fh:
            groups = json.load(fh)["groups"]
        self.assertEqual(groups["G_FLEET_BETA2"]["builds"], ["MOCKBUILD_MOCKAPP_BETA_1"])
        self.assertEqual(groups["G_FLEET"]["builds"], [])

    def test_one_application_failing_does_not_stop_the_others(self):
        self.configure_apps(("com.example.alpha", "com.example.beta"))
        self.drop("a", "com.example.alpha")
        self.drop("b", "com.example.beta")
        self.drop("g", "com.example.gamma")
        os.makedirs(os.path.join(self.inbox(), "broken"))
        self.run_cli("inbox", "--mock", "--workers", "4")
        r = self.run_cli("inbox", "--approve", "--mock", "--workers", "4", expect=8)
        self.assertIn("Inbox processed: 4 package(s), 2 failed.", r.stdout)
        states = {b["bundle_id"]: b["state"] for b in self.builds()}
        self.assertEqual(states, {"com.example.alpha": "canary", "com.example.beta": "canary"})
        self.assertEqual(sorted(os.listdir(os.path.join(self.home, "done"))), ["a", "b"])
        self.assertEqual(sorted(os.listdir(os.path.join(self.home, "failed"))), ["broken", "g"])

    def test_status_filters_one_application(self):
        self.configure_apps(("com.example.alpha", "com.example.beta"))
        self.drop("a", "com.example.alpha")
        self.drop("b", "com.example.beta")
        self.run_cli("inbox", "--mock")
        self.run_cli("inbox", "--approve", "--mock")
        r = self.run_cli("status", "--bundle-id", "com.example.beta")
        self.assertIn("com.example.beta", r.stdout)
        self.assertNotIn("com.example.alpha", r.stdout)

    def test_rollback_uses_the_groups_of_its_own_application(self):
        self.configure_apps(("com.example.beta",))
        self.run_cli("apps", "add", "com.example.beta", "--canary-group", "Canary Beta", "--fleet-group", "Fleet Beta")
        self.drop("b1", "com.example.beta", "1")
        self.run_cli("inbox", "--mock")
        self.run_cli("inbox", "--approve", "--mock")
        self.run_cli("smoke", "com.example.beta", "1", "pass")
        self.run_cli("release", "com.example.beta", "1", "--mock")
        self.drop("b2", "com.example.beta", "2")
        self.run_cli("inbox", "--mock")
        self.run_cli("inbox", "--approve", "--mock")
        self.run_cli("smoke", "com.example.beta", "2", "fail")
        r = self.run_cli("rollback", "com.example.beta", "2", "--mock")
        self.assertIn("previous stable build 1 distributed again to Fleet Beta", r.stdout)


class TestConcurrentBots(Base):
    def test_parallel_processes_lose_no_registry_updates(self):
        self.run_cli("init")
        code = (
            "import sys; sys.path.insert(0, %r)\n"
            "from threskor import registry\n"
            "w = sys.argv[1]\n"
            "for i in range(15):\n"
            "    registry.add({'bundle_id': 'com.example.app' + w, 'build': str(i), 'state': 'verified'})\n"
            "    registry.update('com.example.app' + w, str(i), 'uploaded')\n"
        ) % os.path.join(ROOT, "src")
        procs = [subprocess.Popen([sys.executable, "-c", code, str(w)], env=self.env) for w in range(6)]
        for p in procs:
            self.assertEqual(p.wait(timeout=180), 0)
        builds = self.builds()
        self.assertEqual(len(builds), 90)
        self.assertTrue(all(b["state"] == "uploaded" and len(b["history"]) == 2 for b in builds))

    def test_parallel_threads_lose_no_registry_updates(self):
        os.environ["THRESKOR_HOME"] = self.home
        try:
            def work(w):
                for i in range(20):
                    registry.add({"bundle_id": "com.example.t%d" % w, "build": str(i), "state": "verified"})
            threads = [threading.Thread(target=work, args=(w,)) for w in range(8)]
            for t in threads:
                t.start()
            for t in threads:
                t.join()
            self.assertEqual(len(self.builds()), 160)
        finally:
            os.environ.pop("THRESKOR_HOME", None)

    def test_parallel_processes_lose_no_configuration_changes(self):
        self.run_cli("init")
        procs = [subprocess.Popen([sys.executable, CLI, "apps", "add", "com.example.p%d" % i], env=self.env,
                                  stdout=subprocess.DEVNULL) for i in range(8)]
        for p in procs:
            self.assertEqual(p.wait(timeout=120), 0)
        with open(os.path.join(self.home, "config.json")) as fh:
            apps = {a["bundle_id"] for a in json.load(fh)["apps"]}
        self.assertEqual(apps, {"com.example.p%d" % i for i in range(8)})

    def test_several_bots_run_the_inbox_at_the_same_time(self):
        self.configure_apps()
        for a in APPS:
            for build in ("1", "2"):
                self.drop("%s.%s" % (a.rsplit(".", 1)[1], build), a, build, provider="claude")
        procs = [subprocess.Popen([sys.executable, CLI, "inbox", "--mock", "--workers", "3"], env=self.env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True) for _ in range(3)]
        for p in procs:
            out, err = p.communicate(timeout=300)
            self.assertEqual(p.returncode, 0, msg=out + err)
        # The packages carry no bot identity, so they wait for the owner, who approves them.
        self.run_cli("inbox", "--approve", "--mock", "--workers", "3")
        builds = self.builds()
        keys = sorted((b["bundle_id"], b["build"]) for b in builds)
        self.assertEqual(len(keys), 8)
        self.assertEqual(len(set(keys)), 8)
        self.assertTrue(all(b["state"] == "canary" for b in builds))
        self.assertEqual(len(os.listdir(self.inbox())), 0)
        self.assertEqual(len(os.listdir(os.path.join(self.home, "done"))), 8)
        with open(os.path.join(self.home, "mock_apple.json")) as fh:
            self.assertEqual(len(json.load(fh)["uploads"]), 8)

    def test_same_build_started_twice_at_once_is_recorded_once(self):
        self.run_cli("init")
        pkg = make_app_package(os.path.join(self.stage, "demo"), "com.example.demo")
        procs = [subprocess.Popen([sys.executable, CLI, "deliver", pkg, "--mock"], env=self.env,
                                  stdout=subprocess.PIPE, stderr=subprocess.PIPE) for _ in range(3)]
        codes = [p.wait(timeout=120) for p in procs]
        self.assertEqual(codes.count(0), 1, codes)
        self.assertEqual(len(self.builds()), 1)

    def test_worker_count_is_configurable_and_validated(self):
        self.configure_apps(("com.example.alpha",))
        self.run_cli("configure", "--inbox-workers", "2", "--non-interactive")
        with open(os.path.join(self.home, "config.json")) as fh:
            self.assertEqual(json.load(fh)["inbox_workers"], 2)
        self.run_cli("configure", "--inbox-workers", "0", "--non-interactive", expect=5)
        self.drop("a", "com.example.alpha")
        self.run_cli("inbox", "--mock", "--workers", "1")
        r = self.run_cli("inbox", "--approve", "--mock", "--workers", "1")
        self.assertIn("workers used: 1", r.stdout)


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class TestMonitor(Base):
    def start(self, lang=None):
        port = free_port()
        args = [sys.executable, CLI, "monitor", "--port", str(port)] + (["--lang", lang] if lang else [])
        proc = subprocess.Popen(args, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.addCleanup(self.stop, proc)
        for _ in range(100):
            try:
                urllib.request.urlopen("http://127.0.0.1:%d/api/overview" % port, timeout=1).read()
                return proc, port
            except (urllib.error.URLError, ConnectionError):
                time.sleep(0.1)
        self.fail("monitor did not start")

    def stop(self, proc):
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait(timeout=10)
        for stream in (proc.stdout, proc.stderr):
            if stream:
                stream.close()

    def get(self, port, path):
        with urllib.request.urlopen("http://127.0.0.1:%d%s" % (port, path), timeout=5) as r:
            return r.status, r.headers.get("Content-Type"), r.read()

    def seed(self):
        self.configure_apps(("com.example.alpha", "com.example.beta"))
        self.drop("a1", "com.example.alpha", "1", provider="claude")
        self.drop("b1", "com.example.beta", "1", provider="gemini")
        self.run_cli("inbox", "--mock", "--workers", "2")
        self.run_cli("inbox", "--approve", "--mock", "--workers", "2")
        self.run_cli("smoke", "com.example.alpha", "1", "pass")
        self.run_cli("release", "com.example.alpha", "1", "--mock")
        self.run_cli("smoke", "com.example.beta", "1", "fail")
        self.run_cli("rollback", "com.example.beta", "1", "--mock")

    def test_overview_shows_every_application_in_real_time(self):
        self.seed()
        proc, port = self.start()
        status, ctype, body = self.get(port, "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", ctype)
        page = body.decode("utf-8")
        for needle in ("Threskor monitor", "/logo.jpg", "/api/overview", "setInterval(refresh, 2000)", "data-app"):
            self.assertIn(needle, page)
        self.assertEqual(self.get(port, "/logo.jpg")[1], "image/jpeg")
        data = json.loads(self.get(port, "/api/overview")[2])
        apps = {a["bundle_id"]: a for a in data["applications"]}
        self.assertEqual(set(apps), {"com.example.alpha", "com.example.beta"})
        self.assertEqual(apps["com.example.alpha"]["current_state"], "fleet")
        self.assertEqual(apps["com.example.alpha"]["releases"], 1)
        self.assertEqual(apps["com.example.beta"]["rollbacks"], 1)
        self.assertEqual(apps["com.example.beta"]["failures"], 1)
        self.assertEqual(data["totals"]["applications"], 2)
        # Real time: a new build appears without restarting the monitor.
        self.drop("a2", "com.example.alpha", "2")
        self.run_cli("inbox", "--mock")
        self.run_cli("inbox", "--approve", "--mock")
        data = json.loads(self.get(port, "/api/overview")[2])
        apps = {a["bundle_id"]: a for a in data["applications"]}
        self.assertEqual(apps["com.example.alpha"]["builds"], 2)

    def test_detail_has_full_analytics_of_one_application(self):
        self.seed()
        proc, port = self.start()
        d = json.loads(self.get(port, "/api/app?bundle_id=com.example.beta")[2])
        s = d["summary"]
        self.assertEqual(s["deliveries"], 1)
        self.assertEqual(s["canary_failed"], 1)
        self.assertEqual(s["rollbacks"], 1)
        self.assertEqual(s["states"]["rolled_back"], 1)
        self.assertIn("gemini", s["providers"])
        self.assertEqual(s["modes"], ["mock"])
        b = d["builds"][0]
        self.assertEqual(len(b["ipa_sha256"]), 64)
        self.assertEqual([h["state"] for h in b["history"]],
                         ["verified", "uploaded", "processing", "processed", "canary", "canary_failed",
                          "expired", "rolled_back"])
        self.assertTrue(all(h["at"] for h in b["history"]))
        self.assertEqual(len(d["activity_over_time"]), 14)
        self.assertEqual(d["inbox_activity"][0]["provider"], "gemini")
        self.assertEqual(d["settings"]["app_id"], "MOCKAPP_BETA")
        self.assertIn("rolled_back", d["transitions"])
        with self.assertRaises(urllib.error.HTTPError) as cm:
            self.get(port, "/api/app?bundle_id=com.example.unknown")
        with cm.exception as err:
            self.assertEqual(err.code, 404)

    def test_monitor_is_read_only_local_and_translated(self):
        self.seed()
        proc, port = self.start(lang="es")
        page = self.get(port, "/")[2].decode("utf-8")
        self.assertIn("Monitor de Threskor", page)
        req = urllib.request.Request("http://127.0.0.1:%d/api/overview" % port, method="POST")
        with self.assertRaises(urllib.error.HTTPError) as cm:
            urllib.request.urlopen(req, timeout=5)
        with cm.exception as err:
            self.assertEqual(err.code, 405)
        with self.assertRaises(ValueError):
            monitor.make_server("0.0.0.0", 0)
        r = self.run_cli("monitor", "--host", "0.0.0.0", expect=5)
        self.assertIn("only on this computer", r.stderr)
        before = sorted(os.listdir(self.home))
        self.get(port, "/api/overview")
        self.assertEqual(sorted(os.listdir(self.home)), before)

    def test_detail_of_one_broken_application_does_not_hide_others(self):
        self.seed()
        os.environ["THRESKOR_HOME"] = self.home
        try:
            with open(os.path.join(self.home, "registry.json")) as fh:
                data = json.load(fh)
            data["builds"].append({"bundle_id": "com.example.odd", "build": "1", "history": "broken"})
            with open(os.path.join(self.home, "registry.json"), "w") as fh:
                json.dump(data, fh)
            ids = {a["bundle_id"] for a in monitor_stats.overview()["applications"]}
            self.assertTrue({"com.example.alpha", "com.example.beta", "com.example.odd"} <= ids)
        finally:
            os.environ.pop("THRESKOR_HOME", None)


class TestContractAndMigrations(Base):
    def extract_previous(self):
        dest = os.path.join(self.tmp.name, "previous")
        with tarfile.open(PREVIOUS) as tf:
            tf.extractall(dest, filter="data")
        return os.path.join(dest, "bin", "threskor")

    def old_env(self):
        return dict(self.env)

    def test_contract_is_versioned_and_supports_previous_contract(self):
        info = contract.ThreskorContract(self.home).info()
        self.assertEqual(info["contract_version"], "1.3")
        self.assertIn("1.0", info["supported_contract_versions"])
        self.assertIn("1.1", info["supported_contract_versions"])
        self.assertTrue(contract.supports("1.0"))
        self.assertFalse(contract.supports("2.0"))
        r = self.run_cli("contract", "--json")
        self.assertEqual(json.loads(r.stdout)["contract_version"], "1.3")

    def test_update_keeps_pending_work_and_previous_contract_callers_working(self):
        old_cli = self.extract_previous()
        # Previous version installed and used: one build in canary, one released, packages waiting.
        self.run_cli("init", cli=old_cli)
        self.run_cli("configure", "--app-id", "MOCKAPP1", "--non-interactive", cli=old_cli)
        p1 = make_app_package(os.path.join(self.stage, "d1"), "com.example.demo", "1")
        self.run_cli("deliver", p1, "--mock", cli=old_cli)
        p2 = make_app_package(os.path.join(self.stage, "d2"), "com.example.demo", "2")
        self.run_cli("deliver", p2, "--mock", cli=old_cli)
        self.run_cli("smoke", "com.example.demo", "2", "pass", cli=old_cli)
        self.run_cli("release", "com.example.demo", "2", "--mock", cli=old_cli)
        pending = make_app_package(os.path.join(self.stage, "d3"), "com.example.demo", "3")
        shutil.copytree(pending, os.path.join(self.inbox(), "grokbot.pending3"))
        partial = os.path.join(self.inbox(), "later.partial")
        os.makedirs(partial)
        # A package left in processing by an interrupted run of the previous version.
        interrupted = make_app_package(os.path.join(self.stage, "d4"), "com.example.demo", "4")
        os.makedirs(os.path.join(self.home, "processing"), exist_ok=True)
        shutil.copytree(interrupted, os.path.join(self.home, "processing", "claude.interrupted4"))
        with open(os.path.join(self.home, "config.json")) as fh:
            old_cfg = json.load(fh)
        self.assertNotIn("schema", old_cfg)
        before = {(b["build"], b["state"]) for b in self.builds()}

        # The update: the new program runs its controlled migration.
        r = self.run_cli("migrate")
        self.assertIn("registry.json: current", r.stdout)
        r = self.run_cli("migrate", "--status")
        self.assertIn("Registry schema: 2", r.stdout)
        with open(os.path.join(self.home, "config.json")) as fh:
            new_cfg = json.load(fh)
        self.assertEqual(new_cfg["schema"], migrations.CONFIG_SCHEMA)
        self.assertEqual(new_cfg["app_id"], "MOCKAPP1")
        for k, v in old_cfg.items():
            self.assertEqual(new_cfg[k], v)
        self.assertEqual({(b["build"], b["state"]) for b in self.builds()}, before)
        self.assertTrue(any(n.startswith("config.json.backup.") for n in os.listdir(self.home)))
        self.assertTrue(any(n.startswith("registry.json.backup.") for n in os.listdir(self.home)))
        self.assertTrue(os.path.isdir(os.path.join(self.inbox(), "grokbot.pending3")))
        self.assertTrue(os.path.isdir(partial))
        self.assertTrue(os.path.isdir(os.path.join(self.inbox(), "claude.interrupted4")))

        # Pending work continues: the canary build of the previous version finishes its cycle.
        self.run_cli("smoke", "com.example.demo", "1", "fail")
        self.run_cli("rollback", "com.example.demo", "1", "--mock")
        # Pending inbox packages of the previous contract are processed.
        self.run_cli("inbox", "--mock")
        self.run_cli("inbox", "--approve", "--mock")
        states = {b["build"]: b["state"] for b in self.builds()}
        self.assertEqual(states["1"], "rolled_back")
        self.assertEqual(states["2"], "fleet")
        self.assertEqual(states["3"], "canary")
        self.assertEqual(states["4"], "canary")
        self.assertTrue(os.path.isdir(partial))
        # Running the migration again changes nothing.
        r = self.run_cli("migrate")
        self.assertIn("registry.json: current", r.stdout)

    def test_dependent_application_using_contract_layer_keeps_working(self):
        old_cli = self.extract_previous()
        self.run_cli("init", cli=old_cli)
        api = contract.ThreskorContract(self.home, mock=True)
        pkg = make_app_package(os.path.join(self.stage, "a1"), "com.example.alpha", "1")
        self.assertEqual(api.register_app("com.example.alpha", name="Alpha")["exit_code"], 0)
        self.assertEqual(api.deliver(pkg)["exit_code"], 0)
        self.assertEqual(api.record_smoke("com.example.alpha", "1", "pass")["exit_code"], 0)
        self.assertEqual(api.release("com.example.alpha", "1")["exit_code"], 0)
        self.assertEqual(api.status("com.example.alpha")[0]["state"], "fleet")
        self.assertEqual(api.overview()["totals"]["applications"], 1)
        from threskor.bot_link.adapter_api import BotProviderAdapter
        self.assertIs(api.adapter_base(), BotProviderAdapter)

    def test_newer_schema_is_left_untouched(self):
        self.run_cli("init")
        path = os.path.join(self.home, "registry.json")
        with open(path, "w") as fh:
            json.dump({"schema": 99, "builds": [{"bundle_id": "com.example.demo", "build": "1"}]}, fh)
        with open(path) as fh:
            before = fh.read()
        r = self.run_cli("migrate")
        self.assertIn("newer schema 99, left untouched", r.stdout)
        with open(path) as fh:
            self.assertEqual(fh.read(), before)

    def test_active_inbox_run_is_not_disturbed_by_recovery(self):
        self.run_cli("init")
        os.environ["THRESKOR_HOME"] = self.home
        try:
            from threskor import filelock
            work = os.path.join(self.home, "processing", "busy")
            os.makedirs(work)
            with filelock.locked(migrations.processing_lock_path()):
                out = migrations.recover_processing()
            self.assertIn("active", out["status"])
            self.assertTrue(os.path.isdir(work))
            migrations.recover_processing()
            self.assertTrue(os.path.isdir(os.path.join(self.inbox(), "busy")))
        finally:
            os.environ.pop("THRESKOR_HOME", None)

    def test_unreadable_registry_is_left_untouched(self):
        self.run_cli("init")
        path = os.path.join(self.home, "registry.json")
        with open(path, "w") as fh:
            fh.write("{not json")
        self.run_cli("migrate")
        with open(path) as fh:
            self.assertEqual(fh.read(), "{not json")


if __name__ == "__main__":
    unittest.main()

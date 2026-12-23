"""Tests for the local bot connection layer. No network is used."""

import json
import os
import plistlib
import subprocess
import sys
import tempfile
import zipfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "src"))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from threskor import package_check  # noqa: E402
from threskor import bot_link  # noqa: E402
from threskor.bot_link import providers  # noqa: E402
from threskor.bot_link.adapter_api import BotProviderAdapter  # noqa: E402

CLI = os.path.join(ROOT, "bin", "threskor")


def make_ipa(path, bundle="com.example.demo", version="1.0.0", build="1"):
    info = {
        "CFBundleIdentifier": bundle,
        "CFBundleShortVersionString": version,
        "CFBundleVersion": build,
        "CFBundleExecutable": "Demo",
        "CFBundlePackageType": "APPL",
    }
    if sys.platform == "darwin" and package_check.find_codesign():
        import shutil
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


def make_package(folder, build="1", version="1.0.0"):
    os.makedirs(folder, exist_ok=True)
    make_ipa(os.path.join(folder, "Demo.ipa"), version=version, build=build)
    with open(os.path.join(folder, "package.json"), "w") as fh:
        json.dump({"notes": "sample"}, fh)
    package_check.write_sums(folder)
    return folder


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


def set_provider(folder, provider, manifest="package.json"):
    path = os.path.join(folder, manifest)
    data = {}
    if os.path.exists(path):
        with open(path) as fh:
            data = json.load(fh)
    data["provider"] = provider
    with open(path, "w") as fh:
        json.dump(data, fh)
    package_check.write_sums(folder)
    return folder


def order_from_output(text):
    return [line.split(": ", 1)[1] for line in text.splitlines() if line.startswith("Inbox package: ")]


class BrokenAdapter(BotProviderAdapter):
    provider_id = "broken"

    def prepare(self, folder):
        raise RuntimeError("adapter crashed")


class TestBotLinkUnit(unittest.TestCase):
    def test_grokbot_is_default_and_first(self):
        link = bot_link.BotLink()
        self.assertEqual(link.problems, [])
        self.assertEqual(bot_link.DEFAULT_PROVIDER, "grokbot")
        grok = link.by_id["grokbot"]
        for other in link.adapters:
            if other is not grok:
                self.assertGreater(other.priority, grok.priority)

    def test_other_provider_cannot_take_first_priority(self):
        from threskor.bot_link.claude_adapter import ClaudeAdapter
        original = ClaudeAdapter.priority
        ClaudeAdapter.priority = -5
        try:
            link = bot_link.BotLink(modules=[("grokbot_adapter", "GrokBotAdapter"), ("claude_adapter", "ClaudeAdapter")])
        finally:
            ClaudeAdapter.priority = original
        self.assertGreater(link.by_id["claude"].priority, link.by_id["grokbot"].priority)
        adapters, _ = providers.load_adapters([("claude_adapter", "ClaudeAdapter")])
        claude = [a for a in adapters if a.provider_id == "claude"][0]
        self.assertGreater(claude.priority, 0)

    def test_broken_module_does_not_stop_loading(self):
        adapters, problems = providers.load_adapters([
            ("grokbot_adapter", "GrokBotAdapter"),
            ("module_that_does_not_exist", "Nope"),
            ("gemini_adapter", "GeminiAdapter"),
        ])
        ids = sorted(a.provider_id for a in adapters)
        self.assertEqual(ids, ["gemini", "grokbot"])
        self.assertEqual(len(problems), 1)

    def test_missing_default_module_uses_fallback(self):
        adapters, problems = providers.load_adapters([("claude_adapter", "ClaudeAdapter")])
        ids = sorted(a.provider_id for a in adapters)
        self.assertEqual(ids, ["claude", "grokbot"])
        self.assertTrue(problems)

    def test_layer_uses_no_network_modules(self):
        import ast
        folder = os.path.join(ROOT, "src", "threskor", "bot_link")
        banned = {"socket", "urllib", "http", "ssl", "subprocess", "asyncio"}
        for f in os.listdir(folder):
            if f.endswith(".py"):
                with open(os.path.join(folder, f)) as fh:
                    tree = ast.parse(fh.read())
                for node in ast.walk(tree):
                    names = []
                    if isinstance(node, ast.Import):
                        names = [a.name.split(".")[0] for a in node.names]
                    elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                        names = [node.module.split(".")[0]]
                    for n in names:
                        self.assertNotIn(n, banned, msg=f)


class TestBotLinkInbox(Base):
    def inbox(self):
        self.run_cli("init")
        return os.path.join(self.home, "inbox")

    def test_packages_without_provider_keep_current_behavior(self):
        inbox = self.inbox()
        make_package(os.path.join(inbox, "a-one"), build="21")
        make_package(os.path.join(inbox, "b-two"), build="22")
        self.run_cli("inbox", "--mock")
        r = self.run_cli("inbox", "--approve", "--mock")
        self.assertEqual(order_from_output(r.stdout), ["a-one", "b-two"])
        self.assertIn("2 package(s), 0 failed", r.stdout)
        self.assertTrue(os.path.isdir(os.path.join(self.home, "done", "a-one")))
        plan = bot_link.plan_inbox(os.path.join(self.home, "done"), ["a-one", "b-two"])
        self.assertEqual([p["provider"] for p in plan], ["grokbot", "grokbot"])
        self.assertEqual([p["source"] for p in plan], ["default", "default"])

    def test_grokbot_packages_go_first(self):
        inbox = self.inbox()
        set_provider(make_package(os.path.join(inbox, "a-gemini"), build="31"), "gemini")
        set_provider(make_package(os.path.join(inbox, "b-claude"), build="32"), "claude")
        make_package(os.path.join(inbox, "c-plain"), build="33")
        set_provider(make_package(os.path.join(inbox, "d-grok"), build="34"), "GrokBot")
        make_package(os.path.join(inbox, "openai.e-build"), build="35")
        self.run_cli("inbox", "--mock")
        r = self.run_cli("inbox", "--approve", "--mock")
        self.assertEqual(order_from_output(r.stdout), ["c-plain", "d-grok", "a-gemini", "b-claude", "openai.e-build"])
        self.assertIn("5 package(s), 0 failed", r.stdout)

    def test_provider_in_bot_json_is_read(self):
        inbox = self.inbox()
        folder = make_package(os.path.join(inbox, "x"), build="36")
        with open(os.path.join(folder, "bot.json"), "w") as fh:
            json.dump({"provider": "gemini"}, fh)
        plan = bot_link.plan_inbox(inbox, ["x"])
        self.assertEqual(plan[0]["provider"], "gemini")
        self.assertEqual(plan[0]["source"], "bot.json")

    def test_unknown_provider_fails_alone(self):
        inbox = self.inbox()
        make_package(os.path.join(inbox, "a-good"), build="41")
        set_provider(make_package(os.path.join(inbox, "b-unknown"), build="42"), "someone-else")
        make_package(os.path.join(inbox, "c-good"), build="43")
        self.run_cli("inbox", "--mock")
        r = self.run_cli("inbox", "--approve", "--mock", expect=8)
        self.assertIn("unknown bot provider", r.stdout)
        self.assertIn("3 package(s), 1 failed", r.stdout)
        self.assertTrue(os.path.isdir(os.path.join(self.home, "failed", "b-unknown")))
        self.assertTrue(os.path.isdir(os.path.join(self.home, "done", "a-good")))
        self.assertTrue(os.path.isdir(os.path.join(self.home, "done", "c-good")))
        r = self.run_cli("status")
        self.assertNotIn("build 42", r.stdout)
        self.assertIn("build 41  state canary", r.stdout)
        self.assertIn("build 43  state canary", r.stdout)

    def test_failing_adapter_is_isolated(self):
        inbox = self.inbox()
        make_package(os.path.join(inbox, "a-grok"), build="51")
        set_provider(make_package(os.path.join(inbox, "b-broken"), build="52"), "broken")
        set_provider(make_package(os.path.join(inbox, "c-claude"), build="53"), "claude")
        link = bot_link.BotLink()
        link.by_id["broken"] = BrokenAdapter()
        link.aliases["broken"] = "broken"
        plan = link.plan(inbox, sorted(os.listdir(inbox)))
        by_name = {p["name"]: p for p in plan}
        self.assertFalse(by_name["b-broken"]["ok"])
        self.assertIn("broken adapter failed", by_name["b-broken"]["reason"])
        self.assertTrue(by_name["a-grok"]["ok"])
        self.assertTrue(by_name["c-claude"]["ok"])
        self.assertEqual([p["name"] for p in plan], ["a-grok", "c-claude", "b-broken"])

    def test_failing_adapter_through_cli_does_not_block_others(self):
        inbox = self.inbox()
        set_provider(make_package(os.path.join(inbox, "a-claude"), build="61"), "claude")
        make_package(os.path.join(inbox, "b-grok"), build="62")
        broken_module = os.path.join(ROOT, "src", "threskor", "bot_link", "zz_test_broken_adapter.py")
        with open(broken_module, "w") as fh:
            fh.write(
                "from .adapter_api import BotProviderAdapter\n\n\n"
                "class BrokenAdapter(BotProviderAdapter):\n"
                "    provider_id = \"claude\"\n\n"
                "    def prepare(self, folder):\n"
                "        raise RuntimeError(\"crash\")\n"
            )
        try:
            import subprocess
            code = (
                "import sys; sys.path.insert(0, %r)\n"
                "from threskor.bot_link import providers\n"
                "providers.ADAPTER_MODULES = (('grokbot_adapter','GrokBotAdapter'),('zz_test_broken_adapter','BrokenAdapter'),('gemini_adapter','GeminiAdapter'))\n"
                "from threskor import cli\n"
                "cli.main(['inbox','--mock']); sys.exit(cli.main(['inbox','--approve','--mock']))\n"
            ) % os.path.join(ROOT, "src")
            r = subprocess.run([sys.executable, "-c", code], env=self.env, capture_output=True, text=True)
        finally:
            os.remove(broken_module)
        self.assertEqual(r.returncode, 8, msg=r.stdout + r.stderr)
        self.assertIn("the claude adapter failed", r.stdout)
        self.assertTrue(os.path.isdir(os.path.join(self.home, "failed", "a-claude")))
        self.assertTrue(os.path.isdir(os.path.join(self.home, "done", "b-grok")))

    def test_unreadable_notes_without_provider_still_delivered(self):
        inbox = self.inbox()
        folder = make_package(os.path.join(inbox, "a-notes"), build="71")
        with open(os.path.join(folder, "package.json"), "w") as fh:
            fh.write("not json")
        package_check.write_sums(folder)
        self.run_cli("inbox", "--mock")
        r = self.run_cli("inbox", "--approve", "--mock")
        self.assertIn("1 package(s), 0 failed", r.stdout)


if __name__ == "__main__":
    unittest.main(verbosity=2)

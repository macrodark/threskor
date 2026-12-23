"""Stable public contract of Threskor for bots and applications that work on top of it.

Callers depend on this module, not on the internal modules. The contract has its own version,
separate from the program version. Inside one major contract version, every later minor version
only adds things and never removes or changes the meaning of what already exists.

Contract version 1.0: delivery packages in the local inbox, the commands and their exit codes,
the bot provider adapter interface, and the local data formats.
Contract version 1.1: adds several applications at once, concurrent inbox workers, the local
activity log, the visual monitor, and schema versions for the local data.
Contract version 1.2: adds per application storage modes (mac, server, dual), eight customer
storage providers with manual and automatic API fill, local owner only secrets storage, local
Xcode build and sign packaging, and TestFlight tester and group management.
Contract version 1.3: adds the general bot API, one sub API per project on its own loopback
port, bot tokens, assignments with the lock of one bot per application, the functionality field
of each project, the owner settings page, the owner switch for real TestFlight uploads, held
inbox packages without a bot identity, and preparation of a build for the App Store without
submitting it for review.

Compatibility window: every contract of major version 1 stays supported. A future major version 2
will keep accepting contract 1 callers for at least one further major version, and that removal
will be announced in the documentation before it happens.
"""

import os

from . import __version__, storage_catalog

CONTRACT_VERSION = "1.3"
CONTRACT_MAJOR = 1
SUPPORTED_CONTRACT_VERSIONS = ("1.0", "1.1", "1.2", "1.3")
COMPATIBILITY_WINDOW = (
    "Every contract of major version 1 stays supported. A future major version 2 will keep "
    "accepting contract 1 callers for at least one further major version."
)

EXIT_CODES = {
    "ok": 0,
    "error": 1,
    "package": 3,
    "license": 4,
    "configuration": 5,
    "apple": 6,
    "state": 7,
    "inbox_partial_failure": 8,
    "storage": 9,
    "assignment_rejected": 10,
}

PACKAGE_LAYOUT = {
    "folder": "one folder per delivery inside the inbox",
    "ipa": "exactly one .ipa file",
    "checksums": "SHA256SUMS listing the .ipa file",
    "provider": "optional provider field in package.json or bot.json, or a folder name that starts with the provider id and a dot",
    "unfinished": "a folder whose name ends with .partial is ignored until the bot renames it",
}

ADAPTER_INTERFACE = {
    "provider_id": "unique text id of the provider",
    "priority": "whole number, lower runs first",
    "aliases": "other names accepted for the provider",
    "prepare(folder)": "local check of the package folder, returns a small description",
}

DATA_FORMATS = {
    "config.json": {"schema": 4, "reads_schema": [1, 2, 3, 4]},
    "registry.json": {"schema": 2, "reads_schema": [1, 2]},
    "activity.jsonl": {"schema": 1, "reads_schema": [1]},
    "secrets.json": {"schema": 1, "permissions": "0600", "reads_schema": [1]},
    "storage_queue.json": {"schema": 1, "permissions": "0600", "reads_schema": [1]},
    "storage_status.json": {"schema": 1, "permissions": "0600", "reads_schema": [1]},
    "bot_tokens.json": {"schema": 1, "permissions": "0600", "reads_schema": [1]},
    "app_locks.json": {"schema": 1, "permissions": "0600", "reads_schema": [1]},
    "project_ports.json": {"schema": 1, "permissions": "0600", "reads_schema": [1]},
    "projects/<bundle id>/functionality.json": {"format": "1", "permissions": "0600"},
}


def contract_info() -> dict:
    from . import migrations

    return {
        "program_version": __version__,
        "contract_version": CONTRACT_VERSION,
        "supported_contract_versions": list(SUPPORTED_CONTRACT_VERSIONS),
        "compatibility_window": COMPATIBILITY_WINDOW,
        "exit_codes": dict(EXIT_CODES),
        "package_layout": dict(PACKAGE_LAYOUT),
        "adapter_interface": dict(ADAPTER_INTERFACE),
        "data_formats": {k: dict(v) for k, v in DATA_FORMATS.items()},
        "storage_modes": list(storage_catalog.STORAGE_MODES),
        "storage_providers": list(storage_catalog.PROVIDERS),
        "local_data": migrations.status(),
    }


def supports(version: str) -> bool:
    try:
        major = int(str(version).split(".")[0])
    except (TypeError, ValueError):
        return False
    return major == CONTRACT_MAJOR


class ThreskorContract:
    """Abstraction layer. A bot or an application uses these methods and never the internals."""

    contract_version = CONTRACT_VERSION

    def __init__(self, home: str | None = None, mock: bool = True):
        if home:
            os.environ["THRESKOR_HOME"] = os.path.abspath(os.path.expanduser(home))
        self.mock = bool(mock)

    def _run(self, *argv) -> dict:
        import contextlib
        import io

        from . import cli

        out, err = io.StringIO(), io.StringIO()
        args = list(argv)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = cli.main(args)
            except SystemExit as exc:
                code = int(exc.code or 0)
        return {"exit_code": int(code), "output": out.getvalue(), "error": err.getvalue()}

    def _mock_flag(self):
        return ["--mock"] if self.mock else []

    def info(self) -> dict:
        return contract_info()

    def migrate(self) -> dict:
        from . import migrations

        return migrations.migrate_all()

    def register_app(self, bundle_id: str, app_id: str = "", name: str = "", canary_group: str = "",
                     fleet_group: str = "", platform: str = "") -> dict:
        args = ["apps", "add", bundle_id]
        for flag, value in (("--app-id", app_id), ("--name", name), ("--canary-group", canary_group),
                            ("--fleet-group", fleet_group), ("--platform", platform)):
            if value:
                args += [flag, value]
        return self._run(*args)

    def list_apps(self) -> list:
        from . import config as config_mod

        return config_mod.apps(config_mod.load())

    def set_storage(self, bundle_id: str, mode: str, provider: str = "", fields: dict | None = None,
                    secrets: dict | None = None) -> dict:
        from . import storage_sync

        return storage_sync.configure_app_storage(bundle_id, mode, provider=provider, fields=fields, secrets=secrets)

    def autofill_storage(self, bundle_id: str, apply: bool = True, allow_loopback: bool = False) -> dict:
        from . import storage_sync

        return storage_sync.autofill_app_storage(bundle_id, apply=apply, allow_loopback=allow_loopback)

    def storage_status(self, bundle_id: str | None = None) -> dict:
        from . import storage_sync

        if bundle_id:
            return storage_sync.safe_app_storage(bundle_id)
        return storage_sync.all_apps_storage()

    def deliver(self, package: str) -> dict:
        return self._run("deliver", package, *self._mock_flag())

    def process_inbox(self, workers: int | None = None) -> dict:
        args = ["inbox", *self._mock_flag()]
        if workers is not None:
            args += ["--workers", str(int(workers))]
        return self._run(*args)

    def record_smoke(self, bundle_id: str, build: str, result: str) -> dict:
        return self._run("smoke", bundle_id, str(build), result)

    def release(self, bundle_id: str, build: str) -> dict:
        return self._run("release", bundle_id, str(build), *self._mock_flag())

    def rollback(self, bundle_id: str, build: str) -> dict:
        return self._run("rollback", bundle_id, str(build), *self._mock_flag())

    def status(self, bundle_id: str | None = None) -> list:
        from . import registry

        builds = registry.load()["builds"]
        if bundle_id:
            builds = [b for b in builds if b.get("bundle_id") == bundle_id]
        return builds

    def overview(self) -> dict:
        from . import monitor_stats

        return monitor_stats.overview()

    def app_detail(self, bundle_id: str) -> dict | None:
        from . import monitor_stats

        return monitor_stats.detail(bundle_id)

    def adapter_base(self):
        from .bot_link.adapter_api import BotProviderAdapter

        return BotProviderAdapter

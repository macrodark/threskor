# Threskor contract, versions, migrations and compatibility window

Threskor is a versioned dependency for the bots and applications that work on top of it. An update of Threskor must not break the work that is already in progress, and every application that depends on Threskor must keep working.

## Contract versions

| Item | Version |
|---|---|
| Program version | 0.1.0 |
| Contract version | 1.3 |
| Supported contract versions | 1.0, 1.1, 1.2 and 1.3 |
| Configuration schema | 4, reads schema 1, schema 2, schema 3 and schema 4 |
| Registry schema | 2, reads schema 1 and schema 2 |
| Activity log format | 1 |

Contract version 1.0 is the contract of the previous release. It covers delivery packages left in the local inbox, the commands and their exit codes, the bot provider adapter interface, and the local data formats.

Contract version 1.1 adds several applications at once, concurrent inbox workers, the local activity log, the visual monitor, and schema versions for the local data. It only adds things. Nothing from contract 1.0 was removed or changed in meaning.

## Compatibility window

Every contract of major version 1 stays supported. A future major version 2 will keep accepting contract 1 callers for at least one further major version, and that removal will be announced in this document before it happens.

Callers can read the contract with `threskor contract` or `threskor contract --json`.

## Stable public contract

### Delivery packages

1. Each delivery is one folder inside the local inbox, `~/.threskor/inbox` by default, or the folder named by `THRESKOR_HOME`.
2. The folder contains exactly one `.ipa` file and a `SHA256SUMS` file that lists it.
3. The bot provider is optional. It can be the field `provider` in `package.json` or `bot.json`, or a folder name that starts with the provider id followed by a dot.
4. A folder whose name ends with `.partial` is ignored until the bot renames it. Bots should write a package under that name and rename it when it is complete.

### Commands and exit codes

All existing commands keep their names, arguments and exit codes. Exit code 0 means success, 3 a package problem, 4 a license block, 5 a configuration problem, 6 an App Store Connect problem, 7 a state problem, and 8 that some inbox packages failed while the others were processed.

New commands in contract 1.1 are `threskor apps`, `threskor monitor`, `threskor migrate` and `threskor contract`. New options are `--workers` for `inbox` and `--inbox-workers` for `configure`.

### Bot provider adapter interface

An adapter is a subclass of `BotProviderAdapter` with a unique `provider_id`, a `priority`, the accepted `aliases`, and a `prepare(folder)` method that checks the package locally. This interface is unchanged from contract 1.0.

### Local data formats

`config.json` and `registry.json` are JSON objects. The registry keeps a list named `builds`. New fields are optional, and older readers ignore fields they do not know.

## Abstraction layer

Bots and applications should use `threskor.contract.ThreskorContract` instead of the internal modules. It offers `info`, `migrate`, `register_app`, `list_apps`, `deliver`, `process_inbox`, `record_smoke`, `release`, `rollback`, `status`, `overview`, `app_detail` and `adapter_base`. Each command method returns the exit code, the output and the error text, so one failure is reported as a partial result and never crashes the caller.

## Controlled migrations

Every command except `version` and `privacy` runs the migrations first, and the installer runs `threskor migrate` after installing. The rules are:

1. Each migration runs under the local file lock, so no bot writes while a file is being migrated.
2. Before a file changes, a backup copy is written next to it, with owner only permissions, named like `registry.json.backup.<time>`.
3. A migration only adds fields. It never removes a build, a configuration value or a package.
4. A migration is idempotent. Running it again changes nothing.
5. A file written by a newer Threskor is left untouched and reported, never downgraded.
6. If one file cannot be migrated, the others are still migrated and the problem is reported.
7. A package left in the processing folder by an interrupted run is moved back to the inbox, unless a run is active or a package with the same name is already waiting there.

`threskor migrate --status` shows the schema versions and the backups.

## Safe updates

The installer copies the new program to a staging folder first and then swaps it in with renames. The previous program files are kept in the folder next to the installation with the suffix `.previous`, so the program can be rolled back. The local data folder is never removed by an update. Pending inbox packages, registry entries and configuration stay in place, and pending builds continue their cycle after the update.


## Contract version 1.2 (additive)

Contract 1.2 keeps full backward compatibility with contract 1.0 and contract 1.1 callers and adds:

1. Per application storage modes (`mac`, `server`, `dual`) in `config.json` schema 3, defaulting existing applications to `mac`.
2. Eight customer storage providers (`cloudflare`, `vercel`, `amazon_s3`, `google_cloud_storage`, `azure_blob`, `backblaze_b2`, `digitalocean_spaces`, `wasabi`) using only the Python standard library, plus the declared system `/usr/bin/openssl` binary for Google Cloud Storage RS256 OAuth2 tokens.
3. Owner only local secret storage in `~/.threskor/secrets.json` (`0600`), retry queue in `~/.threskor/storage_queue.json` (`0600`), and status in `~/.threskor/storage_status.json` (`0600`).
4. Exit code `9` for storage errors. Existing exit codes `0`, `1`, `3`, `4`, `5`, `6`, `7`, and `8` are unchanged.
5. Local Xcode build and packaging command (`threskor build`) and TestFlight tester and group commands (`threskor testers`).

## Contract version 1.3 (additive)

Contract 1.3 keeps full backward compatibility with contract 1.0, 1.1 and 1.2 callers and adds:

1. Bot tokens. The owner creates one token per bot with `threskor tokens create` or from the settings page. Only a salted hash is stored in `bot_tokens.json` with permissions 0600, and the token is shown once. A bot presents its token in the environment variable `THRESKOR_BOT_TOKEN`, as a bearer token to the APIs, or in a `bot.token` file inside an inbox package.
2. Assignments with the lock of one bot per application, stored in `app_locks.json` with permissions 0600. A bot can read or change an application only while it holds that application. The check and the operation run under the local file lock. A refusal returns exit code 10 and the code `APP_LOCKED_FOR_OTHER_BOT`, with a message in English and Spanish, stops only that operation, and is recorded in `lock_rejections.jsonl` without secrets. The terminal, settings and the monitor without a bot identity are the owner and keep full access.
3. The general bot API on 127.0.0.1 and its own port, 8770 by default, started with `threskor api serve`. It creates projects, takes and releases applications, and lists the projects of the bot.
4. One sub API per project, on its own loopback port from 8800 to 8999, never 8765. It starts when a bot takes the application and stops when the application is released or reassigned. It never returns App Store Connect keys and only says whether they are present.
5. Every take, pickup or reassignment issues a new project token and revokes the previous project tokens of that application in the same atomic step.
6. The functionality field of each project, in `projects/<bundle id>/functionality.json`, with a structured part and a plain text part, without secrets, readable only by the assigned bot or the owner.
7. Inbox packages without an authenticated bot identity are not delivered on their own. They move to the `held` folder, are not lost, and the owner approves them with `threskor inbox --approve` or from settings. `threskor inbox --held` lists them.
8. The owner settings page at `/settings` of the monitor started with `monitor --allow-setup`, with the same protection as the setup panel. Configuration schema 4 adds the saved language, the owner switch for real TestFlight uploads and the general API port.
9. `threskor appstore-prepare` prepares a fleet build for the App Store and never submits it for review.
10. Exit code 10 for a refusal by the assignment lock.

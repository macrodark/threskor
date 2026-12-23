<p align="center">
  <img src="assets/threskor-social-1200x630.jpg" width="880" alt="threskor: the steel ring of two curved arrows around an upward chevron with a cyan line, the word threskor, and the tagline Remote TestFlight updates for Apple apps built by bots.">
</p>

<p align="center">
  <img src="assets/threskor-logo.jpg" width="140" alt="threskor product logo">
</p>

# threskor

**Threskor is an independent local delivery orchestrator for macOS. A creator bot builds and signs an app and prepares a delivery package. Once triggered, Threskor checks the license, verifies the package checksums and Apple code signature, uploads the build to App Store Connect with the user's own API key, waits for valid processing, and quarantines it in an internal canary group. After the publisher records a passed smoke test on the canary device, the publisher releases the build to the internal fleet group or rolls back a defective build.**

**Status: release candidate, prepared for review.** Live calls to App Store Connect have not been exercised yet, because testing was limited to the built in test mode. See [Tested and not tested](#tested-and-not-tested).

## Privacy principle

> **Macrodark policy: one hundred percent user privacy, zero percent data collection.**

Threskor never collects, stores or transmits any user information to any server of Macrodark or of anyone else. It has no telemetry, no analytics and no reports. The only network calls it makes are the calls you direct to App Store Connect, with your own credentials, when you upload your own build or manage your own TestFlight groups. Uploading your build is your own action toward your own account, not data collection by Threskor.

This principle is repeated through this document because it is central. The license check follows the same rule: it runs only on your computer and sends nothing anywhere.

## Autonomy and publisher control

Threskor runs locally on your Mac. It needs no cloud service, no external API other than the App Store Connect API, and no background server. There is no background daemon, so nothing runs until a command is triggered.

The delivery cycle from trigger to canary runs autonomously without manual intervention: a creator bot or the publisher leaves a package in the local inbox and starts `threskor inbox` or `threskor deliver`, and Threskor checks the license, verifies the package, validates that the canary group is internal with manual distribution, uploads the build, waits for valid processing, and assigns it to the internal canary group.

The decisions that widen or reverse distribution remain explicit manual commands started by the person who publishes: recording the canary smoke test result (`threskor smoke`), releasing a passed build to the fleet (`threskor release`), and rolling back a defective canary build (`threskor rollback`).

## No third party dependencies

Threskor uses only the Python standard library and the App Store Connect API. It uses no external packages, no Ruby gems, no npm modules, and no package manager that downloads remote code. This is a design decision for security and privacy: every line that runs is in this repository or in the standard library, so there is no supply chain of downloaded code to audit or trust.

Two system programs included with macOS are used: `openssl`, which signs the short lived token for the App Store Connect API, and `codesign`, which verifies the Apple code signature of the app bundle inside each `.ipa` archive on macOS. Outside macOS, `codesign` is not available, so Threskor reports the code signature as not verified rather than claiming the archive is signed. The private key is read by openssl straight from the file you name. The installer installs no packages and makes no network calls.

## Transparency

The complete source code of Threskor is included in this repository, readable and auditable. There are no closed binaries and no obfuscated code. You are invited to read, audit and analyze every file. Full transparency is intentional, and it is also how you can confirm the privacy principle yourself: the network code lives in one file, `src/threskor/transport.py`, and it accepts only HTTPS calls to `api.appstoreconnect.apple.com` and to Apple upload hosts (`*.apple.com`) returned by App Store Connect, refusing redirects and URL credentials.

The source code being public does not change the license. Threskor is free for noncommercial use, and it is not offered as open source, because commercial use needs a separate license. See [License](#license).

## At a glance

| | |
|---|---|
| **What it is** | A command line tool that runs on the Mac of the person who publishes iOS apps |
| **Who prepares builds** | Creator bots, or people, who build, sign and test the app and write a delivery package |
| **Who runs what** | A creator bot or publisher triggers `deliver` or `inbox`, which runs autonomously to canary quarantine; the publisher runs the manual `smoke`, `release`, and `rollback` commands, and Threskor never submits an app for App Store review |
| **How it uploads** | Through the App Store Connect API build upload endpoints, signed with the user's own API key, read from a local owner only (`600`) file the user names |
| **Closed loop** | Check license, verify checksums and code signature, upload, wait for valid processing, quarantine in the internal manual canary group, smoke test, release to the fleet or roll back, and record every step in a local fleet registry |
| **Where data lives** | On your Mac only, inside `~/.threskor` (`700`) with owner only (`600`) files. One hundred percent user privacy, zero percent data collection |
| **Requirements** | macOS with Python 3.15 (latest stable release from python.org) plus the `openssl` and `codesign` programs included with macOS. No third party packages |
| **License** | Free for noncommercial use. Commercial use requires royalties. Selling or reselling Threskor as a service is not allowed |

## How the pieces fit

<p align="center">
  <img src="docs/diagrams/01-system-context.png" width="880" alt="Threskor system context: a creator bot writes a delivery package and hands it to the person who publishes, who runs Threskor on their Mac. Threskor reads the user's API key file, applies the local license check, records every step in the local fleet registry, and talks to App Store Connect, which places the build in the internal canary group and later in the internal fleet group.">
</p>

| Role | Does | Does not |
|---|---|---|
| **Creator bot** | Builds, signs and tests the app, writes the delivery package with `SHA256SUMS`, optionally triggers `inbox` or `deliver` | Upload the build, hold the API key |
| **Person who publishes** | Runs the smoke test on the canary device, decides and runs `smoke`, `release`, or `rollback` | Share the API key with the bots |
| **Threskor** | Checks license, verifies checksums and macOS code signature, validates internal manual groups, uploads, waits for valid processing, assigns groups, records the registry, rolls back defective canary builds | Submit for App Store review, collect data, contact any non Apple server |
| **App Store Connect** | Receives the build, processes it, distributes it to the internal groups | |

## The closed loop

<p align="center">
  <img src="docs/diagrams/05-closed-loop.png" width="880" alt="Closed loop: the creator bot delivers a package, the publisher runs Threskor, the build is quarantined in the canary group and smoke tested, then released to the fleet or rolled back. Every step is recorded in the local fleet registry.">
</p>

Every build goes through the same loop. The build is held in quarantine in the canary group, which only the canary testers receive. The smoke test on the canary device decides the next step. If it passes, the publisher releases the build to the fleet group. If it fails, or if a crash is reported during canary, the publisher runs the rollback. The local fleet registry records every state, so the history of stable builds is always available for the next rollback.

### Build quarantine on the canary device

The canary is an internal TestFlight group, for example named `Canary`. Internal groups accept up to 100 testers and do not need beta review. After the build finishes processing with state `VALID`, which usually takes 10 to 30 minutes, Threskor assigns it to the canary group only. If processing is not `VALID`, Threskor leaves the build in `processing` and does not assign it to canary. The fleet does not receive it yet.

### Release to the fleet

When the publisher records a passed smoke test, the build can be released to the fleet group, another internal group, for example named `Fleet`. Threskor refuses to release a build that has not passed the canary.

### Rollback

<p align="center">
  <img src="docs/diagrams/04-rollback.png" width="520" alt="Rollback: the defective build is removed from the canary and fleet groups and expired, and the previous stable build recorded in the registry is distributed again to the fleet group.">
</p>

Rollback in Threskor applies to builds in canary states (`canary`, `canary_passed`, or `canary_failed`). Threskor refuses to roll back an active stable `fleet` build so it cannot accidentally expire the current stable release. For a defective canary build, rollback removes it from the canary and fleet groups, expires it so testers can no longer install it, records `expired` and `rolled_back` in the registry, and distributes the previous stable build recorded in the fleet registry again to the fleet group. This is honest about a platform limit: a build that is already installed on a tester's device cannot be removed remotely. The tester moves back to the stable build when TestFlight offers it again.

### Fleet registry

The registry is a JSON file in your local Threskor folder. It stores build facts only: bundle id, version, build number, checksum, state and times. It stores no personal data and never leaves your computer. Show it with `threskor status`.

## Delivery flow

<p align="center">
  <img src="docs/diagrams/02-delivery-flow.png" width="520" alt="Delivery flow from the creator bot package through license check, package verification and code signature check, upload, valid processing, canary quarantine and smoke test, to release or rollback.">
</p>

<p align="center">
  <img src="docs/diagrams/03-build-lifecycle.png" width="520" alt="Build lifecycle states in the fleet registry, from verified to uploaded, processing, processed, canary, passed or failed, fleet, expired, and rolled back.">
</p>

The diagram sources are in [`docs/diagrams/src`](docs/diagrams/src). They follow the diagram style of the other Macrodark repositories, with new diagrams made for Threskor.

## Install on macOS

Threskor targets Python 3.15 (the latest stable release published on `https://www.python.org/downloads/`). Install Python 3.15 on macOS from python.org before running the installer.

1. Download this repository as a ZIP file from GitHub and unpack it, or clone it with git. Open Terminal and go into the unpacked folder.

```bash
cd Threskor
```

2. Run the installer. It needs no administrator password, installs no packages and makes no network calls.

```bash
bash scripts/install.sh
```

The installer copies the program and visual assets to `~/.local/share/threskor`, creates the launcher `~/.local/bin/threskor`, and creates the local data folder `~/.threskor`. If it says that the launcher folder is not on your PATH, copy the line it shows, run it, and open a new Terminal window. Until then you can run `~/.local/bin/threskor`.

3. Check the installation in test mode. Test mode uses a local mock backend and makes no network call.

```bash
threskor doctor --mock
```

## Connect your App Store Connect account

1. In App Store Connect, create an API key with a role that can manage builds and TestFlight, such as App Manager. Download the key file, which ends in `.p8`. Apple lets you download it only once, so keep it in a safe private folder and restrict its permissions to your user only:

```bash
chmod 600 /path/to/AuthKey_XXXXXXXXXX.p8
```

Threskor refuses any `.p8` key file that is readable or writable by group or other users.

2. Note the Key ID of that key and the Issuer ID of your account, both shown on the same page.
3. Save the configuration. The Issuer ID is typed hidden.

```bash
threskor configure
```

Threskor stores only the path of the key file, the Key ID, the Issuer ID, and the group names. The key file itself is never copied, and its contents are never printed or logged. The configuration file, registry, license log, and mock state file are stored with owner only permissions (`600`).

4. Check access. This is the first command that contacts App Store Connect, and only because you asked for it.

```bash
threskor doctor --check-apple
```

## Prepare TestFlight groups

In App Store Connect, open your app, go to TestFlight, and create two internal groups, for example `Canary` and `Fleet`. Add the canary device tester to the canary group and the rest of your internal testers to the fleet group.

Threskor enforces group safety before distributing any build. It refuses external groups (`isInternalGroup` false), refuses groups with automatic distribution enabled (`hasAccessToAllBuilds` true), and fails closed if `hasAccessToAllBuilds` is missing or unknown, because automatic distribution bypasses canary quarantine. You can see the groups and their mode with:

```bash
threskor groups --bundle-id com.yourcompany.yourapp
```

## Use it with your own bots

Your creator bots do not need access to your account. Each bot builds, signs and tests its app, and writes a delivery package folder with:

1. One signed `.ipa` file exported for App Store distribution.
2. A `SHA256SUMS` file with the SHA256 sum of each file. The bot can create it with `threskor make-sums <folder>`.
3. Optionally, a notes file from the bot.

To trigger Threskor, the bot places the package folder inside the local inbox, `~/.threskor/inbox/`, and runs:

```bash
threskor inbox
```

While the bot is still writing a package, it should name the folder with the ending `.partial`. Threskor skips those folders, so it never picks up a package that is not finished. Threskor then processes every finished package in the inbox, one after another. A package that succeeds moves to `~/.threskor/done/`. A package that fails moves to `~/.threskor/failed/`, and the other packages are still processed. A bot can also call `threskor deliver <package>` directly with the path of its package.

Your API credentials stay in the configuration of the Mac. The bots never need to read the key file.

## First remote update, step by step

1. Verify the package. This is local. On macOS this also verifies the Apple code signature with `codesign`.

```bash
threskor verify ~/Packages/MyApp-build-42
```

2. Deliver it. Threskor checks the license, verifies the package, validates the canary group, uploads the build, waits for valid processing, and places it in the canary group.

```bash
threskor deliver ~/Packages/MyApp-build-42
```

3. On the canary device, open TestFlight, install the new build, and run your smoke test.
4. Record the result.

```bash
threskor smoke com.yourcompany.yourapp 42 pass
```

5. Release it to the fleet.

```bash
threskor release com.yourcompany.yourapp 42
```

6. If the smoke test failed, record `fail` instead of `pass`, then roll back.

```bash
threskor smoke com.yourcompany.yourapp 42 fail
threskor rollback com.yourcompany.yourapp 42
```

7. Review the registry at any time.

```bash
threskor status
```

You can practice the whole cycle without any network call by adding `--mock` to the commands that use the network.

## Commands

| Command | Purpose |
|---|---|
| `threskor init` | Create the local folder |
| `threskor configure` | Save the local configuration |
| `threskor doctor` | Check the installation, and with `--check-apple` the account access |
| `threskor license` | Show the license decision |
| `threskor make-sums <folder>` | Write `SHA256SUMS` for a package folder |
| `threskor verify <package>` | Verify a delivery package and its macOS code signature |
| `threskor groups` | List the TestFlight groups of the app |
| `threskor deliver <package>` | Check license, verify, upload, wait for valid processing, and quarantine in the canary group |
| `threskor inbox` | Process every package that a bot left in the local inbox |
| `threskor canary <bundle id> <build>` | Assign a processed valid build to the canary group |
| `threskor smoke <bundle id> <build> pass` or `fail` | Record the smoke test result |
| `threskor release <bundle id> <build>` | Release a build that passed the canary to the fleet group |
| `threskor rollback <bundle id> <build>` | Expire a defective canary build and distribute the previous stable build again |
| `threskor status` | Show the fleet registry |
| `threskor apps list`, `add` or `remove` | List, add or remove applications served at the same time |
| `threskor monitor` | Open the local visual monitor for the human supervisor |
| `threskor migrate` | Migrate local data to the current schema, with a backup |
| `threskor contract` | Show the stable contract version for bots and applications |
| `threskor privacy` | Show the privacy principle |

## Several applications at once

Threskor can serve several applications at the same time. Add each application with its bundle id, and optionally its app id, name, groups and platform:

```
threskor apps add com.example.alpha --name Alpha
threskor apps add com.example.beta --canary-group "Canary Beta" --fleet-group "Fleet Beta"
threskor apps list
```

A configuration that only has the single app id keeps working as before. Delivery, inbox, canary, release, rollback and status find the right application from the bundle id of the package or from the bundle id given on the command line. If one application fails, the others are still processed and the result shows each application separately.

## Concurrent bots

Several bots can work at the same time. Writes to the registry, the configuration and the mock backend are protected by a local file lock, and files are replaced atomically, so simultaneous processes never lose or corrupt records. The inbox claims each package with an atomic rename, groups packages by application, and processes different applications at the same time. Packages of the same application run one after another, in order. The number of workers is set with `--workers` or with `threskor configure --inbox-workers 4`.

## Visual monitor

A person can supervise the bots with the local visual monitor:

```
threskor monitor
```

Then open `http://127.0.0.1:8765/` in a browser. The monitor listens only on this computer. It shows every application in real time with its status and usage statistics, and refreshes every two seconds. Click an application to open its detailed analytics: counts per state, deliveries, canary results, releases, rollbacks and failures, activity over the last 14 days, the full history of each build with times and notes, versions, build numbers, checksums, mock or real mode, the bot adapters that delivered its packages, and its inbox activity. All figures come from the local files only. The monitor is read only, uses only the Python standard library, shows the `threskor` logo, stores no personal data and makes no external request. Use `--port` to choose another port and `--lang es` for Spanish texts.

## Updates, contract and compatibility

Threskor is a versioned dependency with a stable contract, an abstraction layer, controlled migrations and a compatibility window. See [docs/CONTRACT.md](docs/CONTRACT.md).


## License check

Threskor includes a local license check in `src/threskor/license_gate.py`. Use for your own apps and your own bots is free and always allowed. If the configuration declares that Threskor is offered as a service to others, the check requires a valid commercial license from Macrodark. Without it, that service mode is blocked and the event is written to a local owner only log file. The check runs only on your computer, collects no personal data and sends nothing anywhere.

Commercial license signature verification uses FIPS 204 ML DSA in the isolated module `src/threskor/mldsa.py` once an official owner public key is configured (the license file format is a proposal pending definition by the owner, and the public key remains empty today, so no commercial license is accepted). Authentication with App Store Connect continues to use ES256 because Apple requires it.

## Commercial use and royalties

Commercial use requires a commercial license from Macrodark, with royalties. A commercial license lets a business use Threskor for its own apps. It does not allow anyone to sell or resell Threskor, or to offer it as a service to third parties, unless the owner of Macrodark agrees in writing.

The commercial license would work as a simple agreement: the business asks Macrodark for a commercial license, pays the royalty, and receives a signed license file. The business points Threskor to that file with `threskor configure --commercial-license <file>`. If a license key service is adopted later, it would issue those signed license files. Threskor would still verify them only locally, with a public key, and would not contact that service while running. No license server is deployed today.

1. Commercial license price: to be set by the owner.
2. Royalty terms: to be set by the owner.
3. Payment link: to be provided by the owner.
4. Commercial license contact: to be provided by the owner.

## License

Threskor is free to use for noncommercial purposes under the PolyForm Noncommercial License 1.0.0. See [`LICENSE`](LICENSE). You may use it for free, but you may not sell or resell Threskor or offer it as a paid service. Commercial use requires royalties under a commercial license from Macrodark, as described above. The source code is public and auditable, but Threskor is not open source, because the license restricts commercial use.

## Privacy

One hundred percent user privacy, zero percent data collection. Threskor keeps its configuration, registry and license log in `~/.threskor` on your Mac. It sends nothing to Macrodark. The only network calls are the ones you direct to App Store Connect with your own key. To confirm this, read `src/threskor/transport.py` and the privacy tests in `tests/test_threskor.py`.

## Tested and not tested

Tested on Linux and macOS (Apple Silicon) in isolated Python 3.15.3 virtual environments, in test mode with the local mock backend: the installer and uninstaller, the inbox triggered by bot packages, package verification, Apple code signature verification with codesign on macOS, token signing checked with openssl, file permissions, host restrictions, internal manual group checks, license verification, the full cycle from delivery to canary, release and rollback, and the absence of network calls in test mode.

Not tested: any live call to App Store Connect. The live upload follows the build upload endpoints of the App Store Connect API, but it must be confirmed with a real account by its owner before relying on it.

## Uninstall

```bash
bash scripts/uninstall.sh
```

This removes the program and keeps your local data. Add `--purge` to remove the local data folder too.

## Repository layout

| Path | Contents |
|---|---|
| `bin/threskor` | Command line launcher |
| `src/threskor/` | Complete source code |
| `scripts/` | Installer and uninstaller for macOS |
| `tests/` | Tests, run with `python3 -m unittest discover -s tests` |
| `docs/diagrams/` | Diagrams and their Mermaid sources |
| `assets/` | Product logo (`threskor`), social image, and the `macrodark` brand logo |
| `LICENSE` | PolyForm Noncommercial License 1.0.0 |
| `NOTICE` | Copyright and trademark notice |

<p align="center">
  <img src="assets/logo.jpg" width="200" alt="macrodark brand logo">
</p>

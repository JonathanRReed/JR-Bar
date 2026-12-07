# Releasing JR-Bar

Everything happens on the owner's Mac. `make package` builds the product,
`scripts/verify_macos_release.sh` proves what it built, and
`scripts/publish_release.sh` uploads it. There is no CI release path: the
self-hosted `macos-production` workflow was retired on 2026-09-10 because it
targeted a runner that never existed, and standing one up would have put the
Developer ID key, the notary profile and the Sparkle private key on a machine
that runs workflow code. GitHub Actions checks the source
(`.github/workflows/tests.yml`); the Mac makes the release.

## What ships

One signed `JR-Bar.app` carrying three programs:

```text
JR-Bar.app/Contents/MacOS/JR-Bar                   the Swift menu-bar app
JR-Bar.app/Contents/Helpers/jrbar-core.app         the frozen Python daemon
JR-Bar.app/Contents/Helpers/jrbar-hook             the compiled hook shim
JR-Bar.app/Contents/Frameworks/Sparkle.framework   pinned Sparkle 2.9.6
```

The daemon is a nested `.app` and not a bare directory because `codesign`
treats every entry of `Contents/Helpers` as nested code, and only a bundle
layout can be sealed. `Contents/MacOS/JR-Bar` takes no arguments — it opens
the menu bar. Every command line lives in the daemon:
`Contents/Helpers/jrbar-core.app/Contents/MacOS/jrbar-core`.

## 1. Build

```sh
make fast            # lint, contract tests (the builder runs against doubles), version contract
make package         # packaging/build_macos_pkg.sh
```

`make package` prepares the pinned Sparkle distribution, builds the Swift app
against it, builds the hook shim and the frozen daemon, assembles and signs
`build/macos-pkg/app/JR-Bar.app` inside out, verifies it, and writes:

```text
dist/JR-Bar-<version>.pkg        installer (system or home-directory domain)
dist/JR-Bar-<version>.zip        Sparkle update archive of the same bundle
dist/appcast.xml                 signed feed (only with the Sparkle key in the keychain)
dist/jr-bar-update-channel.json  what the feed binds: version, build, download URL, signature, hashes
dist/release-environment.txt     pip freeze of the frozen daemon's environment
```

Intermediate outputs, in case you need to look at one:
`build/macos-pkg/swift/JR-Bar.app` is the Swift build before assembly,
`build/macos-pkg/pyinstaller/jrbar-core.app` is PyInstaller's raw output, and
`build/macos-pkg/app/JR-Bar.app` is the assembled, signed candidate.

On a Mac with both Developer ID identities and notarization configured, a
successful build reports:

```text
JR-Bar <version> (<commit>)
  JR-Bar-<version>.pkg: ...
  JR-Bar-<version>.zip: ...
  signed:     developer-id (Developer ID Application: Jonathan Reed (AJ9VWBRNZN))
  installer:  signed (Developer ID Installer: Jonathan Reed (AJ9VWBRNZN))
  notarized:  yes (app stapled, PKG stapled)
```

### What is signed when

`packaging/README.md` has the detail. In short:

- **App signing** uses the best identity in the keychain: Developer ID
  Application (hardened runtime, secure timestamp), else `Nautilus Local Dev`,
  else ad-hoc. Only a Developer ID build is distributable. An ad-hoc bundle is
  a *different app* to macOS: it loses the user's Notification and Automation
  grants.
- **Notarization** runs when the `jrbar-notary` keychain profile exists and
  the build is Developer ID signed:

  ```sh
  xcrun notarytool store-credentials jrbar-notary \
      --apple-id <apple-id> --team-id AJ9VWBRNZN --password <app-specific-password>
  ```

  The app is notarized and stapled *before* the ZIP and the PKG are cut, so
  both carry the ticket.

  If the upload tool fails, the build stops and prints paths to private
  stdout and stderr files under `build/macos-pkg/release-evidence-raw`.
  Each attempt keeps its own files. Check
  `xcrun notarytool history --keychain-profile jrbar-notary` before retrying,
  because Apple may already have created a submission. The build never
  resubmits a failed upload automatically.
- **The PKG signature** needs a `Developer ID Installer` certificate. Create
  it at developer.apple.com → Certificates → Developer ID Installer, download
  it, and import it into Keychain Access. `make package` then signs the PKG.
- **The feed** is signed when the private half of
  `packaging/sparkle_public_ed_key.txt` is in the login keychain (accounts
  tried, in order: `SPARKLE_KEY_ACCOUNT`, `ed25519`, `io.jrbar.app`,
  `com.jonathanreed.jrbar`). On this Mac that is the login keychain item
  "Private key for signing Sparkle updates", account `com.jonathanreed.jrbar`,
  generated 2026-09-10 with Sparkle 2.9.6's `generate_keys --account
  com.jonathanreed.jrbar`; its public half is
  `HOglzj7oHy/NF0HMxpSkOzP036QpoaD+6YzwAGr5iIg=`. (The older `ed25519` account
  holds an unrelated July key; nothing trusts it.) Back the private key up
  with `generate_keys --account com.jonathanreed.jrbar -x <file>` — losing it
  means every installed app stops trusting the feed forever. Without it there
  is no `appcast.xml` and installed apps never see the release.

  The public key is baked into every app as `SUPublicEDKey`. Changing keys
  means changing `packaging/sparkle_public_ed_key.txt`,
  `scripts/generate_sparkle_channel.py` and the tests
  (`tests/test_sparkle_channel.py` pins its SHA-256 fingerprint) before the
  first release that uses it.
- **The in-app updater** is `app/Sources/JRBarApp/SparkleUpdater.swift` over
  the embedded framework: "Check for Updates…" in the app menu, automatic
  checks off until Settings › General turns them on, and the `stable` / `beta`
  channel from the same page. `JRBAR_RELEASE_CHANNEL=beta make package`
  produces a `<sparkle:channel>beta</sparkle:channel>` item; stable entries
  roll out over one day, beta entries immediately.

Retaining earlier releases in the feed: put the currently published
`appcast.xml` and every `JR-Bar-*.zip` it references in one directory and set
`JRBAR_SPARKLE_HISTORY_DIR` to it. The builder verifies each retained archive
against the key before signing the replacement feed.

## 2. Prove it

`scripts/verify_macos_release.sh` is the authoritative gate. It rebuilds from
a clean checkout of freshly fetched `origin/main`, then records one signed
*receipt* per claim under `dist/release-evidence/`, each bound to the
candidate's SHA-256 so a receipt cannot be reused for a different build.

```sh
./scripts/verify_macos_release.sh --preflight     # what can and cannot run here
./scripts/verify_macos_release.sh --reuse-build   # verify what is already built
./scripts/verify_macos_release.sh                 # the authoritative run
```

**Capabilities are discovered, not demanded.** The gate looks in the keychain
for the Developer ID Application identity (required — it refuses to certify an
ad-hoc candidate), the Developer ID Installer identity, the `jrbar-notary`
profile and the Sparkle account. Anything missing turns its phases into a
printed `SKIP` with the reason. For example, a Mac missing the Installer
identity and notary profile would end with

```text
This candidate was verified but is NOT publishable:
  - installer unsigned (no 'Developer ID Installer' identity in the keychain)
  - not notarized (no 'jrbar-notary' notarytool keychain profile ...)
```

rather than a failure. The moment the certificate or the profile appears those
phases run on their own, with no edit to the script. Only a run in which
*nothing* was skipped prints

```text
Authoritative JR-Bar macOS release gate passed.
```

and writes `dist/release-verification.json`. That manifest is fail-closed:
`scripts/release_evidence.py` refuses to build one unless every receipt kind
is present, passed, and bound to the same candidate — which is what makes
"skipped" and "published" mutually exclusive. (`hardware-smoke` is required
only when `JRBAR_REQUIRED_HARDWARE` is not `software`.)

What the receipts cover:

| Receipt | Claim |
| --- | --- |
| `source-gate` | `./scripts/verify.sh` passed on this exact source |
| `performance` | measured warm launch, menu p95, idle CPU inside budget |
| `app-signature` | `codesign --verify --deep --strict`, and `jrbar-core.app` and `jrbar-hook` are each sealed and signed by the same team |
| `app-gatekeeper` | `spctl` accepts the app (needs the notarization ticket) |
| `bundle-closure` | every Mach-O links only Apple system libraries or code inside the bundle |
| `entitlements` | the shipped entitlements are the reviewed ones |
| `sparkle-nested-signing` | the embedded Sparkle framework and its XPC services are signed by this team |
| `pkg-signature`, `pkg-gatekeeper` | the installer is signed and accepted (needs Developer ID Installer) |
| `notarization`, `stapling`, `app-notarization`, `app-stapling` | Apple's ticket, its log, and a validated staple |
| `package-contents` | the PKG payload is the candidate and nothing else |
| `update-archive` | the Sparkle ZIP unpacks to exactly the candidate app |
| `signed-appcast` | the feed and channel metadata verify against the public key and name this candidate |
| `hardware-smoke` | a reversible LED write on a real device, restored byte-for-byte |
| `installed-upgrade`, `settings-preservation` | an older install upgraded in place and kept every existing setting |
| `clean-install` | the installed tree hashes equal to the candidate, and the *installed* daemon's `doctor` and `hooks doctor` pass with every provider hook pointing at the shim inside that bundle |
| `uninstall` | the supported uninstaller removed only JR-Bar's own state |
| `sbom` | build-environment CycloneDX inventory bound to the candidate app tree and each release artifact |

The SBOM records installed Python distributions from the build environment.
It keeps runtime and dependency-graph coverage incomplete. Generation,
release-manifest creation and checksum generation verify the app tree hash
and artifact hashes and sizes. A matching JSON format label is insufficient.
The SBOM and release manifest receive their own hashes in `SHA256SUMS`.

Environment knobs:

| Variable | Effect |
| --- | --- |
| `JRBAR_PERFORMANCE_EVIDENCE` | path to measured JSON; the performance receipt is skipped without it |
| `JRBAR_REQUIRED_HARDWARE` | `software` (default), `any`, `pro`, `dot`, `both`; anything but `software` also needs `JRBAR_HARDWARE_CONFIRM=1` |
| `JRBAR_INSTALL_SCOPE` | `home` (default: `~/Applications`, no password) or `system` (`/Applications`, `sudo`) |
| `JRBAR_RUN_UNINSTALL=1` | authorize removing and reinstalling JR-Bar; the supported uninstaller is root-only, so this needs `JRBAR_INSTALL_SCOPE=system` |
| `JRBAR_RELEASE_CHANNEL` | `stable` or `beta` |
| `JRBAR_SPARKLE_HISTORY_DIR` | retained previous `appcast.xml` and archives |
| `APP_SIGN_IDENTITY`, `INSTALLER_SIGN_IDENTITY`, `NOTARY_PROFILE`, `SPARKLE_KEY_ACCOUNT` | override discovery |

The gate installs into `~/Applications` by default. The product archive
enables the `currentUserHome` domain precisely so the install needs no
administrator password and no `sudo` prompt can stall the run. Use
`JRBAR_INSTALL_SCOPE=system` when you want to exercise the `/Applications`
path and the root-only uninstaller.

For a system uninstall check, the gate refuses to proceed while a second
`~/Applications/JR-Bar.app` exists. The supported uninstaller would choose
that home copy first. Back up and migrate the home install before testing the
system path; the gate never removes the other copy silently.

It quits a running JR-Bar for the install phase and relaunches it afterwards.
That is deliberate: a running app rewrites its own settings as devices and
sessions come and go, so a field that moved on its own could not be told apart
from an installer that damaged it — and replacing a bundle underneath a live
process is not what an upgrade looks like. `--skip-install` leaves the installed
app alone entirely.

## 3. Check it by hand

```sh
osascript -e 'tell application "JR-Bar" to quit'   # the app stops its daemon
make clean-install           # installs the PKG into ~/Applications and launches it
ps -o pid,ppid,rss,command -p "$(pgrep -x JR-Bar)"; pgrep -lP "$(pgrep -x JR-Bar)"
CORE=~/Applications/JR-Bar.app/Contents/Helpers/jrbar-core.app/Contents/MacOS/jrbar-core
"$CORE" hooks doctor
"$CORE" doctor
```

The app must be supervising `Contents/Helpers/jrbar-core.app/Contents/MacOS/jrbar-core core`,
every provider's hook must run `Contents/Helpers/jrbar-hook` *from the
installed bundle* (through the launcher at `~/.local/share/jrbar/hook/jrbar-hook`,
which names the bundle's shim), the panel must show live sessions, the Screen Bar must show
the daemon's program (the status menu's Lights line says `core`), and the
login item must be registered:

```sh
log show --last 5m --predicate 'process == "JR-Bar"' | grep "login item"
```

### What only the owner can check

No gate covers these; they need the hardware, the accounts and a person.

- **Answering.** A real ask answered from the panel: Approve, Deny and a
  typed reply. The live-provider drills (`scripts/verify_providers_live.py
  --asks`) only record what the daemon replied; a `not_frontmost` or
  `unsupported` refusal there is a receipt of the refusal, not of an answer
  landing. Each is a separate receipt.
- **Providers.** For each enabled provider: a fresh reading, the CLI absent,
  an unsupported schema, offline and stale, expired credentials, an account
  switch, the integration off. No two accounts or sources merge, and every
  navigation action reaches the session it names.
- **The app in use.** The menu bar at each width, the Usage window against a
  cold and a warm scan, History, Effect Studio, Settings. Sleep and wake,
  display changes (external displays, scaling, Dock placement, full-screen
  Spaces), log out and back in, VoiceOver, reduced motion, increased
  contrast.
- **Devices.** The Control Center with no accessories and then each one; the
  remap and restore steps in [CONTROL-CENTER.md](CONTROL-CENTER.md) on a
  scratch configuration first. SidePulse Pro and Dot output.

## 4. Publish

Releases live at `https://github.com/JonathanRReed/JR-Bar/releases`. The feed
URL baked into every app is fixed:

```text
https://github.com/JonathanRReed/JR-Bar/releases/download/updates/appcast.xml
```

So the feed is an asset of one durable release tagged `updates`, and each
version's archive is an asset of its own `v<version>` release — the appcast
enclosure points at
`https://github.com/JonathanRReed/JR-Bar/releases/download/v<version>/JR-Bar-<version>.zip`.

```sh
make release-check   # the tree, branch, CHANGELOG, tag and build number; publishes nothing
make release         # the same checks, then scripts/publish_release.sh
```

`make release` runs `./scripts/release.sh`, which refuses a dirty tree, a
branch other than `main`, a local `main` that is not exactly `origin/main`, a
CHANGELOG whose top section is not `## <version>` or still says unreleased, an
existing tag and a build number that is not above the last release's, writes
the release notes from the CHANGELOG, and hands them to
`scripts/publish_release.sh`. Run `make release-check` first: it stops before
the release gate, signing and the check for an existing GitHub release, so a
passing dry run is not a passing release. Calling
`./scripts/publish_release.sh` by itself skips the CHANGELOG and notes checks
and publishes with generated notes, so do not.

`scripts/publish_release.sh` does the publishing and it does the ordering
correctly:

1. Refuses a dirty tree, a branch that is not `main`, a local `main` that is
   not exactly `origin/main`, an existing `v<version>` tag, and an existing
   release.
2. Runs `scripts/verify_macos_release.sh`. Without
   `dist/release-verification.json` there is nothing to publish.
3. Writes `dist/SHA256SUMS` bound to the evidence manifest.
4. Creates `v<version>` **as a draft**, uploads the PKG, the ZIP, the wheel,
   the sdist, the environment snapshot, the performance evidence, the SBOM,
   the manifest and the checksums, and only then flips the draft off. If any
   upload fails, the draft release and its tag are deleted.
5. Confirms the archive is actually published under the exact name the
   appcast enclosure uses.
6. Uploads `jr-bar-update-channel.json` first and `appcast.xml` last to the
   `updates` release. Metadata before pointer means a half-finished upload
   never advertises an archive that is not there yet.
7. Puts the `v<version>` release back in GitHub's Latest slot, so downloads
   lead to the installer and not to the feed.

Then install the PKG on a Mac running the previous version and confirm
Sparkle offers the update (Settings › General › Software Update).

Do not edit a published `appcast.xml` by hand: it carries an Ed25519 signature
over its bytes (`sign_update --verify`) and the app rejects a feed that does
not verify.

## Version bump checklist

`scripts/validate_release_version.py` is the single source of truth and both
the packager and the publisher call it. Before building a release, bump:

- `pyproject.toml` → `version`
- `src/jrbar/__init__.py` → `__version__`
- `CHANGELOG.md` → a `## <version>` heading (the Unreleased heading becomes
  this one; `scripts/release.sh` refuses a top section that still says
  unreleased)

## Check release readiness

Run `./scripts/verify_macos_release.sh --preflight` on the signing Mac to see
which identities and keys are available. The full gate also needs controlled
performance evidence, an upgrade from an older installed version, and the
system uninstall receipt. A signed test package or a passing CI run cannot
replace those checks. `publish_release.sh` requires the complete
`dist/release-verification.json` manifest before it publishes anything.

Version 0.9.15 was published at Jonathan's direction through a manual
release path. Its exact source passed CI, and its app, installer and signed
update archive passed signing, notarization, Gatekeeper and installed parity
checks. Controlled performance, a strict older-version upgrade receipt and
an isolated system-uninstall receipt were not completed. The
[0.9.15 release notes](https://github.com/JonathanRReed/JR-Bar/releases/tag/v0.9.15)
disclose these limits. This exception did not change the fail-closed release
scripts or create a passing manifest.

Version 0.9.16 was published the same way, at Jonathan's direction: built and
signed by `make package`, run through the gate's receipts that this Mac can
produce, and uploaded by hand in the order `scripts/publish_release.sh` uses
(draft release, assets, publish, then the `updates` feed). The controlled
performance budget and the system-uninstall receipt were not completed, so no
`release-verification.json` exists for it. Its
[release notes](https://github.com/JonathanRReed/JR-Bar/releases/tag/v0.9.16)
list the receipts that ran.

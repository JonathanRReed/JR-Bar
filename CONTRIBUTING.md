# Contributing to JR-Bar

JR-Bar is a personal project that happens to be public. Issues and pull
requests are welcome; there is no process beyond the checks below and a
clear description of what changed and why. Keep in mind what the software
touches: it edits other tools' hook configuration, reads private local
state, drives visible light, asks for macOS permissions, and ships as a
signed installer. Changes are reviewed with that in mind.

## Setup

An Apple silicon Mac on macOS 26 or newer, the Command Line Tools (Swift
6.2+, clang) and Python 3.12.

```sh
./scripts/bootstrap-dev.sh          # .venv with the pinned tools
make fast                           # lint, imports and the tests for what you changed, about 30 seconds
.venv/bin/python -m pytest tests    # the full Python suite, about five minutes
cd app && swift build && swift test # the Swift package
make package                        # the bundle, PKG and Sparkle archive (signs with what the keychain has)
```

`make test-full` runs the full Python suite too, on several cores, and records which
tests run which code. `make fast` then picks the tests that run the code you changed
since that run, and says what it left out: tests over its time budget, Swift, and new
code no test has run yet. It can also miss a change that reaches a test through data
rather than a call. So it answers quickly while you work, and the full suite still has
to pass before a merge.

The same three checks run in CI on every pull request and every push to main
([.github/workflows/tests.yml](.github/workflows/tests.yml)). Packaging,
hardware, permissions and notarization only happen on a real Mac.

Running the app from a checkout, against a checkout's daemon or the mock
daemon, is in [app/README.md](app/README.md). Install the result on your
own Mac with `make clean-install`; the Mac should be running the commit you
just made (`jrbar doctor` reports the daemon's commit).

## Where things live

[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md) has the three processes, who
owns which file on disk, and what the app decides on its own.

- `app/` is the Swift app. It owns every pixel and asks the daemon for
  every fact.
- `src/jrbar/` is the daemon. New behaviour lands as a protocol document
  or command in [docs/CORE-PROTOCOL.md](docs/CORE-PROTOCOL.md) first; the
  app never reads the daemon's files behind its back, except the
  read-only `latest.json` icon fallback while the daemon is down. Additive
  fields are free; `v` bumps only for incompatible changes. A new provider
  follows [Adding a provider](docs/NATIVE-PROVIDERS.md#adding-a-provider).
- `hook/` is the shim. Except the decide lane (`PermissionRequest`, held up
  to 50 s for a person's Approve or Deny) and the opt-in `--statusline
  --then` wrapper (3 s), it must never block a provider for more than
  250 ms, or lose a payload it could queue.
- `packaging/` builds and signs the bundle.

## Rules the checks cannot make

`make fast` checks what a machine can: secrets, dependency and Action
pins, doc links, protocol coverage, and the commit subject format (in CI,
for the pushed or pull-request commits). Its lints for real home paths in
tests, block-character meters, posted input and Dock preference writes
match common spellings, not every spelling. These are the rest.

1. Provider and system adapters emit typed facts; policy modules do no I/O;
   the daemon's main thread does no blocking work during a refresh.
2. Bursty sources use bounded latest-wins or explicitly ordered queues.
3. Every LEDS program, first-party or user-authored, passes the
   presentation compiler and the firmware parser before a strip or the
   Screen Bar sees it.
4. New settings fields need encoder, decoder, migration and schema-coverage
   tests, and a `SettingsKey` in the app if the app is to show them.
5. Tests use synthetic data: no real prompts, transcripts, account
   identifiers or private project names.
6. Dependency bumps are their own change.
7. Logs and UI copy carry product-owned reason codes, never server bodies,
   credentials, hostnames or user content.

## The SidePulse name

0.8 renamed everything. The `sidepulse` command and the `sidepulse.*` import
shim are gone. The `SIDEPULSE_*` environment variables remain as read-only
fallbacks for their `JRBAR_*` names (see
[Migrating from SidePulse](README.md#migrating-from-sidepulse)). Do not add
to them, and do not add new dual names.

## Pull requests

Describe the change, what it does when the thing it talks to is missing or
wrong (a provider is signed out, a strip is ejected, the daemon is down),
and how you checked it. Screenshots for anything visible. Keep one change
per pull request. Security and privacy reports go to the address in
[SECURITY.md](SECURITY.md), not to an issue.

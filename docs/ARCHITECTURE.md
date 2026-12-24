# JR-Bar architecture

Three processes, one direction of truth: the daemon owns every fact, the app
owns every pixel, and the shim only carries hook payloads. The wire contract
is [CORE-PROTOCOL.md](CORE-PROTOCOL.md); the Swift side is
[app/README.md](../app/README.md); bundle layout and signing are
[packaging/README.md](../packaging/README.md).

## The three processes

```text
 claude / codex / pi / …          (each provider's hook config)
        │ spawns per hook event
        ▼
 jrbar-hook  (C, ~3 ms)  ──frame──▶  ~/.local/state/jrbar/hook-ingress.sock
                         (no daemon: append to <provider>.pending.jsonl)
                                            │
                                            ▼
 jrbar-core core  (Python, headless)  ◀──NDJSON──▶  JR-Bar.app  (Swift)
   owns every fact                    core.sock       owns every pixel
   hooks, sessions, usage, devices,                   status item, panel, Screen Bar,
   escalation, power, peers, ingest                   Settings, Usage Center, Effect
                                                      Studio, Control Center, History,
   writes LEDS.LED to the Pro and Dot                 notifications, sounds, Sparkle
```

- **JR-Bar.app** (`app/`, Swift) is an accessory app. It supervises the
  daemon (`Contents/Helpers/jrbar-core.app/Contents/MacOS/jrbar-core core`,
  restarted with backoff), connects to `core.sock`, and sends a `command`
  for everything the person does. It never computes a fact it could ask the
  daemon for; the few things it decides itself are listed below.
- **jrbar-core** (`src/jrbar`, `python -m jrbar core` in a checkout) runs one
  serial event loop. It listens on `core.sock` (mode 0600, peer UID checked;
  privileged commands only from the app's connection, which proves a
  per-launch secret), refreshes on a 15 s timer plus every hook event, and
  pushes `state`, `lights` and `settings` documents. On any exit it writes
  `off` to every mounted strip. It imports no AppKit.
- **jrbar-hook** (`hook/jrbar-hook.c`) is what every provider config runs.
  It sends one frame to the ingress socket and exits 0. With no daemon
  listening it appends the payload to `<provider>.pending.jsonl`, which the
  daemon drains at start and every 30 s. It never blocks a provider for more
  than 250 ms, except the decide lane (a `PermissionRequest` held up to 50 s
  for a person's Approve or Deny) and the opt-in `--statusline --then`
  wrapper (3 s).

Session truth is the daemon's, built from hook events, the process registry
and liveness, Claude's `~/.claude/sessions/<pid>.json` files, and transcript
tails for providers whose hooks say too little. A session the daemon cannot
confirm is `stale`, shown as such, never silently dropped.

Outcomes are a separate record of what the person decided about finished work.
With tracking on, the daemon records each top-level local completion under its
session, and works out every total. Titles, projects and git evidence are read
when asked for and never stored with a record. The app reads sessions with
`outcomes_review` and sends answers with `outcomes_decide`. Both commands are
privileged. `jrbar outcomes` reads the same totals through the open
`outcomes_report` command, which never returns a title. The wire contract is in
[Outcomes](CORE-PROTOCOL.md#outcomes), and the person's page is
[user/outcomes.md](user/outcomes.md).

## Data on disk

| Path | Owner | What |
| --- | --- | --- |
| `~/.config/jrbar/settings.json` | daemon | settings (`AgentMonitorSettings`; every key the app edits goes through `set_setting`) |
| `~/.config/jrbar/integrations.json` | daemon | T3 Code and other optional integrations |
| `~/.config/jrbar/deck-controls.json` | daemon | Creator Micro 2 bindings and board settings |
| `~/.config/jrbar/effect-assignments.json` (+ sidecar) | daemon | Effect Studio assignments, active scene |
| `~/.config/jrbar/effect-packs/` | daemon | installed data-only effect packs |
| `~/.local/state/jrbar/core.sock` | daemon | the app ↔ daemon socket |
| `~/.local/state/jrbar/hook-ingress.sock` | daemon | the shim ↔ daemon socket |
| `~/.local/state/jrbar/<provider>.pending.jsonl` | shim | hook payloads queued while no daemon listened |
| `~/.local/state/jrbar/latest.json` | daemon | the last projected state (the app's offline fallback for the icon) |
| `~/.local/state/jrbar/usage-samples.json` | daemon | `(at, used_pct)` samples per provider window for the forecast |
| `~/.local/state/jrbar/usage-percent-history.sqlite3` | daemon | Per-instance quota observations. Migrates the earlier JSONL after a successful transaction. Retention deletes matching rows. |
| `~/.local/state/jrbar/outcomes.sqlite3` | daemon | Outcome tracking preferences, sessions, turn times and the person's answers. Mode 0600. Created when the person first turns tracking on. A damaged copy is deleted after 30 days, and the copy made before the conversion to sessions when retention runs out. |
| `~/.local/state/jrbar/app-state.json` | app | hooks-installed stamp, login-item marker, Screen Bar flag, icon style, and the Toys and Utilities state |
| `~/.local/state/jrbar/<provider>.jsonl`, `hook-ingress-rejections.jsonl`, `*.log` | daemon | the per-provider hook event ledgers, rejected hook frames, and logs |
| `~/.local/state/jrbar/row-checks.log` | daemon | what a check against the agents' own records would have changed, at most 256 KB, with no names, titles or paths. It changes nothing |
| `~/.local/state/jrbar/last-alive`, `daemon-gaps.json` | daemon | an empty file touched once a minute while the daemon runs, and the times it was not running while agents worked |
| `~/.local/state/jrbar/cloud-ingest.token` | daemon | bearer token for the loopback ingest listener |
| `~/.local/state/jrbar/activity-ledger.json` | daemon | the activity ledger behind "Since you left" and History |
| `~/Library/Application Support/JR-Bar/` | daemon | `operator-history.json` (behind its own retention consent). An older version may have left a `capacity-history.json`; nothing reads it |
| Keychain, service `com.jonathanreed.jrbar.provider.<id>` | daemon | provider secrets; nothing secret is written to a file |
| `~/.local/share/jrbar/` | installer | where `scripts/install-agents.sh` keeps a source install's `bin/jrbar-hook`; the old SidePulse copy is carried here by `migration.py` |
| `~/.claude/settings.json`, `~/.codex/config.toml`, `~/.gemini/config/hooks.json`, `~/.pi/agent/extensions/jrbar.ts`, … | providers | hook registrations JR-Bar writes and recognises (`install.py`) |

`XDG_CONFIG_HOME` / `XDG_STATE_HOME` move the first two trees;
`JRBAR_STATE_DIR` moves the sockets for tests and gives the installer's shim
probe a private state dir. Pre-rename SidePulse trees
are copied forward once by `migration.py` on first launch and recorded in
`~/.local/state/jrbar/migrated-from-sidepulse.json`. Failed scans leave the
marker absent so the next launch retries. Copies publish complete files without
replacing current files, and retries fill missing files in existing directories.
Config settings publish last so an interrupted copy does not block its own retry.

## What the app decides on its own

Everything not in this list comes from a daemon document.

- Panel geometry (`PanelLayout`), motion, keyboard handling, hover and
  selection.
- The Screen Bar's band geometry from the notch's auxiliary areas, and the
  raised-cosine blend between the eight samples (ported from the Python
  bar the app replaced).
- Which sound or banner an `event` earns (`EventPolicy`), notification
  permission, the ask banner's Approve / Deny actions (they send
  `answer_ask`).
- The status-item look, the usage ring's colour thresholds (amber at 80 %,
  red at 95 %), and the fallback icon state from `latest.json` while the
  daemon is away. That read is the one deliberate exception to "the app
  never reads the daemon's files": it is read-only, and only while the
  socket is down.
- Login item, whether a crash reopens the app (`app.lock`), Screen Bar on/off, the hooks-installed stamp
  (`app-state.json`), the Sparkle channel and window conveniences
  (`UserDefaults`).
- The Lighting page's small previews of each blend mode (a reading, not the
  compiler's output; the strip is the truth).

## Invariants worth keeping

- One process owns the ingress socket. The daemon refuses to start (exit 2)
  beside another JR-Bar, the old Python status bar included.
- Every program shown or written passes the presentation compiler and the
  firmware parser. Never emit `N:off` in an indexed LEDS segment; use
  `#000000`.
- `LEDS.LED` writes are atomic and coalesced; asks, failures and finite cues
  keep their own bounded queue slots so a burst cannot starve them.
- The Screen Bar is one band. There is never a per-LED segment.
- Settings writes are validated by the real loader, saved atomically, and
  a corrupt file is preserved for recovery rather than reset. The same holds
  for the stores of the person's own choices (effect assignments, mailbox
  preferences, acknowledged requests, cleared completions): a file that
  cannot be read is moved aside as `<name>.corrupt-<UTC stamp>` (newest three
  kept) before the store starts empty, and one bad row costs only itself.
- `settings.json` edited outside the daemon while it runs is adopted the
  next time the daemon saves a setting, if it parses and validates; what the
  daemon held is kept as `settings.json.replaced`. A save never overwrites an
  outside edit. A file that does not parse is looked at twice, one refresh
  apart, and only set aside (`settings.json.corrupt-<UTC stamp>`, newest three
  kept) if it did not change in between, so an editor's save in progress is
  not moved out from under it.
- `settings.json` and the activity ledger are flushed with `F_FULLFSYNC`,
  which survives a power cut; `fsync` alone only reaches the drive's cache on
  macOS. Hot paths (log lines, state files) keep the cheap flush.
- An outcome comes only from the person. A permission answer, an exit status or
  an agent's own claim never answers for them, and git evidence is only shown. Outcome records never appear in
  `state`, `settings`, `event` or `log` frames, the dashboard feed, peers,
  webhooks or `audit_export`.
- TCC grants belong to the signed `JR-Bar.app` identity. An ad-hoc or
  differently signed build is a different app to macOS.
- The hook shim fails open: it never blocks a provider for more than
  250 ms and never loses a payload it could queue.
- The app ignores unknown keys; the daemon ignores unknown command
  arguments. `v` is bumped only for incompatible changes.

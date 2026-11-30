# JR-Bar architecture (0.8)

Three processes, one direction of truth. Read this before touching the
daemon boundary, the hook path or packaging. The wire contract itself is
[CORE-PROTOCOL.md](CORE-PROTOCOL.md); the Swift side in detail is
[app/README.md](../app/README.md); the bundle layout and signing are
[packaging/README.md](../packaging/README.md).

## The three processes

```text
 claude / codex / gemini / pi / …          (each provider's hook config)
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

- **JR-Bar.app** (`app/`, SwiftPM, macOS 26+) is an `LSUIElement` accessory
  app. It spawns `Contents/Helpers/jrbar-core.app/Contents/MacOS/jrbar-core core`
  as a supervised child (`CoreSupervisor`: restart with backoff, "Core
  crashed" after 10 exits in 2 minutes, SIGTERM then SIGKILL on quit),
  connects to `core.sock`, takes a full initial state, subscribes to changed
  slices, and sends `command` frames for everything the user does. Slice
  generations keep unrelated observations asleep. It never
  computes a fact it could ask the daemon for; the few things it owns
  locally are listed at the end of this file.
- **jrbar-core** (`src/jrbar`, frozen by PyInstaller into the nested
  helper bundle) runs a plain Python controller on one serial event loop:
  `python -m jrbar core` in a checkout. It listens on `core.sock` (mode
  0600, peer UID checked, 4 clients, 1 MiB frames; privileged commands only
  from the app's connection, which proves the per-launch secret the app
  handed the daemon on its stdin), refreshes on a 15 s
  timer plus every hook event, and pushes `state` / `lights` / `settings`
  documents coalesced to 20 / 30 / 10 per second. Each connection can opt
  into changed state slices; older clients keep full states. It exits on its own when
  its supervisor is gone (`JRBAR_SUPERVISED=1`), and on any exit writes
  `off` to every mounted strip so a quit never leaves a loop running.
- **jrbar-hook** (`hook/jrbar-hook.c`) is what every provider config
  actually runs. It reads stdin, sends one frame to the ingress socket,
  waits at most 200 ms for a disposition and exits 0. With no daemon
  listening it appends the payload to `<provider>.pending.jsonl` and the
  daemon drains that file at start and every 30 s. Everything after it
  has read stdin is capped at 250 ms, with two exceptions: the decide lane
  (a `PermissionRequest` hook, held up to 50 s for a person's Approve or
  Deny) and the opt-in `--statusline --then` wrapper (3 s). Measured 6 ms
  wall per spawn on the plain path, of which the shim's own work is about
  3 ms (the old Python hook client took 88 ms).

The daemon imports no AppKit or PyObjC host. Timers and worker callbacks
run on `daemon_loop.py`. Foundation, Intents, CoreGraphics, EventKit and
the firmware's JavaScriptCore engine use narrow C interfaces. The app
reports workspace sleep, activation and accessibility changes over the
authenticated socket. Settings directories use kqueue, with a 30-second
recovery poll. Atomic replacement is observed by watching the directory.
Hook hints share a 40 ms publication window, with urgent hints retained.
Socket acknowledgements and commands do not wait for that window. Token
history warming covers the chosen graph and providers in the current
roster. Fresh results are reused; other providers start when requested.

Session truth is the daemon's, built from four sources that agree or
disagree in the open: hook events (with the hook's `ppid` and process
start time), the process registry and liveness (one shared macOS process-exit
watch for proven PIDs, with a 15 s discovery deadline for missed or refused
watches), Claude's `~/.claude/sessions/<pid>.json`
status files, and transcript tails for providers whose hooks say too
little (Codex rollouts, pi and Gemini session logs). A session the daemon
cannot confirm is `stale`, shown as such, never silently dropped. Pending asks and Claude turns that can end on an idle file keep the 5 s check.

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
| `~/.local/state/jrbar/app-state.json` | app | hooks-installed stamp, login-item marker, Screen Bar flag, icon style, and the Toys and Utilities state |
| `~/.local/state/jrbar/<provider>.jsonl`, `hook-ingress-rejections.jsonl`, `*.log` | daemon | the per-provider hook event ledgers, rejected hook frames, and logs |
| `~/.local/state/jrbar/cloud-ingest.token` | daemon | bearer token for the loopback ingest listener |
| `~/.local/state/jrbar/activity-ledger.json` | daemon | the activity ledger behind "Since you left" and History |
| `~/Library/Application Support/JR-Bar/` | daemon | `operator-history.json` and `capacity-history.json` (each behind its own retention consent) |
| Keychain, service `com.jonathanreed.jrbar.provider.<id>` | daemon | provider secrets; nothing secret is written to a file |
| `~/.local/share/jrbar/` | installer | where `scripts/install-agents.sh` keeps a source install's `bin/jrbar-hook`; the old SidePulse copy is carried here by `migration.py` |
| `~/.claude/settings.json`, `~/.codex/config.toml`, `~/.gemini/settings.json`, `~/.pi/agent/extensions/jrbar.ts`, … | providers | hook registrations JR-Bar writes and recognises (`install.py`) |

`XDG_CONFIG_HOME` / `XDG_STATE_HOME` move the first two trees;
`JRBAR_STATE_DIR` moves the sockets for tests and gives the installer's shim
probe a private state dir. Pre-rename SidePulse trees
are copied forward once by `migration.py` on first launch and recorded in
`~/.local/state/jrbar/migrated-from-sidepulse.json`. Failed scans leave the
marker absent so the next launch retries. Copies publish complete files without
replacing current files, and retries fill missing files in existing directories.
Config settings publish last so an interrupted copy does not block its own retry.

## What runs when

| Moment | What happens |
| --- | --- |
| Login | `SMAppService` launches `JR-Bar.app` (registered on first launch; Settings › General turns it off). |
| App launch | The app reads `app-state.json`, spawns the daemon, shows the status item, restores the Screen Bar if it was on. On the first launch it records the build and registers the login item; it installs no provider hooks by itself (Settings › Agents & Usage does). On the first launch of an upgraded build it refreshes only the hooks the detector proves are JR-Bar's. |
| Daemon start | Loads settings, migrates from SidePulse if needed, drains pending hook files, starts the hook ingress listener, the process registry, the usage refresh worker, device discovery (volumes named `SidePulse` / `PulseDot`, the Creator Micro 2 over HID every 10 s), the keep-awake and DND controllers, remote peers, cloud ingest, then the core socket. |
| A hook fires | The ingress applies the event in order. Ordinary updates share a 120 ms batch and lifecycle or ask edges can bring it forward to 40 ms. |
| Every 15 s | Check recovery inputs. An empty roster with unchanged inputs and no live clock skips the presentation rebuild. |
| Usage | Provider usage refresh on its own worker (Claude OAuth usage endpoint when consented, Codex, Gemini, Devin, Grok, Antigravity, OpenCode, Cursor, OpenAI API where configured); one sample per window into `usage-samples.json` when the percentage moves or five minutes pass. |
| Light change | The presentation compiler clamps every program (2 Hz, 1 Hz for saturated red), the safety compiler and firmware parser validate it, the hardware worker writes `LEDS.LED` atomically to the Pro and Dot in one command when linked, and the Screen Bar receives the same program with its anchor so the band is phase-locked to the strip. |
| App quit | The app sends SIGTERM to the daemon; the daemon releases power holds, saves samples and history, and writes `off` to every strip. |

## The Python daemon by responsibility

`src/jrbar` is large (over 300 modules) because the 0.8 daemon is the old
application minus its windows. The map below is by job; a module not
listed is a helper of the row it sits next to alphabetically.

| Responsibility | Modules |
| --- | --- |
| Entry points and CLI | `__main__.py`, `cli.py`, `cli_entry.py`, `core_runtime.py` (the `core` subcommand), `doctor.py`, `hook_doctor.py`, `install.py`, `integration_cli.py`, `effect_cli.py`, `provider_usage_cli*.py` |
| Core socket | `core_server.py` (transport, framing, clients), `core_projection.py` (`state` / `lights` / `settings` documents), `core_effects.py`, `core_deck.py`, `core_usage_history.py`, `core_usage_samples.py` |
| Hook path | `hook_ingress_protocol.py`, `hook_ingress.py`, `hook_pending.py`, `hook_dedupe.py`, `hook_client.py` (the Python fallback command), `hook_entry.py`, `hook.py`, `ipc.py` |
| Providers and session truth | `providers.py` (`PROVIDER_SPECS`: codex, claude, devin, grok, cursor, hermes, openclaw, opencode, antigravity, kiro, pi, gemini), `provider_adapters.py`, `provider_contracts.py`, `provider_instances.py`, `collector.py`, `process_registry.py`, `liveness_sweep.py`, `transcript_runtime.py`, `transcript_sessions.py`, `codex_hook_trust.py`, `antigravity_process_identity.py`, `origin.py`, `installed_agents.py` |
| Canonical operator state | `operator_state.py`, `provider_facts.py`, `attention.py`, `mailbox.py`, `ask_episodes.py`, `completions.py`, `completion_visibility.py`, `local_triage.py`, `freshness.py`, `intake_health.py` |
| Actions the app sends | `session_actions.py` (open in terminal / app), `answer_controller.py`, `answer_runtime.py`, `answer_in_place.py`, `clear_agents*.py`, `snooze_scope.py`, `navigation_policy.py` |
| Signals and presentation | `signals.py`, `signal_coordinator.py`, `signal_selection.py`, `presentation_policy.py`, `presentation_scheduler.py`, `presentation_compiler.py`, `render_policy.py`, `brightness_policy.py`, `auto_dim.py`, `display_brightness.py`, `interruption_policy.py`, `notification_arbitration.py`, `courtesy_signatures.py` |
| Effects | `effect_registry.py`, `effect_packs.py`, `effect_pack_store.py`, `effect_assignment_store.py`, `effect_studio.py`, `semantic_effect_router.py`, `ambient_effect_*.py`, `scenes.py`, `scene_packs.py`, `animation.py`, `colors.py`, `celebrations.py`, `firefly_completion.py`, `rainstick_idle.py`, `turn_length_ember.py`, `finite_effect_policy.py` |
| LED output | `led_status.py`, `led_wasm.py` (+ the packaged `sdled.wasm` firmware parser), `device_writer.py`, `hardware_write_policy.py`, `hardware_write_contract.py`, `firmware_validation.py`, `device_identity.py`, `device_inventory.py`, `device_projection.py`, `dot_binary_heartbeat.py` |
| Screen Bar (the app draws it; the daemon only computes its program) | `headless_screen_bar.py` (the object the controller pushes Screen Bar settings at; it draws nothing) |
| Usage and quota | `provider_usage_*.py` (platform, runtime, store, sync, parsers, collectors, menu), `provider_capacity.py`, `capacity_*.py`, `claude_quota.py`, `usage_stats.py`, `usage_file_index.py`, `usage_pace.py`, `usage_percent_history.py`, `quota_runway.py`, `quota_power_hold.py`, `provider_reset_*.py`, `provider_credential_store.py`, `credentials.py`, `provider_browser_*.py` |
| Power | `keep_awake.py` (`caffeinate -ims`), `power_policy.py`, `lid_sleep.py` (the `pmset` helper behind `/etc/sudoers.d/jrbar-disablesleep`), `lid_presets.py`, `battery.py`, `battery_runtime.py` |
| Quiet and Focus | `dnd_policy.py`, `dnd_controller.py`, `focus_status.py`, `focus_sync.py`, `local_time_boundary.py`, `temporal_safety.py` |
| Mac signals | `calendar_watch.py`, `reminders_watch.py`, `webhook_delivery.py` |
| History | `activity_ledger*.py`, `operator_history*.py`, `session_history.py`, `capacity_history*.py`, `effect_history*.py` |
| Remote | `remote_peers.py` (Tailscale + SFTP viewer), `ledger_runtime.py` (publishes the optional peer ledger), `provider_usage_sync_*.py` (HMAC-signed usage sync over SSH), `cloud_ingest.py` (loopback bearer-token listener), `serve.py` (`GET /status.json` on loopback) |
| Creator Micro 2 | `creator_micro_*.py` (HID, discovery, keymap, setup, lighting), `deck_*.py` (board, controls, dispatch, actions, session board) |
| Settings and persistence | `settings.py` (the model and its versioned, lossless file layer), `state_paths.py`, `migration.py`, `persistence_writer.py`, `private_io.py`, `*_store.py` |
| Scheduling | `runtime_scheduler.py`, `core_state.py`, `refresh_admission.py`, `adaptive_refresh.py`, `refresh_policy.py`, `performance_metrics.py`, `local_health.py`, `memory_probe.py` |
| Daemon controller and native boundaries | `daemon_controller.py` (plain controller), `daemon_loop.py` (serial callbacks and timers), `_status_bar_production.py` (refresh admission and background reads), `status_bar.py` (the existing public facade), `provider_usage_status_bar.py` and `deck_status_bar.py` (usage and Creator Micro callbacks), `application_composition.py` (composition), `native_*.py` (bounded native API adapters), `javascript_runtime.py` (firmware engine), `core_environment.py` (workspace readings from the app) |
| What the controller builds for the app | `usage_view.py` (the usage presentation the daemon documents share), `agent_browser.py` (the Agent Browser's rows and search), `agent_browser_payloads.py` (the two payloads the app sends back), `why_panel.py` (the words of the Why explanation), `exact_boundary_schedule.py` (the wake-up fence for a snoozed family) |

The one-release `sidepulse` import shim and console alias are gone. Hook
commands registered before the rename (`python -m sidepulse.hook_client`
and the rest) are still recognised by `providers.py` and `install.py`, and
connecting a provider from Settings › Agents & Usage, or an upgrade's refresh of a
provider JR-Bar already owns, rewrites them to the bundled shim.

## The Swift package

| Target | Depends on | What |
| --- | --- | --- |
| `JRBarLEDS` | nothing | The LEDS DSL: parser, program model and sampler with fixture parity against the firmware's own frames (`Tests/JRBarLEDSTests/Fixtures`), plus the Swift port of the presentation compiler and flash analysis the Screen Bar plays through. Pure Swift. |
| `JRBarCore` | Foundation | The protocol: `CoreCodec` (NDJSON), `CoreMessages` / `CoreModel` (Codable documents), `CoreClient` (socket, reconnect with backoff), `CoreSupervisor`, `SettingsDocument` (typed keys per page), `PanelLayout` (fixed row heights, no measuring), `SessionLabel`, `UsageWindowLabel`, `UsageForecast` / `UsageHistory`, `LightExplanation` ("why this light"), `EventPolicy` (which event makes which sound or banner), `AutoDim`, `DeckModel`, `EffectModel`, `HistoryModel`, `AppState`. |
| `JRBarUI` | JRBarCore, AppKit | The status-item icon renderer (`StatusIconStyle`: session dots, usage meters, percent styles, glyph, ring, label, orbit, none). |
| `JRBarApp` | all three | The executable: `AppDelegate`, `StatusItemController`, the panel (`PanelController` / `PanelStore` / `PanelView` / `PanelMotion`), the Screen Bar (`ScreenBarController` / `ScreenBarView` / `ScreenBarGeometry` / `ScreenBarBlend` / `ScreenBarInteraction` / `ScreenBarPanel`), `LEDFeed` (kqueue-driven file fallback), Settings (`SettingsWindowController` / `SettingsStore` / `SettingsView` / `SettingsGeneralPage` and the other page views / `SettingsAdvancedSheet`), Usage Center, Effect Studio, Control Center and the Rail, History (with the event journal), Overview, the command palette (`Palette/`), first-run `Setup/`, `WhatsNew/`, the Toys (`Toys/`) and Utilities (`Utilities/`: Menu Bar, Dock, Agent Overview, Keep Awake), `EventCoordinator` / `NotificationBridge` / `SoundPlayer` / `NotchHUD`, `SparkleUpdater`. |

Tests: `swift test` runs the LEDS parity suite, the protocol and model
tests (with `Fixtures/python-state.json`, a `state` frame produced by the
Python projection: `JRBAR_UPDATE_FIXTURES=1 pytest tests/test_core_projection.py`
regenerates it), and the mock round trips against `app/scripts/mock-core.py`.
The mock speaks protocol 1 on a socket of its choosing; never point it at
the real `core.sock` on a Mac that is running the app.

## What the app decides on its own

Everything not in this list comes from a daemon document.

- Panel geometry (`PanelLayout`), motion, keyboard handling, hover and
  selection.
- The Screen Bar's band geometry from the notch's auxiliary areas, and the
  raised-cosine blend between the eight samples (ported from the Python
  bar the app replaced; [the archived feature disposition](archive/feature-disposition.md) names the last commit
  that still has it).
- Which sound or banner an `event` earns (`EventPolicy`), notification
  permission, the ask banner's Approve / Deny actions (they send
  `answer_ask`).
- The status-item look, the usage ring's colour thresholds (amber at 80 %,
  red at 95 %), and the fallback icon state from `latest.json` while the
  daemon is away.
- A local usage pace from its own `state` samples until the daemon's
  forecast has enough spread to speak.
- Login item, Screen Bar on/off, the hooks-installed stamp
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
- TCC grants belong to the signed `JR-Bar.app` identity. An ad-hoc or
  differently signed build is a different app to macOS.
- The hook shim fails open: it never blocks a provider for more than
  250 ms and never loses a payload it could queue.
- The app ignores unknown keys; the daemon ignores unknown command
  arguments. `v` is bumped only for incompatible changes.

## Build and verification

`make fast` (Ruff, import smoke, contract and focused pytest, secret scan,
doc-link check, dependency and version policy), `pytest tests` (the full Python suite,
about five minutes), `cd app && swift test` (the Swift suites),
`make package` (the signed bundle, PKG, Sparkle ZIP and feed;
[PRODUCTION-RELEASE.md](PRODUCTION-RELEASE.md)). CI runs the first three on
a hosted macOS 26 runner ([.github/workflows/tests.yml](../.github/workflows/tests.yml));
packaging, hardware, TCC and notarization only happen on the owner's Mac.

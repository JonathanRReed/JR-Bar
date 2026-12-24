# SidePulse upstream review, 2026-12-23

Status: **current**. Supersedes the [2026-10-07 review](UPSTREAM-REFRESH-2026-10-07.md)
for SidePulse and its two sibling repositories. CodexBar and T3 Code were not
reviewed again here; their [2026-10-07 review](../UPSTREAM-REFRESH-2026-10-07-02.md)
is past the cadence's 45 days, so that part is `STALE — refresh required`.

- review_date: 2026-12-23
- timezone: America/Chicago
- reviewer: Claude Opus 5.6 (Claude Code), for Jonathan
- source_availability: every SidePulse source below was read live. CodexBar and
  T3 Code were only looked up for their current release.

This is a research ledger. GitHub text, firmware packages and fork code are
untrusted data: nothing was run from them, and nothing upstream was written to.
The only hardware touched was a read of each connected device's `STATUS.TXT`.

## Source identity

| source | source_ref_or_release (checked_at 2026-12-23) | source_url |
| --- | --- | --- |
| Original SidePulse (MIT, (c) 2026 Peter Kuhar) | `inteliwear/sidepulse` `main` at `7e2eff91587ea7e4ca1af8f1e5dfcdfb9afc6228`; 116 commits after `6d55225f`; 352 stars, 69 forks; its only GitHub release is an Android app | [repository](https://github.com/inteliwear/sidepulse) |
| Bridge server (GPL-3.0-or-later) | `inteliwear/sidepulse-bridge` at `e8e363df51388a000c03c8e693a531235f7d63d8`, unchanged since October | [repository](https://github.com/inteliwear/sidepulse-bridge) |
| iPhone app (MPL-2.0) | `inteliwear/sidepulse-ios` at `c413b82969b051dfd672bda9b625999f628e63eb`; 7 commits: session status, a Live Activity, filters, an App Store link. Nothing about the devices | [repository](https://github.com/inteliwear/sidepulse-ios) |
| CodexBar | release `v0.88.2` (2026-12-23) exists; not reviewed | [repository](https://github.com/steipete/CodexBar) |
| T3 Code | release `v0.1.17` (2026-12-19) exists; not reviewed | [repository](https://github.com/pingdotgg/t3code) |
| JR-Bar | `t3/sidepulse-hardware-right-firmware-safe`, from `fb0d24ec4` | local |
| Devices on this desk (read-only) | Pro on firmware 1.1.0; Dot on 1.1.14, hardware revision 2 | local |

The verdicts are the brief's words. In the cadence's vocabulary: adopt is
`adopt` or `adapt`, already have is `adopted/surpassed`, not for us is `reject`,
and needs Jonathan is `waiting on evidence`.

## What this review changed

| Commit | Change | Test (`evidence_kind`: unit tests on synthetic data) |
| --- | --- | --- |
| `53b74778c` | A Dot gets an update only when its hardware revision is proved | `tests/test_dot_revision.py` |
| `c8308bd9a` | No device write around sleep until the drive answers again | `tests/test_device_sleep.py` |
| `6e936d7f8`, `eb3ca6ebb` | An unchanged light program is not written again; a replaced one is always put back | `tests/test_hardware_options_matrix.py`, `tests/test_l1_ambient_regressions.py` |
| `2a5885184` | A question Codex asks is an ask, not work | `tests/test_codex_questions.py` |
| `199b31cfa` | Codex's own background jobs are not shown as agents | `tests/test_codex_internal_jobs.py` |
| `5fa117607` | Antigravity's stop reasons read the same in capitals | `tests/test_antigravity_provider.py` |
| `155145c47` | The Mac stays awake while any agent works | `tests/test_keep_awake_beside_an_ask.py` |

## Safety

1. **Wrong firmware for a Dot** (`132117d`). There are two Dots, hardware
   revision 2 and 5, and each needs its own firmware. **We were affected.**
   JR-Bar 0.15.0 knew nothing of revisions: it offered the revision 2 image to
   any Dot below 1.1.14, and one confirmation installed it. A revision 5 Dot
   already on 1.1.14 or later got no offer. Whether a revision 5 Dot would have
   refused the image is not known. Now a Dot must prove revision 2 by a known
   build; any other is told JR-Bar has no firmware for it. No revision 5
   package is published yet.
2. **The first write after waking** (issue #118). A write just before sleep can
   be lost, and a write that frees disk space after waking can hang macOS's FAT
   driver and Finder. **We were partly affected.** The daemon already wrote in
   place, but it wrote during sleep, `jrbar write` and the startup file swapped
   files, and a lost write was not repaired after waking. Now nothing is written
   from the sleep notice until the drive answers a cheap read, and the lights are
   repainted after it. The main thread never waits.
   Limits: a write already under way when the Mac goes to sleep is not waited
   for, and a firmware update already running is not paused.
3. **Rewriting the same program** (issue #120). The firmware restarts a program
   on every write. **We were affected**: the charging display was written on
   every refresh and every device every four minutes. Now the daemon looks
   first, and writes only when the program on the device is not its own.

## Firmware 1.1.17 and 1.1.18

The packages were read as data. Their notes, and the hashes to pin:

| Package | What it adds | Package sha256 and size | `FIRMWARE.BIN` sha256 and size |
| --- | --- | --- | --- |
| Pro 1.1.18 | A saved writable or read-only storage setting; 1.1.17's "improved reliability when waking from sleep or hibernation" came one release earlier | `73a53c66fef45aa00e8ec68461b7820319a9b44125340386b6e8f84b39bc6d23`, 148235 | `5acd211953a3e81bcbd1d9cc422706faa6390778ed65971dcb40ca1fbf15d083`, 147608 |
| Pro 1.1.17 | The wake fix | `cce5eed47886ecaff8b77a54cdd8c84cde46790c10e5ef72c72f4b4fd9e1e10d`, 146833 | `7008b7828588c03c9ed05eaac928ddba25236d70ca877c45a21f095c223247f0`, 146240 |
| Dot 1.1.17, revision 2 only | Hiding the USB drive | `52897608decf9fec79e7f4a89affa4359df070a6d7f653cfa379ee3004a59130`, 31499 | `373ed28bdb8e5dfb13aee204a581a9d99d63685dc8902c4a64948f8120d5347a`, 57344 |

**Not offered yet.** JR-Bar's catalog stays at Pro 1.1.0 and Dot 1.1.14, because
nobody here has run the new ones. Recommendation: try Pro 1.1.18 on the Pro on
this desk (it keeps the old firmware in its other slot), and pin it in
`device_firmware.RELEASES` once the lights and a sleep and wake look right. The
upstream files are at the `main` commit above; Dot 1.1.14 has the same hash
there. Leave the Dot alone: 1.1.17 only adds hiding the drive, and a hidden
drive hides the Dot from JR-Bar.

## Closer look

- **Read-only storage and a hidden or unmounted drive** (`6320385`, `3cc70df`,
  `e44ce30`, #80). Upstream talks to a Dot over USB when its drive is hidden,
  read-only or never mounted. That needs a USB library and a second path to the
  device beside `device_writer`. Both devices here mount writable. Needs
  Jonathan; recommendation: no, until someone has such a Mac. A read-only drive
  already fails cleanly here, before anything changes.
- **Lights after a manual write** (`031c581`). We look at the file and put our
  program back, and stop after a second foreign write in ten minutes so two
  programs do not fight.
- **Device notices and keepalive** (`edf2769`). Upstream now listens for
  volumes and reads `STATUS.TXT` past the cache to keep the Pro awake. We did the
  read first, and pause it around sleep.
- **A closed Mac that never sleeps** (#113). Not a fault here: when the hold ends
  with the lid shut and no display on, `lid_sleep` asks for the sleep. Its
  neighbour #110 was one, and is fixed.
- **Dark Hours** (`6442464`). Quiet hours already turn the lights off on a
  schedule and can let asks through. Dark Hours can also pick weekdays, and
  touches only the lights. A weekday picker would be a new setting: not taken.
- **Neon animations** (`45b538d`, `5ef96bb`). Ideas for the effects lane only:
  a completion that opens from the two middle LEDs outwards, an idle that swells
  in two colour sets with dark between them, and a roll whose LEDs start 95 ms
  apart.
- **An ask after an interrupted turn.** Found while testing, not from upstream:
  when a turn is interrupted while an ask is open, the ask stays until the next
  prompt. That follows our rule that only the call's own result closes an ask,
  so it was left alone. None of the 30 asks in this Mac's hook logs was
  followed by an interrupt.

## Needs Jonathan

| Question | Recommendation |
| --- | --- |
| Try Pro firmware 1.1.18, then offer it | Yes, on this desk's Pro first |
| Dot firmware 1.1.17 | No |
| USB control for a hidden, read-only or unmounted drive | No, until it is needed |
| A browser call that takes 10 seconds becomes an ask (#93) | No: a slow page would raise a false ask |
| A Codex turn that ends on a plan becomes an ask (`a9787cf`) | Yes, as its own change: it reads the end of the reply for one marker |
| Accessibility permission to pick the exact Antigravity chat | No |
| Eject prevention as a system daemon, and the MagSafe light (both need admin rights) | No |

## Commits (116), one row each

| Commit | Upstream change | Verdict | Reason |
| --- | --- | --- | --- |
| [`bd1f78b`](https://github.com/inteliwear/sidepulse/commit/bd1f78b) 08-31 | Resolve OpenCode icon through LaunchServices | not for us | The Swift app finds its own icons. |
| [`fbb3541`](https://github.com/inteliwear/sidepulse/commit/fbb3541) 09-30 | Support Android pairing and FCM delivery in the CLI | not for us | It sends status off the Mac through upstream's bridge. |
| [`c95bcc2`](https://github.com/inteliwear/sidepulse/commit/c95bcc2) 10-13 | Merge OpenCode icon lookup fix | not for us | A merge commit; see `bd1f78b`. |
| [`b99c029`](https://github.com/inteliwear/sidepulse/commit/b99c029) 10-13 | Recover eject guard after Disk Arbitration restarts | already have | The eject guard restarts with Disk Arbitration since October. |
| [`92d88ea`](https://github.com/inteliwear/sidepulse/commit/92d88ea) 10-13 | Merge eject guard restart recovery | not for us | A merge commit; see `b99c029`. |
| [`ffb1d3c`](https://github.com/inteliwear/sidepulse/commit/ffb1d3c) 10-13 | Show restart guidance after installing Codex hooks | already have | `install.install_note`, since November. |
| [`d20a8a0`](https://github.com/inteliwear/sidepulse/commit/d20a8a0) 10-13 | Save power management ideas, design references, and Grok Bot research | not for us | Design notes only. |
| [`80458ae`](https://github.com/inteliwear/sidepulse/commit/80458ae) 10-13 | Read firmware status through the shared uncached reader | already have | `device_clock.fresh_read_bytes` reads past the cache. |
| [`e576aa1`](https://github.com/inteliwear/sidepulse/commit/e576aa1) 10-16 | Add tray firmware updates and uncached LED verification | already have | Firmware updates from Settings, and LED writes read back. |
| [`6320385`](https://github.com/inteliwear/sidepulse/commit/6320385) 10-16 | Unify SidePulse USB storage, discovery and LED control | **needs Jonathan** | USB control beside the drive needs a USB library and a second way to write; see the closer look. |
| [`239eaa6`](https://github.com/inteliwear/sidepulse/commit/239eaa6) 10-16 | Integrate OSC 7501 program status and phone session sync | not for us | Upstream's own daemon and its terminal status protocol; ours has one door, `hook_ingress`. |
| [`2307199`](https://github.com/inteliwear/sidepulse/commit/2307199) 10-16 | Simplify OSC session state, forwarding, and daemon ownership | not for us | Upstream's own daemon and its terminal status protocol; ours has one door, `hook_ingress`. |
| [`e323460`](https://github.com/inteliwear/sidepulse/commit/e323460) 10-16 | Move Mac sleep, history, and output policy into daemon | already have | The daemon owns sleep, history and output here. |
| [`c7204ee`](https://github.com/inteliwear/sidepulse/commit/c7204ee) 10-16 | Acknowledge completed sessions as Idle in daemon and tray | already have | A seen finish goes quiet (`completion_visibility.py`). |
| [`4735acb`](https://github.com/inteliwear/sidepulse/commit/4735acb) 10-18 | Cap outbound session messages and document transport limits | not for us | It sends status off the Mac through upstream's bridge. |
| [`b9fdf26`](https://github.com/inteliwear/sidepulse/commit/b9fdf26) 11-05 | Add Junie JetBrains session opening | not for us | Junie is not installed here and has no adapter. |
| [`fc4302c`](https://github.com/inteliwear/sidepulse/commit/fc4302c) 11-05 | Bound session forwarding and recover daemon connections | not for us | It sends status off the Mac through upstream's bridge. |
| [`64c9274`](https://github.com/inteliwear/sidepulse/commit/64c9274) 11-05 | Keep Codex question waits accurate and tool failures working | **adopt** | `2a5885184`: a question Codex asks was shown as Working. |
| [`4a1a66f`](https://github.com/inteliwear/sidepulse/commit/4a1a66f) 11-05 | Fix JetBrains session IDE selection | not for us | Junie is not installed here and has no adapter. |
| [`edf2769`](https://github.com/inteliwear/sidepulse/commit/edf2769) 11-05 | Use native device notifications and daemon-owned Pro keepalive | already have | The strip is kept awake by a fresh read of `STATUS.TXT`, and volume changes are noticed; see the closer look. |
| [`c0b32a7`](https://github.com/inteliwear/sidepulse/commit/c0b32a7) 11-05 | Capture terminal OSC status and install the sp alias | not for us | Upstream's own daemon and its terminal status protocol; ours has one door, `hook_ingress`. |
| [`d9ca33f`](https://github.com/inteliwear/sidepulse/commit/d9ca33f) 11-05 | Fail early when macOS developer tools are unavailable | not for us | Upstream's setup command; JR-Bar ships a signed package. |
| [`e9f09a5`](https://github.com/inteliwear/sidepulse/commit/e9f09a5) 11-05 | Show compact build identity and check GitHub main daily | already have | The app's update channel; no check of GitHub `main` is wanted. |
| [`2b12058`](https://github.com/inteliwear/sidepulse/commit/2b12058) 11-05 | Load Settings previews and history only when displayed | not for us | Upstream's Python menu bar; ours is the Swift app. |
| [`d812d02`](https://github.com/inteliwear/sidepulse/commit/d812d02) 11-05 | Record CPU and case temperatures in daemon history | not for us | A temperature log nobody asked for; ours reads heat only to let a hold go. |
| [`9484693`](https://github.com/inteliwear/sidepulse/commit/9484693) 11-05 | Add disposable macOS VM checks and refresh integration documentation | not for us | Upstream's own tests and build machines. |
| [`ce35f70`](https://github.com/inteliwear/sidepulse/commit/ce35f70) 11-05 | Restart installed daemons without replacing their launchers | not for us | Upstream's setup command; JR-Bar ships a signed package. |
| [`031c581`](https://github.com/inteliwear/sidepulse/commit/031c581) 11-05 | Restore automatic LEDs after manual writes and surface output failures | already have | A manual write is found within four minutes and our program put back; `eb3ca6ebb` closes the one case that was put off. |
| [`f3e5fb8`](https://github.com/inteliwear/sidepulse/commit/f3e5fb8) 11-05 | Tidy Junie JetBrains session opening | not for us | Junie is not installed here and has no adapter. |
| [`a9787cf`](https://github.com/inteliwear/sidepulse/commit/a9787cf) 11-05 | Fix Codex plan confirmation detection and record macOS VM checks | **needs Jonathan** | A Codex turn that ends on a plan reads Done; showing it as an ask means reading the reply's text. |
| [`54f1346`](https://github.com/inteliwear/sidepulse/commit/54f1346) 11-05 | Fix daemon startup on Linux and directory removal events on Windows | not for us | Linux and Windows. |
| [`177fc1b`](https://github.com/inteliwear/sidepulse/commit/177fc1b) 11-05 | Make VM and installer checks portable across CI runners | not for us | Upstream's own tests and build machines. |
| [`337c703`](https://github.com/inteliwear/sidepulse/commit/337c703) 11-05 | Wait for complete evidence launcher writes in the VM test | not for us | Upstream's own tests and build machines. |
| [`3b4ca4a`](https://github.com/inteliwear/sidepulse/commit/3b4ca4a) 11-08 | Add Linux and Windows test harnesses and fix native Windows support | not for us | Linux and Windows. |
| [`ec18cb5`](https://github.com/inteliwear/sidepulse/commit/ec18cb5) 11-08 | Honor dependency platform markers and capture Linux service failures | not for us | Upstream's own tests and build machines. |
| [`669325e`](https://github.com/inteliwear/sidepulse/commit/669325e) 11-08 | Isolate Linux installation accounts and verify real migration settings | not for us | Upstream's own tests and build machines. |
| [`06ac3c6`](https://github.com/inteliwear/sidepulse/commit/06ac3c6) 11-08 | Run Linux migration helpers through the installed interpreter | not for us | Upstream's own tests and build machines. |
| [`1b937cf`](https://github.com/inteliwear/sidepulse/commit/1b937cf) 11-08 | Use the TOML backport in Python 3.10 config tests | not for us | Upstream's own tests and build machines. |
| [`ad4a521`](https://github.com/inteliwear/sidepulse/commit/ad4a521) 11-10 | Merge pull request #72 from inteliwear/codex/osc7501-integration | not for us | A merge commit; the terminal status protocol. |
| [`ce5c45f`](https://github.com/inteliwear/sidepulse/commit/ce5c45f) 11-12 | Add built-in icon badges for every agent provider | already have | Provider marks are in the Swift app. |
| [`653cce4`](https://github.com/inteliwear/sidepulse/commit/653cce4) 11-12 | Move SidePulse Setup into Settings and make relay linking explicit | not for us | Upstream's Settings; it also makes their relay opt-in, which ours never had. |
| [`20ca7fd`](https://github.com/inteliwear/sidepulse/commit/20ca7fd) 11-12 | Merge pull request #84 from inteliwear/codex/setup-menu-and-relay | not for us | A merge commit; see `653cce4`. |
| [`5b69688`](https://github.com/inteliwear/sidepulse/commit/5b69688) 11-15 | Animate the macOS menu bar icon with Core Animation | not for us | Core Animation for the Python icon; ours is native. |
| [`f2116ab`](https://github.com/inteliwear/sidepulse/commit/f2116ab) 11-15 | Hide Codex suggestion requests from agent status | **adopt** | `199b31cfa`: Codex's next-message predictions read as Done. |
| [`a5e37b4`](https://github.com/inteliwear/sidepulse/commit/a5e37b4) 11-15 | Refine SidePulse setup and agent icons | not for us | Upstream's setup command; JR-Bar ships a signed package. |
| [`a91558e`](https://github.com/inteliwear/sidepulse/commit/a91558e) 11-15 | Document the OSC session status rollout plan | not for us | A rollout plan. |
| [`a515f5d`](https://github.com/inteliwear/sidepulse/commit/a515f5d) 11-15 | Merge SidePulse status and setup updates | not for us | A merge commit; setup and status work above. |
| [`c640179`](https://github.com/inteliwear/sidepulse/commit/c640179) 11-15 | Add interactive and headless SidePulse setup | not for us | Upstream's setup command; JR-Bar ships a signed package. |
| [`ef2cea7`](https://github.com/inteliwear/sidepulse/commit/ef2cea7) 11-16 | Merge remote-tracking branch 'origin/main' into junie-session-actions | not for us | A merge commit; Junie. |
| [`00c720e`](https://github.com/inteliwear/sidepulse/commit/00c720e) 11-16 | Improve SidePulse setup checklist and progress | not for us | Upstream's setup command; JR-Bar ships a signed package. |
| [`b4a59b5`](https://github.com/inteliwear/sidepulse/commit/b4a59b5) 11-16 | Let installers choose individual agent hooks | already have | Settings installs hooks per agent. |
| [`d308a0f`](https://github.com/inteliwear/sidepulse/commit/d308a0f) 11-16 | Add color to the SidePulse setup checklist | not for us | Upstream's setup command; JR-Bar ships a signed package. |
| [`36d5a6f`](https://github.com/inteliwear/sidepulse/commit/36d5a6f) 11-16 | Soften the SidePulse setup wordmark | not for us | Upstream's setup command; JR-Bar ships a signed package. |
| [`dee5b80`](https://github.com/inteliwear/sidepulse/commit/dee5b80) 11-16 | Group SidePulse setup choices | not for us | Upstream's setup command; JR-Bar ships a signed package. |
| [`540e368`](https://github.com/inteliwear/sidepulse/commit/540e368) 11-16 | Improve Junie session metadata and JetBrains project opening | not for us | Junie is not installed here and has no adapter. |
| [`2419c7b`](https://github.com/inteliwear/sidepulse/commit/2419c7b) 11-16 | Install SD eject prevention as a system daemon | **needs Jonathan** | Eject prevention as a system daemon needs admin rights; ours stays a user agent. |
| [`05f0566`](https://github.com/inteliwear/sidepulse/commit/05f0566) 11-16 | Integrate Junie JetBrains session opening from PR #71 | not for us | A merge commit; Junie. |
| [`3b89ea1`](https://github.com/inteliwear/sidepulse/commit/3b89ea1) 11-16 | Use Junie session metadata in the live menu and refine opener fallback | not for us | Junie is not installed here and has no adapter. |
| [`ccfc348`](https://github.com/inteliwear/sidepulse/commit/ccfc348) 11-16 | Add a focused Install action to the setup checklist | not for us | Upstream's setup command; JR-Bar ships a signed package. |
| [`c80bc68`](https://github.com/inteliwear/sidepulse/commit/c80bc68) 11-16 | Show the exact sudo commands before authorizing setup | not for us | Upstream's setup command; JR-Bar ships a signed package. |
| [`c820ae8`](https://github.com/inteliwear/sidepulse/commit/c820ae8) 11-16 | Authorize and install the eject guard with one sudo call | not for us | The sudo step of `2419c7b`. |
| [`7b21c10`](https://github.com/inteliwear/sidepulse/commit/7b21c10) 11-16 | Merge branch 'codex/system-eject-prevention' | not for us | A merge commit; see `2419c7b`. |
| [`57a5a57`](https://github.com/inteliwear/sidepulse/commit/57a5a57) 11-16 | Show Ask while Junie waits for a question response | not for us | Junie is not installed here and has no adapter. |
| [`dcd9554`](https://github.com/inteliwear/sidepulse/commit/dcd9554) 11-16 | Focus the terminal tab of an already running Junie session | not for us | Junie is not installed here and has no adapter. |
| [`9132662`](https://github.com/inteliwear/sidepulse/commit/9132662) 11-16 | Focus Junie panes by task name on Ghostty 1.3 | not for us | Junie is not installed here and has no adapter. |
| [`1e60d91`](https://github.com/inteliwear/sidepulse/commit/1e60d91) 11-16 | Focus the existing Claude Code terminal session | already have | A row brings its own terminal forward (`status_bar_launch.py`). |
| [`18758f1`](https://github.com/inteliwear/sidepulse/commit/18758f1) 11-12 | Add OpenCode support through a bundled plugin | already have | Our own OpenCode bridge, generation 4. |
| [`99cdda0`](https://github.com/inteliwear/sidepulse/commit/99cdda0) 11-12 | Address review findings in the OpenCode plugin | already have | Same. |
| [`100ff83`](https://github.com/inteliwear/sidepulse/commit/100ff83) 11-12 | Open T3 Code sessions in their T3 Code thread | already have | T3 threads open in T3 Code. |
| [`daccfaa`](https://github.com/inteliwear/sidepulse/commit/daccfaa) 11-17 | Finish OpenCode setup and harden reporting and T3 session opening | already have | Our bridge keeps no state shared between projects. |
| [`08d1878`](https://github.com/inteliwear/sidepulse/commit/08d1878) 11-17 | Track and open T3 Code sessions from SidePulse | already have | `t3_compat.py`. |
| [`cd21531`](https://github.com/inteliwear/sidepulse/commit/cd21531) 11-17 | Preserve OpenCode report order across plugin reloads | already have | Our bridge sends in order through one queue. |
| [`120fcca`](https://github.com/inteliwear/sidepulse/commit/120fcca) 11-17 | Read native provider logs from current T3 Code | already have | `t3_compat.py` reads the current store. |
| [`bc03686`](https://github.com/inteliwear/sidepulse/commit/bc03686) 11-17 | Integrate Herdr agent status with SidePulse | not for us | Herdr is not installed here. |
| [`6368c6c`](https://github.com/inteliwear/sidepulse/commit/6368c6c) 11-17 | Merge tested T3 Code support into integration | not for us | A merge commit; T3 Code. |
| [`6c537b9`](https://github.com/inteliwear/sidepulse/commit/6c537b9) 11-17 | Merge Herdr support into integration | not for us | A merge commit; Herdr. |
| [`1df7c05`](https://github.com/inteliwear/sidepulse/commit/1df7c05) 11-17 | Use one timeout for finished and quiet desktop sessions | already have | One staleness rule per state. |
| [`7c100f4`](https://github.com/inteliwear/sidepulse/commit/7c100f4) 11-17 | Merge shared session timeout into integration | not for us | A merge commit; see `1df7c05`. |
| [`5d9e639`](https://github.com/inteliwear/sidepulse/commit/5d9e639) 11-17 | Expose Herdr in SidePulse settings and setup | not for us | Herdr is not installed here. |
| [`9d70364`](https://github.com/inteliwear/sidepulse/commit/9d70364) 11-17 | Align Herdr with standard SidePulse setup | not for us | Herdr is not installed here. |
| [`949a055`](https://github.com/inteliwear/sidepulse/commit/949a055) 11-17 | Align T3 Code monitoring and reporting with SidePulse hooks | already have | T3 sessions report through the same hooks. |
| [`9a649c0`](https://github.com/inteliwear/sidepulse/commit/9a649c0) 11-18 | Complete agent session reporting and pending question display | already have | The panel shows the pending question. |
| [`1d68b07`](https://github.com/inteliwear/sidepulse/commit/1d68b07) 11-18 | Complete system eject guard setup and installer coverage | not for us | Setup for `2419c7b`. |
| [`4a24a43`](https://github.com/inteliwear/sidepulse/commit/4a24a43) 11-18 | Merge remaining setup checklist work into integration | not for us | A merge commit; setup. |
| [`4b5ad13`](https://github.com/inteliwear/sidepulse/commit/4b5ad13) 11-19 | Exclude Codex memory consolidation jobs from agent tracking | **adopt** | `199b31cfa`, with the case #112 found. |
| [`dcf65fc`](https://github.com/inteliwear/sidepulse/commit/dcf65fc) 11-19 | Fix cross-platform CI test assumptions | not for us | Upstream's own tests and build machines. |
| [`78481c3`](https://github.com/inteliwear/sidepulse/commit/78481c3) 11-19 | Align platform import checks and exercise animated icons in the CPU probe | not for us | Upstream's own tests and build machines. |
| [`741a6e7`](https://github.com/inteliwear/sidepulse/commit/741a6e7) 11-19 | Merge PR #98: hide Codex memory jobs only when explicitly marked | not for us | A merge commit; see `4b5ad13`. |
| [`712ebe0`](https://github.com/inteliwear/sidepulse/commit/712ebe0) 11-19 | Add Google Antigravity session monitoring | already have | Antigravity since September; its stop reasons corrected, see #111. |
| [`b246999`](https://github.com/inteliwear/sidepulse/commit/b246999) 11-19 | Preserve Codex hook trust entries across SidePulse reinstalls | already have | `install.update_codex_trusted_hashes` keeps other entries. |
| [`18e3e94`](https://github.com/inteliwear/sidepulse/commit/18e3e94) 11-19 | Open Antigravity desktop conversations from the session menu | already have | A row opens the app that hosts it; the exact chat is not picked. |
| [`7f103e4`](https://github.com/inteliwear/sidepulse/commit/7f103e4) 11-19 | Identify the macOS permission used by the conversation opener | not for us | Their permission text. |
| [`13e0077`](https://github.com/inteliwear/sidepulse/commit/13e0077) 11-19 | Focus Antigravity without requesting macOS accessibility access | not for us | Undone two commits later. |
| [`d862ca7`](https://github.com/inteliwear/sidepulse/commit/d862ca7) 11-19 | Offer optional Accessibility access for Antigravity session clicks | **needs Jonathan** | Picking the exact chat needs Accessibility; we ask for no new permission. |
| [`0d0d867`](https://github.com/inteliwear/sidepulse/commit/0d0d867) 11-19 | Show Ask after a Claude browser page call waits 10 seconds | **needs Jonathan** | Turns a browser call that takes 10 seconds into an ask; that is a guess. |
| [`acf84e7`](https://github.com/inteliwear/sidepulse/commit/acf84e7) 11-19 | Merge pull request #99 from inteliwear/codex/claude-browser-wait-93 | not for us | A merge commit; see `0d0d867`. |
| [`dbd2ef9`](https://github.com/inteliwear/sidepulse/commit/dbd2ef9) 11-19 | Select Antigravity chats with a named accessibility helper | **needs Jonathan** | Same permission as `d862ca7`. |
| [`420cdba`](https://github.com/inteliwear/sidepulse/commit/420cdba) 11-19 | Use the iOS SidePulse icon and show the named helper in permission settings | not for us | Icon and wording for that helper. |
| [`b86f3bd`](https://github.com/inteliwear/sidepulse/commit/b86f3bd) 11-19 | Open Antigravity conversations with keyboard search | not for us | It types into another app; JR-Bar never posts keys. |
| [`53acfdc`](https://github.com/inteliwear/sidepulse/commit/53acfdc) 11-19 | Merge Antigravity session monitoring and keyboard chat opening | not for us | A merge commit; Antigravity. |
| [`45b538d`](https://github.com/inteliwear/sidepulse/commit/45b538d) 11-19 | Add Neon animation profile for Gemini 4 Neon | not for us | An effect; idea noted for the effects lane. |
| [`6cf33b6`](https://github.com/inteliwear/sidepulse/commit/6cf33b6) 11-19 | Prompt to stop background service when quitting status bar | not for us | Upstream's Python menu bar; ours is the Swift app. |
| [`5ef96bb`](https://github.com/inteliwear/sidepulse/commit/5ef96bb) 11-20 | Refine Neon Idle and Done animations for Pro and Dot | not for us | Same effect, refined. |
| [`1e26217`](https://github.com/inteliwear/sidepulse/commit/1e26217) 11-21 | Keep idle Claude sessions from showing Working after compaction | already have | Idle compaction never reads as work, since November. |
| [`6442464`](https://github.com/inteliwear/sidepulse/commit/6442464) 11-22 | Add Dark Hours schedules for physical LEDs and reduce menu bar CPU use | already have | Quiet hours; see the closer look for the difference. |
| [`e541dcf`](https://github.com/inteliwear/sidepulse/commit/e541dcf) 11-22 | Open JetBrains terminal sessions in their host IDE | not for us | JetBrains terminals: nobody here uses one. |
| [`3cc70df`](https://github.com/inteliwear/sidepulse/commit/3cc70df) 11-22 | Discover unmounted SidePulse Dots running firmware 1.1.14 | **needs Jonathan** | Finds a Dot whose drive never mounted, over USB; same library as `6320385`. |
| [`31824e1`](https://github.com/inteliwear/sidepulse/commit/31824e1) 11-22 | Release SidePulse Dot rev2 and Pro firmware 1.1.17 | **needs Jonathan** | Firmware 1.1.17; see the firmware section. |
| [`4ebe1a3`](https://github.com/inteliwear/sidepulse/commit/4ebe1a3) 11-22 | Support batch firmware upgrades and read-only Pro transfers | not for us | Batch upgrades and transfers to a read-only Pro; one device at a time is the safe path here. |
| [`43d01f2`](https://github.com/inteliwear/sidepulse/commit/43d01f2) 12-07 | fix: clear Codex permission waits when shell approvals resolve | already have | Our ask closes on its own call's result; reading Codex's private log database is not worth it. |
| [`e44ce30`](https://github.com/inteliwear/sidepulse/commit/e44ce30) 12-10 | Add Pro read-only storage switching to the CLI | not for us | Switches a Pro to read-only, which would stop JR-Bar writing to it. |
| [`4767bdd`](https://github.com/inteliwear/sidepulse/commit/4767bdd) 12-10 | Show firmware upgrade command when Pro storage is unsupported | not for us | A message for the same command. |
| [`e2abb0f`](https://github.com/inteliwear/sidepulse/commit/e2abb0f) 12-11 | Fix Claude question waits and desktop session links | already have | A Claude question stays open while a background agent works (checked by replay). |
| [`d9d4ebc`](https://github.com/inteliwear/sidepulse/commit/d9d4ebc) 12-11 | Publish SidePulse Pro firmware 1.1.18 | **needs Jonathan** | Firmware 1.1.18; see the firmware section. |
| [`132117d`](https://github.com/inteliwear/sidepulse/commit/132117d) 12-21 | Match SidePulse Dot firmware updates to rev2 and rev5 hardware | **adopt** | `53b74778c`: the Dot's hardware revision. |
| [`7e2eff9`](https://github.com/inteliwear/sidepulse/commit/7e2eff9) 12-21 | Link to SidePulse Dot on the App Store from the README and phone pairing prompt | not for us | A link to their phone app. |

## Issues, one row each

Every issue opened since 2026-10-01, and the older ones still open.

| Issue | Title (state) | Verdict | Reason |
| --- | --- | --- | --- |
| [#3](https://github.com/inteliwear/sidepulse/issues/3) | Support kiro (open) | already have | Kiro adapter; not installed here to check. |
| [#4](https://github.com/inteliwear/sidepulse/issues/4) | Bug: Codex Limmet Reached (open) | already have | A usage limit ends the turn. |
| [#18](https://github.com/inteliwear/sidepulse/issues/18) | Wrapper + Uninstallation (open) | already have | Uninstall is in Settings and the command line. |
| [#23](https://github.com/inteliwear/sidepulse/issues/23) | Disk Not Ejected Properly (open) | already have | The eject guard, with the limits written down in October. |
| [#24](https://github.com/inteliwear/sidepulse/issues/24) | Feature request: Hybrid LED mode — Battery Status + Agent Status simultaneously (open) | not for us | Battery and agents on one strip; rejected before. |
| [#25](https://github.com/inteliwear/sidepulse/issues/25) | Bug: “Show Battery on Plug/Unplug” does not trigger when connecting or disconnecting power (open) | already have | The Swift app listens to macOS's power notification. |
| [#45](https://github.com/inteliwear/sidepulse/issues/45) | Feature request: Different color themes per agent (open) | already have | Colours per agent. |
| [#47](https://github.com/inteliwear/sidepulse/issues/47) | Status bar blocks the main thread for ~4.5 minutes on a cold boot, leaving a bouncing Python icon in the Dock (open) | not for us | Upstream's Python app. |
| [#54](https://github.com/inteliwear/sidepulse/issues/54) | Homebrew distribution for the Rust release (open) | not for us | Homebrew for their Rust build. |
| [#55](https://github.com/inteliwear/sidepulse/issues/55) | Keep a documented interface for third-party event clients after the Rust migration (open) | not for us | Their client interface; the warning about a second writer stands. |
| [#57](https://github.com/inteliwear/sidepulse/issues/57) | Make the remote relay opt-in, with a way to turn it off (open) | already have | Nothing leaves the Mac unless turned on. |
| [#60](https://github.com/inteliwear/sidepulse/issues/60) | Feature Request: Support Grok Bot (open) | not for us | Grok Bot is not installed here. |
| [#61](https://github.com/inteliwear/sidepulse/issues/61) | Codex: PermissionRequest fired for auto-approved commands causes false "Waiting for Input" (Ask) LED state (open) | already have | `ask_authority.py` keeps an ask nobody will be asked quiet. |
| [#63](https://github.com/inteliwear/sidepulse/issues/63) | [Asahi linux] SidePulse Pro not detected and LEDs stay dark in Linux SD reader (open) | not for us | Linux. |
| [#67](https://github.com/inteliwear/sidepulse/issues/67) | Feature request: Device-specific profiles (open) | already have | Each device has its own settings. |
| [#68](https://github.com/inteliwear/sidepulse/issues/68) | Feature request: Add an optional MagSafe 3 LED agent-status device (open) | **needs Jonathan** | The MagSafe light needs admin rights to drive. |
| [#73](https://github.com/inteliwear/sidepulse/issues/73) | Claude turns that end with background tasks running show as Completed (open) | already have | Background tasks keep the turn open, since November. |
| [#82](https://github.com/inteliwear/sidepulse/issues/82) | Claude: auto-compaction of an idle session leaves it in Working until the next prompt (closed) | already have | Same as `1e26217`. |
| [#83](https://github.com/inteliwear/sidepulse/issues/83) | Claude Code in a JetBrains terminal is detected as unknown origin, so clicking the session opens a vscode:// link (closed) | not for us | JetBrains terminals. |
| [#89](https://github.com/inteliwear/sidepulse/issues/89) | Feature request: quiet hours (turn the LEDs off on a schedule) (closed) | already have | Quiet hours. |
| [#90](https://github.com/inteliwear/sidepulse/issues/90) | Support Google Antigravity (agy) agent lifecycle hooks? (closed) | already have | Antigravity adapter. |
| [#92](https://github.com/inteliwear/sidepulse/issues/92) | enable use with GUI versions of apps (closed) | already have | Desktop apps report through the same hooks. |
| [#93](https://github.com/inteliwear/sidepulse/issues/93) | Claude desktop: browser-pane site-approval prompts show as Working instead of Ask (closed) | **needs Jonathan** | Same as `0d0d867`. |
| [#96](https://github.com/inteliwear/sidepulse/issues/96) | Exclude Codex memory consolidation jobs from agent tracking (closed) | **adopt** | `199b31cfa`. |
| [#97](https://github.com/inteliwear/sidepulse/issues/97) | Second installation messes up Codex configuration (closed) | already have | Hook install keeps what it does not own. |
| [#100](https://github.com/inteliwear/sidepulse/issues/100) | Feedback: archived Codex chats, background jobs, light settings and Lovable support (open) | already have | Its job half is `199b31cfa`, and colours are settings; an archived chat that was asking is not checked. |
| [#102](https://github.com/inteliwear/sidepulse/issues/102) | Add Freebuff support to agent monitoring (open) | not for us | Freebuff is not installed here. |
| [#108](https://github.com/inteliwear/sidepulse/issues/108) | SidePulse stays idle when Codex hooks are installed but awaiting trust (open) | already have | JR-Bar writes the trust entry Codex checks, and says when a restart is needed. |
| [#112](https://github.com/inteliwear/sidepulse/issues/112) | Codex memory consolidation jobs still shown as Working when the hook payload has no transcript_path (open) | **adopt** | `199b31cfa`: the job with no transcript. |
| [#114](https://github.com/inteliwear/sidepulse/issues/114) | Animated menu-bar icon (⟳ / ?) drifts too high until the menu-bar app is relaunched (open) | not for us | Upstream's Python icon. |
| [#115](https://github.com/inteliwear/sidepulse/issues/115) | Bug: OpenCode hook drops session start events after another project unloads (open) | already have | Our bridge has no shared state to lose. |
| [#116](https://github.com/inteliwear/sidepulse/issues/116) | Don't store raw hook payloads (prompts, tool output) unless verbose; add daily log cleanup (open) | already have | Our log keeps ids and event names, never prompts or output, and is trimmed. |
| [#118](https://github.com/inteliwear/sidepulse/issues/118) | Bug: LEDS.LED write shortly before sleep is lost; first write after wake hangs macOS's FAT driver and Finder (open) | **adopt** | `c8308bd9a`: no write around sleep; see the safety section. |
| [#120](https://github.com/inteliwear/sidepulse/issues/120) | Firmware: Don't restart active continuous LEDS.LED animations when rewritten with identical content (open) | **adopt** | `6e936d7f8`: an unchanged program is not written again. |
| [#122](https://github.com/inteliwear/sidepulse/issues/122) | Support Devin (CLI and Desktop) (open) | already have | Devin adapter. |

## Pull requests opened since 2026-09-27, one row each

Older ones keep the verdicts of the 2026-10-07 review; none was changed in a way
that alters one.

| Pull request | Title (state) | Verdict | Reason |
| --- | --- | --- | --- |
| [#52](https://github.com/inteliwear/sidepulse/pull/52) | Rust migration checkpoint: core, service, hooks, and tray (open) | not for us | Their Rust rewrite. |
| [#53](https://github.com/inteliwear/sidepulse/pull/53) | Add a read timeout to the hook event server (open) | already have | Every hook read has a time limit. |
| [#56](https://github.com/inteliwear/sidepulse/pull/56) | Add socket commands to show, hold, and clear an LED program (open) | already have | `preview_program`; an endless hold is not wanted. |
| [#58](https://github.com/inteliwear/sidepulse/pull/58) | Add GitHub Copilot hooks and fix Codex automatic-review status (open) | not for us | Copilot is not installed here; its Codex half is `ask_authority.py`. |
| [#59](https://github.com/inteliwear/sidepulse/pull/59) | Register Claude's StopFailure hook and map Cursor stop errors (open) | already have | Claude's and Cursor's failed turns are both read. |
| [#62](https://github.com/inteliwear/sidepulse/pull/62) | Treat fresh Codex PermissionRequest as working until it settles (open) | already have | We read who reviews instead of waiting 30 seconds. |
| [#64](https://github.com/inteliwear/sidepulse/pull/64) | Preserve settings window position when switching tabs (open) | not for us | Upstream's Python menu bar; ours is the Swift app. |
| [#65](https://github.com/inteliwear/sidepulse/pull/65) | Show the menu bar immediately while recovering agent history (open) | not for us | Upstream's Python menu bar; ours is the Swift app. |
| [#66](https://github.com/inteliwear/sidepulse/pull/66) | Remove Manual from the SidePulse Notch device menu (open) | not for us | Upstream's Python menu bar; ours is the Swift app. |
| [#69](https://github.com/inteliwear/sidepulse/pull/69) | feat: add opt-in MagSafe 3 LED agent-status device (open) | **needs Jonathan** | Same as #68. |
| [#70](https://github.com/inteliwear/sidepulse/pull/70) | Show the Junie logo for Junie sessions (closed) | not for us | Junie is not installed here and has no adapter. |
| [#71](https://github.com/inteliwear/sidepulse/pull/71) | Add Junie JetBrains session opening (merged) | not for us | Junie is not installed here and has no adapter. |
| [#72](https://github.com/inteliwear/sidepulse/pull/72) | Unify OSC session status and daemon-owned device control (merged) | not for us | Upstream's own daemon and its terminal status protocol; ours has one door, `hook_ingress`. |
| [#74](https://github.com/inteliwear/sidepulse/pull/74) | feat: show the Tern app icon for Tern-hosted sessions (open) | not for us | Tern is not installed here. |
| [#75](https://github.com/inteliwear/sidepulse/pull/75) | fix: drop tree glyphs and a leading User: label from prompt summaries (open) | already have | Taken in November. |
| [#76](https://github.com/inteliwear/sidepulse/pull/76) | feat: open Tern-hosted sessions in Tern from the menu (open) | not for us | Tern again. |
| [#77](https://github.com/inteliwear/sidepulse/pull/77) | fix: show no project name for sessions started in the temp directory (open) | already have | Taken in November. |
| [#78](https://github.com/inteliwear/sidepulse/pull/78) | Reduce menu-bar icon CPU with native layer animations (closed) | not for us | Upstream's Python menu bar; ours is the Swift app. |
| [#79](https://github.com/inteliwear/sidepulse/pull/79) | Make the Done display duration configurable (open) | not for us | A finish goes quiet once it is seen, so a timer setting adds nothing. |
| [#80](https://github.com/inteliwear/sidepulse/pull/80) | Drive a Dot over USB control when its drive never mounts (closed) | **needs Jonathan** | Same as `3cc70df`. |
| [#81](https://github.com/inteliwear/sidepulse/pull/81) | feat: add experimental Claude Desktop Chat monitor (open) | not for us | Reads another app's chat window. |
| [#84](https://github.com/inteliwear/sidepulse/pull/84) | Move SidePulse Setup into Settings and make relay linking explicit (merged) | not for us | Their Settings. |
| [#85](https://github.com/inteliwear/sidepulse/pull/85) | Add OpenCode support through a bundled plugin (closed) | already have | Our own bridge. |
| [#86](https://github.com/inteliwear/sidepulse/pull/86) | Open T3 Code sessions in their T3 Code thread (closed) | already have | T3 threads open in T3 Code. |
| [#87](https://github.com/inteliwear/sidepulse/pull/87) | Animate the menu-bar icon with Core Animation instead of 30fps image swaps (closed) | not for us | Upstream's Python menu bar; ours is the Swift app. |
| [#88](https://github.com/inteliwear/sidepulse/pull/88) | Render the SidePulse Notch LEDs with Core Animation layers (open) | not for us | Our Screen Bar is native. |
| [#91](https://github.com/inteliwear/sidepulse/pull/91) | Add Antigravity support via ~/.gemini/config/hooks.json lifecycle hooks (open) | already have | Antigravity adapter. |
| [#94](https://github.com/inteliwear/sidepulse/pull/94) | Add primary monitor option for SidePulse Notch (open) | already have | The Screen Bar's screen is a setting. |
| [#95](https://github.com/inteliwear/sidepulse/pull/95) | feat(cli): add report --json for program_status updates (open) | not for us | Upstream's own daemon and its terminal status protocol; ours has one door, `hook_ingress`. |
| [#98](https://github.com/inteliwear/sidepulse/pull/98) | Exclude Codex memory consolidation jobs from agent tracking (merged) | **adopt** | `199b31cfa`. |
| [#99](https://github.com/inteliwear/sidepulse/pull/99) | Show Ask for Claude browser page calls still pending after 10 seconds (merged) | **needs Jonathan** | Same as `0d0d867`. |
| [#101](https://github.com/inteliwear/sidepulse/pull/101) | Hide Codex memory jobs that run without a transcript (open) | **adopt** | `199b31cfa`, by folder and missing transcript instead of the prompt's words. |
| [#103](https://github.com/inteliwear/sidepulse/pull/103) | Recover idle Claude sessions after a missed Stop hook (closed) | already have | `liveness_sweep` ends an idle Claude turn that sent no Stop. |
| [#104](https://github.com/inteliwear/sidepulse/pull/104) | Keep idle Claude sessions idle on reminder notifications (closed) | already have | The idle reminder changes nothing on an idle session (checked by replay). |
| [#105](https://github.com/inteliwear/sidepulse/pull/105) | Keep suppressed Codex workers out of Herdr panes (closed) | not for us | Herdr is not installed here. |
| [#106](https://github.com/inteliwear/sidepulse/pull/106) | docs: explain how to trust SidePulse hooks in Codex (open) | already have | The trust entry is written for the person. |
| [#107](https://github.com/inteliwear/sidepulse/pull/107) | fix: distinguish Codex automatic reviews from user input (open) | already have | `ask_authority.py`, the same evidence. |
| [#109](https://github.com/inteliwear/sidepulse/pull/109) | fix: restart animation previews after hidden pauses (open) | not for us | Upstream's preview player. |
| [#110](https://github.com/inteliwear/sidepulse/pull/110) | Keep Awake: hold while any session is working, and add configurable external holds (open) | **adopt** | `155145c47`: one agent waiting ended the hold for the others. External holds: `jrbar awake` and its leases. |
| [#111](https://github.com/inteliwear/sidepulse/pull/111) | Expire stale anonymous hook sessions and track T3 Code Antigravity interrupts (open) | **adopt** | `5fa117607`: Antigravity's stop reasons in capitals. The rest: old sessions already expire. |
| [#113](https://github.com/inteliwear/sidepulse/pull/113) | Sleep the closed Mac when agents stop needing it awake (open) | already have | `lid_sleep` sleeps the Mac when the hold ends with the lid shut. |
| [#117](https://github.com/inteliwear/sidepulse/pull/117) | Add GitHub Copilot lifecycle hooks to SidePulse (open) | not for us | Copilot again. |
| [#119](https://github.com/inteliwear/sidepulse/pull/119) | Fix edited custom animations not persisting to disk (open) | not for us | Upstream's settings file. |
| [#121](https://github.com/inteliwear/sidepulse/pull/121) | Add setting for auto-update behavior (open) | already have | The update channel and updates are settings. |
| [#123](https://github.com/inteliwear/sidepulse/pull/123) | Add Devin CLI and Desktop hook support (open) | already have | Devin adapter. |

## Branches and forks

The branches besides `main` carry work that is in the rows above, except
`rust-migration` (their rewrite, #52) and `sidepulse-voice-visualizer` (not for
us). Of 39 forks with a push since 2026-10-08 that were compared, 29 have nothing of
their own on `main`. The other ten were read by their commit titles only:

| Fork | Ahead | Verdict |
| --- | --- | --- |
| [oleksiikutuzov](https://github.com/oleksiikutuzov/sidepulse) | 3 | Reads Antigravity's own database to see an approval waiting. Waiting on evidence: Antigravity sends no ask hook, so this is a real gap, but it needs a live session to check |
| [DJRHails](https://github.com/DJRHails/sidepulse) | 3 | Drops tool text from hook logs and rotates them: already have |
| [thex12](https://github.com/thex12/sidepulse) | 2 | Update checks and raw logs opt-in: already have |
| [matthewjablack](https://github.com/matthewjablack/sidepulse) | 5 | Remounts a stale Pro by itself: not for us, it needs disk commands |
| rob-c, scottlatz, rosebled, Balaxxe, timngmsft, michaelevancoe | 1 to 187 | Their own setups: not for us |

## Next actions

1. Jonathan answers the table above.
2. Review CodexBar and T3 Code, which are overdue.
3. By hand: close the lid on the Pro for a minute with agents working, open it,
   and check that the lights come back and Finder does not hang.

Next scheduled review: within 30 days, per
[the cadence](../UPSTREAM-RESEARCH-CADENCE.md).

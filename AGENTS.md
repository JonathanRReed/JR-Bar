# AGENTS.md

## Values & Defaults

JR-Bar is a macOS menu-bar app: the SwiftUI app in `app/` owns every pixel, the Python daemon `jrbar-core` owns every fact, and the two talk newline-delimited JSON over `~/.local/state/jrbar/core.sock`. Treat this file as strong defaults. If two instructions conflict, or a change would break one of the rules below, stop and ask for human sign-off before proceeding.

Use the latest GPT Sol model for code changes and reviews in this repository.

## Verification Loop

Run these after every meaningful change. Fix all errors before reporting back:

```sh
./scripts/bootstrap-dev.sh                    # once per checkout: .venv with the pinned tools
make fast                                     # lint, imports, contracts, doc links, focused tests
.venv/bin/python -m pytest tests -q           # the full Python suite
.venv/bin/python -m pytest tests/test_x.py -q # one file while working
cd app && swift build --build-tests           # the Swift package and its tests
cd app && swift test --filter SomeSuite       # one suite while working
cd app && swift test                          # everything, once, before you finish
```

In a git worktree without its own `.venv`, use the main checkout's interpreter: `PYTHONPATH=$PWD/src /path/to/JR-Bar/.venv/bin/python -m pytest …`.

## Failure-Mode Ledger

### Real machine and real accounts

- Never run a mock daemon on the real `core.sock`. `app/scripts/mock-core.py` listens on `$TMPDIR/jrbar-mock.sock` by default; keep it there, because the installed app is probably running.
- Never write to the LED devices (`/Volumes/SidePulse`, `/Volumes/PulseDot`) from a test or script. Reading `STATUS.TXT` is fine.
- Never post synthetic input or move the pointer.
- Never write the `com.apple.dock` or `com.apple.MenuBar` preferences. One exception, approved by Jonathan on 2026-12-23: the app itself may flip `isAllowed` in macOS's list of menu bar switches (`trackedApplications`), only through `MenuBarSwitches`, after the person turned that option on and confirmed the apps. Never write that list from a test, a script or a development run; tests use `FakeSwitchStore`. The developer's trial (`--menu-bar-switch-trial`) runs only with Jonathan present.
- Never run an install against the real `~/.claude`, `~/.codex` or another agent's config from a test. Tests take a temporary home.
- Never push, tag, publish a release or edit the GitHub repository unless Jonathan asks. `scripts/release.sh --dry-run` (`make release-check`) is safe; the real run publishes.

### Product rules

- One status item: the menu bar item is the icon and nothing adds a second one.
- Nothing answers an agent on its own: an ask is answered only by a person (a click, a key, a Stream Deck press). No link, hook or rule answers one.
- Nothing leaves the Mac without opt-in: a new outbound request is off until the person turns it on, and a test proves it stays off.
- Numbers and words, never meters made of block characters or segments.
- Honest states: a provider with no quota source says so, a lane is never invented, and the last good reading is kept and marked stale.
- Tests use synthetic data: no real prompts, tokens, account ids, private project names or personal paths.

### Protocol and tests

- A new fact or command goes in `docs/CORE-PROTOCOL.md` first, and the app never reads the daemon's files behind its back.
- Python tests: no wall-clock sleeps, no unbounded `join()`. Wait on an event or condition with a timeout, and pass clocks in as arguments.
- Swift Testing suites must not depend on the main run loop's `Timer`s. Crank time by hand.

### CI's Swift is older

CI builds with Swift 6.3.3, older than the local toolchain, and rejects code that compiles locally:

- Split long inline SwiftUI or arithmetic expressions into `let`s.
- Write `self.x` when a closure captures a property that a later `let` in the same scope shadows.
- Write `_ = Task { … }`, not a bare `Task { … }`, as a generic closure's only expression.
- Do not name a test local like a helper inside `#require` or `#expect`.

### Docs and commits

- Docs and doc comments: plain sentences about what the thing does for the person.
- User pages live in `docs/user/`, indexed from `docs/README.md`. Dated plans and audits move to `docs/archive/` once they are done.
- Credit what you studied in `docs/PRIOR-ART.md` with the commit and the licence. Reimplement, do not copy code.
- When several branches are built in parallel, only the person merging them edits `CHANGELOG.md` and the What's New catalog. Each branch reports its bullets instead.
- Commits are `area: what changed in plain words` (for example `usage: a broken source names its fix`), small and focused, with the working tree left clean.

## Workflows (Load on Demand)

Do not guess multi-step procedures. Read the matching file before executing:

- App/daemon boundary: `docs/ARCHITECTURE.md`
- Render proofs: `.agents/skills/render-proofs/SKILL.md`
- Release: `.agents/skills/release/SKILL.md`

# Working in JR-Bar

## Model

Use GPT 6.1 for code changes and reviews in this repository.

## Shape

The Swift app (`app/`) owns every pixel, the Python daemon (`src/jrbar/`)
owns every fact, and the C shim (`hook/`) carries hook payloads
([docs/ARCHITECTURE.md](docs/ARCHITECTURE.md)). App and daemon talk over
`core.sock`; [docs/CORE-PROTOCOL.md](docs/CORE-PROTOCOL.md) is the contract,
and a new fact or command goes there first. The human guide is
[CONTRIBUTING.md](CONTRIBUTING.md); adding a provider is in
[docs/NATIVE-PROVIDERS.md](docs/NATIVE-PROVIDERS.md#adding-a-provider).

## Checks

`make fast` runs the lints and contract tests, and its failures say what
to fix. The full suites are `.venv/bin/python -m pytest tests -q` and
`cd app && swift test`. In a git worktree without its own `.venv`, run
`PYTHONPATH=$PWD/src /path/to/JR-Bar/.venv/bin/python -m pytest …` from the
main checkout's interpreter. Never run `scripts/bootstrap-dev.sh` in a
worktree. Render proofs run apart (`make proofs-smoke`), and behaviour
suites run with `JRBAR_RENDER_PROOF` unset; open every PNG you add.

## Standing decisions

- One status item: the menu bar item is the icon (`MenuBarOneItemTests`).
- Nothing answers an agent on its own. Only a person's click, key or
  Stream Deck press answers an ask; no link, hook or rule does.
- Nothing leaves the Mac without opt-in. A new outbound request is off
  until the person turns it on, and a test proves it stays off.
- Numbers and words, never meters made of blocks or segments (the lints
  catch the common glyphs).
- Honest states. A provider with no quota source says so, no lane, phase
  or time is invented, and the last good reading is kept and marked stale
  (`tests/test_core_projection.py` covers session rows).
- Tests use synthetic data: no real prompts, tokens, account ids, private
  project names or personal paths (a lint catches the paths).
- Swift tests crank a manual clock; they do not wait on main-run-loop
  timers (a lint catches the common calls).

## CI's Swift is older

CI builds with Swift 6.3.3, which rejects some code the local compiler
accepts. Avoid:

- long inline SwiftUI or arithmetic expressions (split them into `let`s);
- a closure that captures a property a later `let` in the same scope
  shadows (write `self.x`);
- a bare `Task { … }` as a generic closure's only expression (write
  `_ = Task { … }`);
- a test local named like a helper inside `#require` or `#expect`.

## Never

- Run a mock daemon on the real `~/.local/state/jrbar/core.sock` (the
  installed app is probably running).
- Write to the LED devices (`/Volumes/SidePulse`, `/Volumes/PulseDot`)
  from a test or a script. Reading `STATUS.TXT` is fine.
- Post synthetic input or move the pointer.
- Write the `com.apple.dock` or `com.apple.MenuBar` preferences.
- Run an install against the real `~/.claude`, `~/.codex` or another
  agent's config.
- Push, tag, publish a release or edit the GitHub repository unless
  Jonathan asks. `make release-check` is safe; the real run publishes.

## Writing and commits

- Plain sentences about what the thing does for the person, in docs and
  in doc comments.
- Credit what you studied in [docs/PRIOR-ART.md](docs/PRIOR-ART.md), with
  the commit and the licence. Reimplement; do not copy code.
- When branches are built in parallel, only the person merging them edits
  `CHANGELOG.md` and the What's New catalog; each branch reports its
  bullets.
- Small commits named `area: what changed in plain words` (the fast gate
  checks the subject), and a clean tree at the end.

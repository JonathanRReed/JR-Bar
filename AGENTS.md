# Working in JR-Bar

## Model

Use GPT 6.1 for code changes and reviews in this repository.

## Shape

`app/` is the Swift app and owns every pixel; `src/jrbar/` is the Python
daemon and owns every fact; `hook/` is the C shim. They talk only through
[docs/CORE-PROTOCOL.md](docs/CORE-PROTOCOL.md): a new fact or command goes
there first, and the app never reads the daemon's files behind its back.

## Checks

`make fast` runs the lints and contract tests, and its failures say what
to fix. The full suites are `.venv/bin/python -m pytest tests -q` and
`cd app && swift test`. In a git worktree without its own `.venv`, run
`PYTHONPATH=$PWD/src /path/to/JR-Bar/.venv/bin/python -m pytest …` from the
main checkout's interpreter. Never run `scripts/bootstrap-dev.sh` in a
worktree. Render proofs run apart (`make proofs-smoke`); open every PNG you
add.

CI builds with Swift 6.3.3, older than the local compiler. Split long
SwiftUI or arithmetic expressions into `let`s, write `self.x` when a later
`let` shadows a captured property, write `_ = Task { … }` when it is a
generic closure's only expression, and do not name a test local like a
helper or a C function it sits beside in `#expect`.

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

## Judgment the checks cannot make

- Nothing answers an agent on its own: only a person's click, key or
  Stream Deck press answers an ask.
- Nothing leaves the Mac without opt-in, and a test proves a new outbound
  request stays off until the person turns it on.
- Honest states: a provider with no source says so, a lane is never
  invented, and the last good reading is kept and marked stale.
- Tests use synthetic data: no real prompts, tokens or account ids.
- Write plain sentences about what the thing does for the person, in docs
  and doc comments. Credit what you studied in
  [docs/PRIOR-ART.md](docs/PRIOR-ART.md) and reimplement; do not copy.
- When branches are built in parallel, only the person merging edits
  `CHANGELOG.md` and the What's New catalog.
- Keep commits small; `make fast` checks the subject format.

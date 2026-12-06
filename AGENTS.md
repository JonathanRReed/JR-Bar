# Working in JR-Bar

## Model

Use GPT 6.1 for code changes and reviews in this repository.

## Checks

`make fast` runs the lints and contract tests, and its failures say what
to fix. The full suites are `.venv/bin/python -m pytest tests -q` and
`cd app && swift test`. In a git worktree without its own `.venv`, run
`PYTHONPATH=$PWD/src /path/to/JR-Bar/.venv/bin/python -m pytest …` from the
main checkout's interpreter. Never run `scripts/bootstrap-dev.sh` in a
worktree. Render proofs run apart (`make proofs-smoke`); open every PNG you
add.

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

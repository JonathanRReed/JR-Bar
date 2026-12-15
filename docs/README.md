# JR-Bar docs

Start with the [README](../README.md) for what JR-Bar is and how to
install it. This page lists everything else.

## Using JR-Bar

- [Quick start](user/quick-start.md): install hooks, find a session, answer an
  ask, and check quota
- [Recovery](user/recovery.md): monitor offline, stale quota, missing hooks,
  macOS permissions, and a saved file that could not be read
- [Install and remove](user/install.md)
- [Finding a setting](user/settings.md): the seven Settings pages, what sits
  behind Advanced, and where the older pages went
- [Updating a SidePulse's firmware](user/firmware.md): one click, checked
  download, honest result
- [The command line](user/cli.md): `jrbar usage`, `jrbar status`,
  `jrbar hooks doctor`, settings by dot path, `jrbar://` links
- [Providers](user/providers.md): hooks, usage cards and what each state
  means
- [Where the usage numbers come from](user/usage-sources.md): OpenCode Go,
  account homes, token history, prices, reset credits, reset confirmation
- [Usage hooks](user/usage-hooks.md): run your own program when a quota
  runs low or resets
- [Claude Code's status line](user/claude-statusline.md) as a quota source
- [Track which agent work you kept](user/outcomes.md): review finished work,
  read the totals and export them, off until you turn it on
- [CLIProxyAPI as a usage hub](user/cliproxy-hub.md)
- [A line on your phone](user/phone-alert.md): the ntfy alert, off until you
  turn it on
- [Scripts, status bars and launchers](user/scripts-and-status.md):
  `jrbar serve`, xbar and SwiftBar, Raycast, and the
  [examples](../examples/README.md)
- [Toys](TOYS.md) and [Utilities](UTILITIES.md); [toy parity](TOY-PARITY.md)
  measures each native surface against the app it stands in for
- [Control Center](CONTROL-CENTER.md) for the Creator Micro 2, and its
  [adapter](creator-micro-2.md)
- [Integrations](INTEGRATIONS.md): T3 Code and Alcove, read-only
- [Compatibility](COMPATIBILITY.md): what it runs on and how sure we are

## How it works

- [Architecture](ARCHITECTURE.md): the three processes, who owns each file,
  and what the app decides on its own
- [Core protocol](CORE-PROTOCOL.md): every document and command between
  the app and the daemon
- [Outcomes export](OUTCOMES-EXPORT.md): the fields in `jrbar outcomes` JSON and
  CSV
- [Native provider usage](NATIVE-PROVIDERS.md), and
  [adding a provider](NATIVE-PROVIDERS.md#adding-a-provider)
- [Top-of-screen contract](TOP-OF-SCREEN.md): how Notch, Screen Bar, Menu
  Bar and Dock share the top of the display
- [Effect authoring guide](EFFECT-AUTHORING-GUIDE.md)
- [Screen Bar profiling](SCREEN-BAR-PROFILING.md): the Instruments scenarios
- [Packaging and signing](../packaging/README.md), and
  [running the app from a checkout](../app/README.md)

## Working on JR-Bar

- [CONTRIBUTING](../CONTRIBUTING.md) and [AGENTS](../AGENTS.md) (for coding
  agents)
- `make fast` for every change and `make final-test` before a release
- [Releasing](PRODUCTION-RELEASE.md), including
  [what only the owner can check](PRODUCTION-RELEASE.md#what-only-the-owner-can-check);
  `make release-check` runs the release preconditions without publishing
- [Repository hygiene](REPOSITORY-HYGIENE.md)
- [Prior art and attribution](PRIOR-ART.md)
- [Upstream research cadence](UPSTREAM-RESEARCH-CADENCE.md);
  `scripts/check_upstreams.py` shows what each upstream has changed since
  the last review. [Upstream sync](UPSTREAM-SYNC.md) and the
  [2026-08-30 refresh](UPSTREAM-REFRESH-2026-08-30.md) record how past
  reviews went.
- [Feature matrix](FEATURE-MATRIX.md) and [roadmap](ROADMAP.md)

## History

Plans, audits, research notes and the pre-0.8 specs lived in `docs/archive/`
until 2026-12-06. Nothing in the build read them, and in a test of 18
agent runs on two daemon tasks one run read one archive note, so they were
removed. They are in git at
[6e84493d](https://github.com/JonathanRReed/JR-Bar/tree/6e84493dd3b7fd2b08e37b217393413a5b27b86b/docs/archive),
the last release commit that has them. The upstream refresh ledgers
`scripts/check_upstreams.py` reads stay in [archive/](archive/).

# Outcomes: findings, choices and limits

On 2026-12-23 the task, minutes and rate design described here was replaced by
one answer per session.

Written 2026-12-15 for `feature/local-outcomes-reports`. The contract is
[Outcomes in the core protocol](../CORE-PROTOCOL.md#outcomes). The person's page
is [Track which agent work you kept](../user/outcomes.md). This page records why
the code is the way it is. It makes no claim about a release or about a check on
the installed app.

Out of scope: billing, sync, imports of past work, dollar figures, time saved
and provider rankings.

## Parts

| Part | Where |
| --- | --- |
| Capture and the four commands | `outcome_runtime.py` |
| SQLite store and decisions | `outcome_store.py` |
| Totals and rows | `outcome_report.py`, `outcome_overlap.py` |
| `jrbar outcomes` | `outcome_cli.py` |
| Review and Outcomes tabs, Privacy settings | `Outcome*.swift` |

The daemon works out every total. The app and the command line show those totals
and compute none.

## Findings about completions

- `completion_presentation_key` names one exact completion, so capture uses it.
  Capture does not depend on the milestone odometer, the lights or what the
  person cleared from the panel.
- `SessionEnd` gives a finished row a new time, and a rename moves the time of a
  T3 Code row. Capture therefore takes the time from the hook's own `Stop`.
- A stopped parent reads as working while its workers run. It gets its original
  completion time back when they finish, so it still makes one task.
- Session titles, paths and messages are not needed to recognize a repeat.

## Choices

**Capture.** Each controller refresh offers its snapshot. The persistence thread
does the write, so a slow disk does not hold a refresh. Up to 512 completions
wait for a disk that refuses writes. Nothing finished before tracking was last
turned on, or before the records were last deleted, is recorded. There is no
backfill.

**Identity.** A completion and a session are stored as plain SHA-256 digests.
There is no key or salt. Someone who already has a session id can check whether
it is in the file. Task ids are random.

**Starts.** An attempt has a start only when the canonical `COMPLETED` event for
the same work and time gives one. A missing start changes no review total. It
affects the `overlap` label and the choice of turn for a worker.

**Workers.** A worker counts with the parent's turn that was running when the
worker finished. Without a start that shows one, it counts with the nearest
completion. Each read works this out again.

**Retained intervals.** `preferences.since` starts the current stretch of
tracking, and `tracked` holds the earlier ones. A report uses them for `partial`
and `mature`. Two stretches are never joined, because a clock set back can make
them overlap. When a deletion removes tasks, every stretch starts after the
limit that applied and after the last activity of each deleted task. Raising
retention does the same with the old limit. Otherwise the tasks that were
reopened later would be the only ones left to count from that time, and a
reopen rate of 1 in 5 would read 1 in 1.

**Undo.** Each entry keeps the state, alias and category from before it. Undo
marks the entry and restores them. An old alias therefore stays in the file
until its task is deleted.

**Live session.** `outcomes_review` can add `live_session` to a row while
tracking is on. The daemon compares the stored digest with the ids in the last
published `state.sessions` and needs exactly one match, a main session on this
Mac. The command is privileged. The value is never stored, and neither
`outcomes_report` nor an export carries it. The app offers Open session only when
the value matches one session in its own roster. Privacy mode hides the alias.

## Store

`outcomes.sqlite3` is in the state directory with mode 0600. The first time the
person turns tracking on creates it. A read never does.

| Table | Holds |
| --- | --- |
| `preferences` | enabled, retention, time zone, `since` |
| `tracked` | start and end of each earlier stretch of tracking |
| `tasks` | random id, revision, state, alias, category, the task it was linked into, time of the latest activity |
| `attempts` | completion digest, task or parent session digest, session digest, provider, completion time, the entry that made it join |
| `starts` | when an attempt began, if known |
| `events` | each decision, its time and minutes, whether it is undone, and what undo restores |

Workers are rows in `attempts` with a parent and no task. `tracked` and `starts`
are added in place to a store that lacks them.

| Default or limit | Value |
| --- | --- |
| Tracking | off |
| Retention | 30 days, or 7, 90 or 365 |
| Time zone | `local` |
| Completions, workers included | 50,000, then about the oldest tenth of the records goes |
| File size | 64 MiB |
| Entries in one task's history | 500 |
| Minutes per review | 0 to 1440 |
| Alias | 80 characters |

Retention deletes whole tasks, counted from the latest completion or decision.
A damaged file is moved aside and tracking is off until the person turns it on
again. The damaged copy goes after 30 days or with Delete all.

## Protocol

The messages stay at `"v": 1`. The `outcomes` capability in `hello` tells a
client that the four commands exist. The report document has its own `version`,
also 1, and so does the SQLite schema.

`outcomes_report` is open and carries no alias or history. `outcomes_review`,
`outcomes_configure` and `outcomes_decide` are privileged. All four run on the
read lane, so a decision stays ahead of the report that counts it.

## App

- History has four tabs: Sessions, Events, Review and Outcomes. Review and
  Outcomes are always there. With an older daemon they ask for an update of the
  background service.
- Review filters by Pending, Needs work and All. Outcomes shows a Summary or the
  Tasks behind it for Today, 7 days, 30 days or a custom range.
- Minutes, alias and category are optional. They go with the decision, and alias
  and category can also be saved alone.
- No menu bar item, notification or badge was added.

## Command line

- It sends only `outcomes_report`. It keeps the fields the protocol names, checks
  the type of each and drops the rest. `--json` is that filtered document, not
  the daemon's reply as sent.
- Task rows need `--rows`. The service can hold one de-identified reading
  across pages. The CLI retries an expired or inconsistent reading and gives
  up after three tries.
- Export creates a file with mode 0600 and never replaces one. A text cell that
  a spreadsheet would run as a formula gets a leading apostrophe.
- The rates have the same names as in History: Review coverage, Current
  acceptance, First-pass acceptance, Rework and Reopened in 7 days.

## Limits of the measurement

- First pass means the first review was Accept. If the person prompts again
  before marking Needs work, the next completion is a separate task. The rate
  misses that rework.
- The latest session row can hide earlier turns. Fresh completion events with
  known starts recover those turns between refreshes. A restart before the
  refresh can still lose an earlier completion.
- A T3 Code row without a matching `Stop` from local hooks is not recorded.
- Capture leaves out every turn the cloud ingest door admitted, whatever origin
  the sender gives. An agent on this Mac that reports through that door is left
  out too, until a prompt on this Mac starts a new turn in the session.
- `mature` leaves out acceptances older than the retention period. By then
  retention has deleted the tasks nobody touched again, and the rest would
  overstate reopening. With 7-day retention no acceptance can be mature, so the
  rate is always empty.
- A worker without a known turn can count with the wrong one. A start is the
  turn's latest prompt, so a prompt sent mid-turn can hide an earlier overlap.
- Processed tokens cover all local sessions on the dates, not the tasks.
- The rates describe reviewed work. They do not compare providers, because the
  person gives each one different work.

## Checks

The acceptance fixture has ten tasks: 5 accepted, 1 needs work, 1 discarded and
3 unreviewed. Coverage is 7/10, acceptance 5/7, first pass 4/7, rework 3/7 and
reopened in seven days 1/6. Duplicate completions and worker events change no
task total. The tests are `tests/test_outcome_*.py` and `OutcomeViewTests.swift`.

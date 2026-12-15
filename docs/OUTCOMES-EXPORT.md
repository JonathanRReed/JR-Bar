# Outcomes export

`jrbar outcomes` prints the totals for the agent work you reviewed.
`jrbar outcomes export` writes the same report to a JSON or CSV file. This page
lists every field in that output. [Track which agent work you
kept](user/outcomes.md) explains the feature and what each number means for
you.

Both commands ask the running JR-Bar for one report with the open
`outcomes_report` command in the [core protocol](CORE-PROTOCOL.md#outcomes).
The background service works out every count and rate. The command line adds
nothing up and reads none of the service's files.

## Commands

```sh
jrbar outcomes                                         # the last 7 days, in words
jrbar outcomes --days 30                               # 30 local dates ending today
jrbar outcomes --start 2026-11-30 --end 2026-12-06     # both dates included
jrbar outcomes --days 7 --json                         # the report document
jrbar outcomes --days 7 --json --rows                  # with one entry per task
jrbar outcomes export --days 30 --format json --output ./outcomes.json
jrbar outcomes export --days 30 --format csv --output ./outcomes.csv
jrbar outcomes export --days 30 --format csv --rows --output ./tasks.csv
```

| Flag | Applies to | Meaning |
| --- | --- | --- |
| `--days N` | both | The report covers `N` local dates and ends today. `N` is 1 to 366. The default is 7. |
| `--start YYYY-MM-DD` and `--end YYYY-MM-DD` | both | The report covers every date from `--start` to `--end`, with both included. Give both, without `--days`. A range holds at most 366 dates. |
| `--rows` | both | The output also lists the tasks. Without it the output holds totals only. |
| `--json` | `jrbar outcomes` | The command prints the report document in place of words. |
| `--format json` or `--format csv` | `export` | Required. It chooses the file format. |
| `--output FILE` | `export` | Required. It names the file to create. |

JR-Bar turns the dates into midnights in your report time zone, so a day with a
daylight-saving change is 23 or 25 hours long. Today is the current date in that
time zone.

| Exit status | Meaning |
| --- | --- |
| 0 | The report was printed or the file was written. |
| 1 | JR-Bar refused or is too old, the report could not be read, or the file could not be created. |
| 2 | A flag is missing or wrong. Nothing was asked of JR-Bar. |
| 3 | JR-Bar is not running. |

Every failure prints one sentence on standard error, and a failed export writes
no file.

## The JSON document, version 1

`jrbar outcomes --json` prints the document. `export --format json` writes the
same document to the file. The keys are sorted by name, the indent is two
spaces, the text is ASCII, and the document ends with a line break.

This example uses made-up data and shows `--rows` with one of ten rows. The
`groups` list is cut to one entry.

```json
{
  "as_of": 1797346800,
  "enabled": true,
  "end": "2026-12-06",
  "groups": [
    {
      "accepted": 3,
      "dimension": "provider",
      "eligible": 6,
      "first_pass": 2,
      "label": "codex",
      "reviewed": 4,
      "reworked": 2
    }
  ],
  "offset": 0,
  "partial": false,
  "resources": {
    "processed_tokens": null,
    "status": "building"
  },
  "retention_days": 30,
  "rows": [
    {
      "attempts": 2,
      "category": "code",
      "children": 2,
      "completed_at": 1796342400,
      "first_pass": false,
      "id": "task05",
      "minutes": 15,
      "provider": "codex",
      "reopened": false,
      "revision": 3,
      "reworked": true,
      "sessions": 1,
      "state": "accepted"
    }
  ],
  "start": "2026-11-30",
  "summary": {
    "acceptance": 0.7142857142857143,
    "accepted": 5,
    "attempts": 12,
    "coverage": 0.7,
    "discarded": 1,
    "eligible": 10,
    "entries": 9,
    "first_pass": 4,
    "first_pass_rate": 0.5714285714285714,
    "ignored": 0,
    "mature": 6,
    "minutes": 62,
    "needs_work": 1,
    "reopen_rate": 0.16666666666666666,
    "reopened": 1,
    "reopened_7d": 1,
    "reviewed": 7,
    "rework_rate": 0.42857142857142855,
    "reworked": 3,
    "timed_accepted": 4,
    "timed_entries": 5,
    "unreviewed": 3
  },
  "timezone": "America/Chicago",
  "total": 10,
  "version": 1
}
```

In the tables below, a count is a whole number of 0 or more. A time is a UTC
epoch second and can carry a fraction. A rate is a fraction from 0 to 1 that is
not rounded, or `null` when its denominator is 0. An identifier is 1 to 64
ASCII letters, digits, dots, hyphens and underscores, and starts with a letter
or a digit.

### Top level

| Field | Type | Meaning |
| --- | --- | --- |
| `version` | count | The document version. It is `1` for everything on this page. |
| `enabled` | true or false | Whether Track outcomes is on now. A report with tracking off still describes the records JR-Bar keeps. |
| `retention_days` | count | How many days JR-Bar keeps a task after its latest completion or decision. |
| `timezone` | text | The IANA name of the report time zone, such as `America/Chicago`. |
| `start` | date | The first date of the range, as `YYYY-MM-DD`. |
| `end` | date | The last date of the range. The range includes it. |
| `as_of` | time | When JR-Bar read the totals. Decisions made after it are not in the document. |
| `partial` | true or false | True when tracking was off for part of the range or the range reaches beyond retained coverage. Raising retention after a shorter limit or reaching the size cap can leave earlier dates incomplete. |
| `summary` | object | The totals for the range. |
| `groups` | list | The same tasks split by provider, by category, by workflow and, when JR-Bar knows a start, by overlap. |
| `resources` | object | The tokens all local sessions processed on the same dates. |
| `rows` | list | The tasks, newest first. It is empty without `--rows`. |
| `total` | count | How many tasks the range holds, ignored tasks included. With `--rows` it equals the length of `rows`. |
| `offset` | count | Always `0`. The command line joins the pages it reads. |

### `summary`

The tasks in a report are the ones that first finished on the dates of the
range. A decision counts whenever you made it, up to `as_of`. A review entry is
one Accept, Needs work or Discard that you have not undone.

| Field | Type | Meaning |
| --- | --- | --- |
| `eligible` | count | Tasks that are not ignored. It equals `accepted` + `needs_work` + `discarded` + `unreviewed`. |
| `reviewed` | count | Eligible tasks with at least one review entry. |
| `accepted` | count | Eligible tasks that are accepted now. |
| `needs_work` | count | Eligible tasks that need work now. |
| `discarded` | count | Eligible tasks that are discarded now. |
| `unreviewed` | count | Eligible tasks with no decision. |
| `ignored` | count | Tasks that are ignored now. No other field counts them. |
| `attempts` | count | Completions across the eligible tasks. |
| `first_pass` | count | Reviewed tasks whose first review entry was Accept. |
| `reworked` | count | Reviewed tasks with at least one Needs work or Reopen. |
| `reopened` | count | Reviewed tasks with at least one Reopen. Each task counts once. |
| `mature` | count | Tasks, not ignored, first accepted on the dates of the range at least 168 hours before `as_of`, with tracking on for all of those hours. The acceptance must fall inside the retained period, so seven days of retention leaves this count at zero. JR-Bar picks this group by acceptance date, so it can hold tasks that `eligible` does not. |
| `reopened_7d` | count | Mature tasks reopened within 168 hours of that first acceptance. |
| `entries` | count | Review entries across the eligible tasks. |
| `timed_entries` | count | Review entries with minutes entered. An entry of 0 minutes counts. |
| `timed_accepted` | count | Accepted tasks with at least one timed entry. |
| `minutes` | count or `null` | The sum of the minutes over `timed_entries`. It is `null` when there are none. |
| `coverage` | rate | `reviewed` / `eligible` |
| `acceptance` | rate | `accepted` / `reviewed` |
| `first_pass_rate` | rate | `first_pass` / `reviewed` |
| `rework_rate` | rate | `reworked` / `reviewed` |
| `reopen_rate` | rate | `reopened_7d` / `mature` |

### `groups`

Each entry counts the eligible tasks with one label in one dimension. Every
dimension covers the same tasks, so add counts within a dimension and never
across two. A label with no eligible task has no entry.

| Field | Type | Meaning |
| --- | --- | --- |
| `dimension` | identifier | `provider`, `category`, `workflow` or `overlap`. |
| `label` | identifier | For `provider`, the provider of the task's first attempt, such as `codex`. For `category`, one of `code`, `writing`, `research`, `other` and `uncategorized`. For `workflow`, `delegated` for a task with workers, else `multi_session` for a task with more than one top-level session, else `single_session`. For `overlap`, `observed`, `none_observed` or `unknown`. |
| `eligible`, `reviewed`, `accepted`, `first_pass`, `reworked` | count | The `summary` count of the same name for this label. |

The `overlap` entries say whether another task was running during the task's
first attempt. They come after the others, and there are none when JR-Bar knows
no start for the first attempt of any eligible task. A program that reads these
files must accept a report without them.

JR-Bar takes an attempt's start from its own event for that completion. It is
the latest prompt of the turn, or the first activity JR-Bar saw when the turn
had no prompt. JR-Bar keeps it only when it is before the completion, after
tracking was turned on, and not before an earlier completion of the same
session. Two attempts overlap when each starts before the other completes.

- `observed` means the first attempt overlaps an attempt of another task that
  is not ignored. The other attempt must have a known start and come from
  another session. Its task can be outside the dates of the report.
- `none_observed` means the first attempt has a start and no such attempt
  overlaps it. An attempt without a start could have.
- `unknown` means the first attempt has no start.

Workers never count as other work. The starts themselves are not in the
document. A CSV totals file has `overlap` lines only when the JSON document has
`overlap` entries.

### `resources`

| Field | Type | Meaning |
| --- | --- | --- |
| `processed_tokens` | count or `null` | The tokens all local sessions processed on the dates of the range. It is not the cost of the tasks in the report. It is a number only when `status` is `ready`. |
| `status` | identifier | `ready`, `disabled` when token history is off, `unavailable`, or the state of the token history, such as `building`. |

### `rows`

Rows are in the document only with `--rows`. They hold every task of the range,
ignored tasks included, with the newest `completed_at` first and ties in `id`
order.

| Field | Type | Meaning |
| --- | --- | --- |
| `id` | identifier | A random name for the task. It holds no session information. |
| `revision` | count | How many times the task has changed. |
| `state` | identifier | `unreviewed`, `accepted`, `needs_work`, `discarded` or `ignored`. |
| `provider` | identifier | The provider of the task's first attempt. It is `unknown` when JR-Bar has none. |
| `category` | identifier or `null` | `code`, `writing`, `research` or `other`. It is `null` when you set none. |
| `completed_at` | time | When the task first finished. |
| `attempts` | count | Completions in the task. |
| `children` | count | Worker sessions JR-Bar identified in the task. |
| `sessions` | count or `null` | Top-level sessions in the task. `null` means unknown. The task is still listed. |
| `minutes` | count or `null` | The review minutes you entered. `null` means unknown, and `0` means you entered zero. |
| `first_pass` | true, false or `null` | Whether your first review entry was Accept. It is `null` until you review the task. |
| `reworked` | true or false | Whether you marked the task Needs work or reopened it. |
| `reopened` | true or false | Whether you reopened the task. |

## The CSV totals file

`export --format csv` without `--rows` writes one line per figure. The header
is `section,dimension,label,field,value`. The lines keep this order:

1. Nine `report` lines for `version`, `enabled`, `retention_days`, `timezone`,
   `start`, `end`, `as_of`, `partial` and `total`.
2. Twenty-two `summary` lines, in the order of the summary table above.
3. Five `group` lines for each entry of `groups`, in the order JR-Bar sent
   them. The `dimension` and `label` columns are filled only on these lines.
4. Two `resources` lines for `processed_tokens` and `status`.

Every value is the JSON value of the same name. This is the start and the end
of the file for the made-up data above.

```csv
section,dimension,label,field,value
report,,,version,1
report,,,enabled,true
report,,,retention_days,30
report,,,timezone,America/Chicago
report,,,start,2026-11-30
report,,,end,2026-12-06
report,,,as_of,1797346800
report,,,partial,false
report,,,total,10
summary,,,eligible,10
summary,,,reviewed,7
summary,,,accepted,5
```

```csv
summary,,,minutes,62
summary,,,coverage,0.7
summary,,,acceptance,0.7142857142857143
summary,,,first_pass_rate,0.5714285714285714
summary,,,rework_rate,0.42857142857142855
summary,,,reopen_rate,0.16666666666666666
group,provider,codex,eligible,6
group,provider,codex,reviewed,4
group,provider,codex,accepted,3
group,provider,codex,first_pass,2
group,provider,codex,reworked,2
group,provider,claude,eligible,4
```

```csv
group,workflow,delegated,reworked,1
resources,,,processed_tokens,
resources,,,status,building
```

## The CSV task file

`export --format csv --rows` writes one line per task and no totals. The first
two columns repeat the document's `version` and `as_of` on every line. The
other columns are the row fields in the order of the rows table above.

```csv
version,as_of,id,revision,state,provider,category,completed_at,attempts,children,sessions,minutes,first_pass,reworked,reopened
1,1797346800,task01,2,accepted,codex,code,1796558400,1,0,1,12,true,false,false
1,1797346800,task03,2,accepted,codex,,1796450400,1,0,1,,true,false,false
1,1797346800,task04,2,needs_work,claude,code,1796396400,1,0,1,10,true,true,true
1,1797346800,task08,2,unreviewed,codex,code,1796180400,1,0,1,,,false,false
```

For the totals and the tasks from one reading, export JSON with `--rows`.

## How CSV cells are written

- The file is UTF-8 with no byte order mark. Every line ends with a carriage
  return and a line feed.
- `null` is an empty cell. True and false are `true` and `false`.
- A number is written as JSON writes it, with no thousands separator.
- A cell that holds a comma, a double quote or a line break is wrapped in
  double quotes, and each double quote inside it is doubled.
- A text cell that starts with `=`, `+`, `-`, `@`, a tab or a carriage return
  gets an apostrophe in front, so a spreadsheet shows it as text and does not
  run it as a formula. Number cells never start with one of those characters,
  because every number in the report is 0 or more.

No field in version 1 can hold a comma, a quote, a line break or one of those
first characters, because each text field is an identifier, a date or a time
zone name. The two quoting rules protect a later version that adds a field
with free text.

## The file that export writes

- Export creates a new file. When anything already has that name, including a
  link or a folder, export says so, exits 1 and leaves it as it was. It checks
  before it asks JR-Bar for the report and again as it publishes the file, so a
  file that appears in between is also kept.
- Only your account can read or write the file. Its mode is `0600`. Export
  does not change the folder's own permissions.
- Export writes to a scratch file beside the target and gives it the final name
  in one step. A reader sees the whole file or no file. A failed export removes
  its scratch file.
- The folder must exist. Export does not create it. It refuses a path that
  passes through a link you own.
- Export prints nothing but one line that names the file. To send a report to
  another program, pipe `jrbar outcomes --json`.

## What never leaves

- The command line sends only `outcomes_report`. It never sends
  `outcomes_review`, the command that returns aliases and review history, and it
  never changes a decision.
- It keeps only the fields in the tables above and drops any other field in the
  reply. An alias cannot be exported, and no flag turns that on.
- Each kept field must have the type in its table. When one does not, the
  command names the field, never its value, exits 1 and writes nothing.
- The output holds no prompt, message, code, session title, session ID, file
  path, branch name or account name. JR-Bar does not store those for outcomes.
- A task `id` is random. It lets you match a row between two exports made while
  JR-Bar still keeps the task.
- The file stays where you put it. JR-Bar does not upload it, and Delete all
  cannot remove it.

## Reading every task

JR-Bar returns at most 100 rows per reply, so `--rows` reads page after page.
JR-Bar reads its records once, for the first page, and keeps that reading in
memory for the pages that follow. Every page then holds the same totals and
the same `as_of`. A task or a decision that arrives during the read is in the
next report.

The kept reading holds only the fields on this page, for at most 50,000
tasks. JR-Bar keeps one reading at a time. It drops the reading after the last
page, when another read with `--rows` starts, when you delete the records, and
when you change an outcome setting such as Track outcomes. It never serves a
reading that is more than 60 seconds old. When JR-Bar drops the reading during
a read, the read starts again from the first row. The token that names the
reading is not written to the output.

The command line checks every read the same way. It names the first page's
dates in every later request, so a read that runs past midnight stays on one
range. It compares each page's dates, time zone, `total`, `summary` and
`groups` with the first page's. A difference starts the read again from the
first row. The same happens when the rows do not add up to `total` or a task
appears twice. After three reads that do not settle, the command exits 1 and
asks you to try again. The published `as_of` is the first page's.

A JR-Bar from before readings were kept reads its records again for every
page. The command line still reads all of its rows, and those checks are what
notice a task or a decision that arrived between two pages. That read costs
JR-Bar one full read of its records for every 100 tasks.

## Versions

The command line reads version 1 only. For any other `version` it exits 1 and
asks you to update JR-Bar and `jrbar` together. A later JR-Bar can add fields
to version 1, and the command line drops the ones it does not know. A program
that reads these files should check `version` and ignore columns and keys it
does not know.

A JR-Bar that does not offer outcomes makes the command exit 1 with "the
running JR-Bar is too old to report outcomes".

## Limits

- JR-Bar must be running. The command line does not read the records file, so
  there is no offline report.
- A report covers at most 366 dates and only the tasks JR-Bar still keeps.
  Tasks past the retention limit are gone, and `partial` says when that affects
  a range.
- A CSV file holds one table. The totals file has no tasks and the task file
  has no totals.
- Times are UTC epoch seconds. The files have no local date column. Convert
  `completed_at` with `timezone` when you need the local date.
- Rates are not rounded. `null`, or an empty CSV cell, means the denominator was
  0. The command line shows it as "Insufficient data".
- An edit that changes only an alias does not change the totals, so a read of
  several pages does not notice it. Only `revision` could differ, and no alias
  is exported.
- `processed_tokens` covers every local session on those dates. Do not divide
  it by the task counts.
- The report has no dollar figures and no time saved, and it does not rank
  providers. The task counts are small, and you give different agents different
  work.
- `mature` needs 168 hours after an acceptance, so a report that ends today
  usually has a `reopen_rate` of `null`.

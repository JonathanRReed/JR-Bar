# Track which agent work you kept

A finished session does not tell you whether the work was any good. Track
outcomes lets you record that yourself. You mark each finished task as
accepted, needing work or discarded, and JR-Bar adds up the totals. Everything
stays on this Mac.

## Turn it on

Tracking is off until you turn on **Settings > Advanced > Privacy > Track
outcomes**. JR-Bar records only work that finishes after that. It does not
import past sessions or read transcripts to fill in older tasks.

Each time a top-level session on this Mac finishes its work, JR-Bar adds a task
to your review list. Workers are counted inside their parent's task.
Failures, cancelled runs, sessions closed before they finished, and sessions on
another Mac or in the cloud are not added.

## Review finished work

Open **History > Review**. It offers three lists.

- **Pending** is where Review opens. It lists the tasks you have not reviewed.
- **Needs work** lists every task waiting for another pass, including ones you
  reopened.
- **All** lists every task JR-Bar still keeps, including ones you ignored. The
  task with the latest attempt comes first, so a task that gets another attempt
  moves to the top.

![The Review list with synthetic tasks waiting for a decision](../../media/outcomes-review-light.png)

| Action | What it records |
| --- | --- |
| Accept | You can use the work. |
| Needs work | The work needs another pass. |
| Discard | You will not use the work. |
| Ignore | This was not a task. It leaves every total except the ignored count. |
| Reopen | Work you accepted needs another pass after all. |
| Link to task… | This completion belongs to another task that is unreviewed or needs work. |
| Undo | Takes back the latest change. Use it again to go back further. |

A reviewed task leaves Pending. Find it under All to reopen it or undo a
mistake.

When the session behind a task's latest attempt is still listed in JR-Bar, the
task shows an **Open session** button. JR-Bar
looks for the match each time Review loads. It does not store or export it.

You can give a task an alias and a category at any time. With Accept, Needs work
or Discard you can also enter the minutes you spent on that review. Leave them
blank if you don't know. A blank means unknown, and 0 means you chose zero.
To fix the minutes later, select the task and choose **Correct last review
time…**. Enter a new number, or empty the field to set the minutes back to
unknown.

If exactly one task from a session is marked Needs work, that session's next
completion joins it as another attempt. The task stays in Needs work until you
decide again. JR-Bar does not guess in any other case. Link the two yourself.

Only you can set an outcome. An approved permission, a passing build or an
agent saying it is done never counts as Accept. A review does not change your
files or send anything to an agent.

## Read the report

Open **History > Outcomes** and choose Today, 7 days, 30 days or Custom. The
**Summary** shows the totals. Under **Compare tasks** you can group them by
provider, category or workflow. **Tasks** lists the tasks behind the totals.
Select one to see its details and history.

![The Outcomes report with synthetic totals for seven days](../../media/outcomes-report-dark.png)

A report covers tasks that first finished on the dates you chose, in the
time zone set under **Report time zone** beside Track outcomes. It uses every
decision made up to the time shown on the report, so last week's numbers change
if you review last week's work today. Ignored tasks are left out and counted
separately.

| Number | How it is worked out |
| --- | --- |
| Review coverage | Reviewed tasks / all tasks in the report |
| Current acceptance | Tasks accepted now / reviewed tasks |
| First-pass acceptance | Tasks whose first review was Accept / reviewed tasks |
| Rework | Tasks ever marked Needs work or reopened / reviewed tasks |
| Reopened in 7 days | Tasks reopened within 168 hours of their first Accept / mature tasks |
| Review time | The sum of the minutes you entered, with how many reviews had minutes |

- A task counts once, however many attempts, sessions or workers it took.
- An unreviewed task is not a failure. It lowers Review coverage and no other
  rate.
- An undone decision counts nowhere.
- A **mature** task was first accepted on the dates you chose, at least 168
  hours ago, with tracking on for those hours. An acceptance older than your
  **Keep tasks for** limit is left out. This group is picked by acceptance date,
  so it can differ from the other tasks in the report.
- A rate with nothing to divide by says "Insufficient data".
- Processed tokens, when shown, cover all local sessions on those dates. They
  are not the cost of the tasks in the report.

### Work that ran at the same time

**Compare tasks** also offers **Overlap** when JR-Bar knows when at least one
task in the report started. It compares tasks by whether another task was
running during their first attempt.

| Group | What it means |
| --- | --- |
| Observed | Another task had an attempt running for at least part of the first attempt. |
| None observed | JR-Bar saw no other task running then. One whose start it does not know could have been. |
| Unknown | JR-Bar does not know when the first attempt started. |

- An attempt runs from your latest prompt in that turn to its completion. When
  JR-Bar saw no prompt, it runs from the first activity JR-Bar saw. The time can
  include waiting for you.
- One task that starts just as another finishes does not overlap it.
- Workers, ignored tasks, other attempts at the same task and other tasks from
  the same session are not counted as other work. Linked tasks are one task.
- The other task can have finished outside the dates you chose, as long as
  JR-Bar still keeps it.
- JR-Bar knows a start only when its own record of the completion has one and
  the start came after you turned tracking on. It never guesses one. Work
  recorded before JR-Bar kept starts stays Unknown.

For example, with made-up times, task A ran from 10:00 to 10:20, B from 10:15
to 10:40, and C from 10:40 to 11:00. A and B are Observed. C is None observed,
because B finished as C started.

A difference between the groups does not show that running tasks together
helped or hurt. You choose which tasks to run together, and some groups hold
only a few tasks.

## A seven-day example

These numbers are made up. The report covers 9 to 15 December 2026 and is read
on 15 December. Ten tasks finished:

- Four were accepted on the first review. One of them was reopened and still
  needs work.
- Two were marked Needs work, then accepted after a second attempt.
- One was discarded.
- Three have not been reviewed.

| Number | Result |
| --- | --- |
| Tasks | 5 accepted, 1 needs work, 1 discarded, 3 unreviewed |
| Attempts | 12 |
| Review coverage | 7 of 10, 70% |
| Current acceptance | 5 of 7, 71% |
| First-pass acceptance | 4 of 7, 57% |
| Rework | 3 of 7, 43% |
| Reopened in 7 days | Insufficient data, 0 mature tasks |

The reopen rate is empty because none of the six first acceptances is 168 hours
old yet. That is normal for any 7-day report that ends today. To see a rate,
choose dates that ended at least a week ago. If the same ten tasks had finished
and been reviewed between 30 November and 6 December, a report for those dates
read on 15 December would have 6 mature tasks and a reopen rate of 1 of 6, 17%.

## Use it from the command line

```sh
jrbar outcomes --days 7
jrbar outcomes --start 2026-11-30 --end 2026-12-06 --json
jrbar outcomes export --days 30 --format csv --output ./outcomes.csv
```

The command line shows the same totals as History, with the same rate names, and
cannot change a decision. JR-Bar must be running.
Export is only available here. It writes totals unless you add `--rows`, never
includes an alias, and refuses to replace a file that already exists.
[The export format](../OUTCOMES-EXPORT.md) lists every field.

## What is stored

JR-Bar keeps the records in `~/.local/state/jrbar/outcomes.sqlite3`, a file
only your account can open.

- **Stored:** a random task ID, the provider, start, completion and decision times,
  your decisions, minutes, category and alias, and a hash of each completion and
  session ID. The hashes stop JR-Bar counting a completion twice. Someone who
  already has a session ID could use them to check whether it is in the file.
- **Not stored:** prompts, messages, code, session titles, session IDs, file
  paths, branch names and account names.

An alias is whatever you type, so leave out client names you would not want on
disk. Aliases show in History and never in an export. While account names are
hidden in JR-Bar, aliases are hidden too and cannot be edited. JR-Bar keeps
previous aliases for Undo until the task expires or you delete the records.

JR-Bar never uploads outcomes or syncs them to another Mac. They are not part
of webhooks, the dashboard feed or the diagnostic export. Other programs running
under your account can ask JR-Bar for the totals and the task list without
aliases.

## How long it is kept

JR-Bar keeps a task for 30 days after its latest completion or decision. Under
**Keep tasks for** you can choose 7, 30, 90 or 365 days. A shorter choice deletes
older tasks at once, after you confirm. **Keep tasks for** and **Report time
zone** show beside Track outcomes while it is on.

Turning Track outcomes off stops new records and decisions and keeps what is
there. **Delete all…** is separate. It removes every task and decision, keeps
your tracking settings, and works while tracking is off. JR-Bar cannot delete
files you exported or copies in your backups.

## Updating from an earlier version

Updating leaves tracking off and changes none of your settings or history.
There is nothing to migrate. If the app is newer than the background service it
is connected to, Review and Outcomes ask you to update the service.

If the outcomes file is damaged, JR-Bar moves it aside and tracking stays off
until you turn it on again. JR-Bar deletes the damaged copy after 30 days, or
when you choose Delete all….

## Limits

- The rates describe only what you reviewed. They say nothing about unreviewed
  tasks.
- They do not rank providers. You give different agents different work, and a
  few tasks can move a rate a long way.
- They do not show time saved, money saved or how productive someone is.
- Each finished turn can become its own task. A long session with many turns
  adds many tasks unless you link them.
- First-pass acceptance looks only at your first review of a task. If you prompt
  the agent again before you mark the task Needs work, the next completion
  becomes a separate task, and accepting it counts as a first pass.
- JR-Bar records what each session looks like when it refreshes. If a session
  finishes several times between two refreshes, only the last completion is
  recorded. If it finishes and you send another prompt before the refresh, that
  completion is missed.
- A T3 Code session is recorded only when the agent's own hooks on this Mac
  report that it finished.
- JR-Bar leaves out every turn it receives through cloud ingest, whatever origin
  name the sender uses. That includes an agent on this Mac that reports through
  cloud ingest. If you then prompt the same session on this Mac, that turn is
  recorded.
- With **Keep tasks for** set to 7 days, Reopened in 7 days always says
  "Insufficient data". JR-Bar leaves out an acceptance by the time it is 168
  hours old.
- A worker counts with the turn that was running when the worker finished. When
  JR-Bar does not know when a turn started, it uses the turn that finished
  nearest in time, which can be the wrong one. A worker that outlives its turn
  counts with the next turn if it finishes during it. This changes only worker
  counts and the workflow groups, never a decision or the Summary.
- Overlap misses work JR-Bar could not time. A prompt you send while an agent is
  still working also moves that attempt's start to the later prompt, so an
  earlier overlap can be missed.
- JR-Bar keeps at most 50,000 completions, counting workers. Past that it
  deletes about the oldest tenth of its records.
- A report says "Tracking covers only part of this period" when tracking was off
  for part of its dates, or when the dates start before your retention limit. In
  the second case, tasks you reviewed or reopened later outlast the others, so
  the rates can lean toward them.

## Building on it

- For your own charts, use the JSON or CSV output. Check `version` and ignore
  fields you don't know.
- A local tool can ask for the same totals with the `outcomes_report` command in
  the [core protocol](../CORE-PROTOCOL.md#outcomes).
- A new number, category or breakdown starts in that protocol section and is
  worked out by the background service, so History and the command line agree.
- A new provider needs no outcomes code once JR-Bar can tell when its top-level
  sessions finish.

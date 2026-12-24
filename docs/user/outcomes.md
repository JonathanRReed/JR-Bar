# Track which agent work you kept

A finished session does not tell you whether the work was any good. Track
outcomes lists each agent session that finishes on this Mac, and you say whether
you kept the work. Everything stays on this Mac.

## Turn it on

Tracking is off until you turn on **Settings > Advanced > Privacy > Track
outcomes**. JR-Bar records only work that finishes after that. It does not
import past sessions.

A session appears once, however many turns it has. Workers, failures, cancelled
runs, and sessions on another Mac or in the cloud are not listed.

## Review finished work

Open **History > Review**. Each line is one session, with its title, its
project, when it last finished and the commits found in its folder.

![The Review list with ten synthetic sessions](../../media/outcomes-review-light.png)

Select a session and choose one answer. The next session is selected for you.

| Answer | Key | Use it when |
| --- | --- | --- |
| Kept | K | You used the work. |
| Not kept | N | You did not use it. |
| Skip | S | There was nothing to keep, or you don't want to say. |

The up and down arrows move between sessions. **Undo**, or ⌘Z, takes back your
last answer, and pressing it again goes back further. **Open session** appears
while JR-Bar still lists the session.

A session you have not answered stays in **To review** for seven days after its
last turn. Then it leaves that list and counts as not reviewed. **All** shows
every session JR-Bar still keeps, and you can change any answer there.

An answer covers the whole session. If the session runs again later, your
answer stays until you change it.

A session with no title that JR-Bar can find shows its project, date and time.

### What the commits mean

JR-Bar asks git which commits were made in the session's folder, from the
session's start to its latest turn, and whether they are on the main branch.

- If you or another agent committed in the same folder at that time, those
  commits are counted too.
- A commit that was rebased or cherry-picked onto the main branch counts as on
  it. A squashed one does not.
- "No commits found" does not mean the work was lost. It may not be committed,
  or it may be in another folder.

This only helps you remember. JR-Bar never answers for you, and neither does a
commit, a passing build or an agent that says it is done. JR-Bar reads the
folder and changes nothing in it.

JR-Bar looks inside a session's folder only while Review is open. If macOS
protects that folder, as it does Documents and Downloads, macOS may ask whether
JR-Bar can read it. Until you answer, the line says "Commits not checked".
Choose Refresh afterwards. If you say no, it says "No access to its folder", and
everything else in Review still works.

## See the totals

Open **History > Outcomes** and choose 7 days or 30 days. It says how many
sessions you kept, with one line for each project.

![The Outcomes totals with synthetic projects](../../media/outcomes-report-dark.png)

A session belongs to the time its latest turn finished. The page says so when
the records do not go back far enough to cover the range.

## Use it from the command line

```sh
jrbar outcomes                            # the last 7 days
jrbar outcomes --days 30 --csv > kept.csv # one line per session
jrbar outcomes --days 30 --json
```

JR-Bar must be running. The command cannot change an answer. The CSV has the
finish time, provider, project, answer and number of turns, and never a title.

## What is stored

JR-Bar keeps the records in `~/.local/state/jrbar/outcomes.sqlite3`, a file only
your account can open.

- **Stored:** the provider, start and finish times, your answers, and a hash of
  each session and turn ID. Someone who already has a session ID could use the
  hash to check whether it is in the file.
- **Not stored:** prompts, messages, code, titles, projects, session IDs, file
  paths, branch names and account names.

JR-Bar looks up titles and projects when you open the page, from its own History
and from the first and last lines of the Claude and Codex transcripts on this
Mac.

JR-Bar never uploads outcomes or syncs them to another Mac. Other programs
running under your account can ask JR-Bar for the totals and for the lines in
the CSV.

## How long it is kept

**Keep outcomes for** sets 7, 30, 90 or 365 days, counted from a session's
latest turn or your latest answer. It starts at 30. A shorter choice deletes
older sessions at once, after you confirm. JR-Bar keeps at most 50,000 turns and
then deletes the oldest tenth.

Turning Track outcomes off stops new records and answers and keeps what is
there. **Delete all…** removes every session and answer, and works while
tracking is off.

If the file is damaged, JR-Bar moves it aside and tracking stays off until you
turn it on again. JR-Bar deletes the damaged copy after 30 days, or when you
choose Delete all….

## If you used an earlier build

Earlier builds listed every turn as its own task. JR-Bar turns those records
into one line per session the first time it opens them, and keeps every turn.
Accepted became Kept, Discarded became Not kept and Ignored became Skipped. Work
marked Needs work is waiting for an answer again.

Review minutes, categories, aliases, links and worker runs are no longer used.
They stay in a copy beside the file, `outcomes.sqlite3.before-sessions`. JR-Bar
keeps that copy as long as **Keep outcomes for** says, counted from the day it
was made, and also while tracking is off. **Delete all…** removes it at once.

## Limits

- The totals describe only what you answered. They do not rank providers, since
  you give different agents different work.
- If JR-Bar's background service restarts while a session is finishing several
  turns in a row, it can miss the earlier ones.
- A T3 Code session is listed only when the agent's own hooks on this Mac report
  that it finished.

# Work ledger (conductors and workers)

The work ledger is the shared record between a **conductor** session and the
**worker** sessions it dispatched. The conductor breaks a goal into items, stands
up one session per item, and then learns what each worker did by reading a
record — not by reading the worker's transcript.

That is the whole point. A transcript has to be interpreted, it grows without
bound, and it can carry an instruction. The ledger carries schema-bounded fields
instead: a worker writes a status, a summary, and pointers to what it produced,
and the conductor reads them as data.

## When you want a conductor

Use one when a goal is too large for a single session and splits into pieces
that can run at the same time — "clear the flaky-test backlog", "push these six
pull requests green". Each piece gets its own session, its own context, and its
own tab you can open and steer.

A piece qualifies as a work item only when all three hold:

1. **Independent** — it does not consume another item's output. Two pieces that
   hand off to each other are one item.
2. **Assertable** — you can name its completion condition before it starts.
3. **Long-running** — long enough that you would plausibly want to watch it.

Fewer than two qualifying items means one long session is the better shape, and
a conductor would only add overhead.

To start one, open a session on the **`kirocrew-conductor`** agent (see
[Agents](agents.md) for the per-session, per-thread and per-cron selectors), which
is what a conductor mode chat runs on, and give it the goal. Its operating procedure ships as the `goal-conductor` skill.
`kirocrew-ledger-conductor` is a deprecated alias of the same spec, kept for one
release so an existing session or cron that names the old string keeps resolving.

## The item

An item is the unit of dispatch. It holds:

| Field | Written by | What it is |
|---|---|---|
| `title` | conductor | what the item is, up to 200 chars |
| `acceptance` | conductor | the completion condition, stored verbatim |
| `round` | conductor | which dispatch round the item belongs to |
| `decision` | conductor | what the conductor decided and why |
| `verdict` | conductor | the acceptance evaluator's answer |
| `fails` | conductor | how many acceptance attempts came back `fail` |
| `state` | conductor | `open`, or terminal: `accepted` / `rejected` / `abandoned` |
| `status` | worker | `progress` / `done` / `blocked` / `question`, and `reply` while `work_ledger.remote_dispatch` is on |
| `reason` | worker | on `blocked` / `question`, when only a person can move it: `approval` / `needs_human` |
| `wake_at` | worker | on `progress`, when the worker will resume: an ISO-8601 time with a zone, at most 24 hours ahead |
| `summary` | worker | the worker's own account, up to 500 chars |
| `artifacts` | worker | pointers to what it produced |
| `pr` | worker | a pull-request number it produced |
| `discussion` | worker | only when it hosts a discussion: where it stands, shown on the goal board as a discussing row |
| `plan` | conductor (`rank` also the person) | where the item sits on the board's plan; see [The board plan](#the-board-plan) |

The conductor writes its half with `work_ledger_record` (one action per call:
`goal`, `create`, `bind`, `decide`, `verdict`, `accept`, `close`, `plan`,
`release`) and reads the
ledger back with `work_ledger_read`. When it relays an item's question to the
person, it records what the item needs, why, each option with what it leads to,
and its pick with `work_ask_record`, a deferred tool it loads first; the
person's welcome shows that record, and `decide` or `close` clears it. A patrol
cycle reads it with `compact=true`
(status columns and derived flags only); `item_id`, `state`, `since` and
`events` narrow a full read. A compact or `item_id` read carries only the goal's
first line, at most 200 characters and ending in `…` when cut; a read without
either carries the whole goal, and `goal_id` / `goal_version` say whether it
changed. A reply over the tool-result limit comes back as
valid JSON marked `truncated`: event tails go first, then oversized acceptances
are elided, then rows are dropped (closed first, then open oldest-created), and
the newest open item is always kept. A worker writes its half with
`work_report` and reads its own item with `work_brief`. A conductor whose ledger
files read as damaged or missing rewrites them from the crew log with
`work_ledger_rebuild`: every accepted write was recorded there, so the files are a
cache of that record. It takes no arguments, acts only on the caller's own ledger,
and is refused when the crew log is off.

The two sets are disjoint, and that is enforced by the tools rather than by a
rule: the reporting tool takes no parameter that names a conductor field, so a
worker cannot write a verdict, a state, or its own acceptance condition.

## The board plan

A conductor can plan its board the way a scrum team does. Every key is optional,
and an item with no `plan` is stored and read exactly as before.

| `plan` key | What it is |
|---|---|
| `level` | `epic`, `story` or `task`; no level reads as a story. An epic is never dispatched: its stories are, and a sub-task is done by its story's worker |
| `parent` | the `it_` id of its epic (for a story) or its story (for a task, which needs one); an epic takes none. Every link goes exactly one level down, and a level change that would strand an item under it is refused |
| `backlog` | `true` while the item is stored but not started; `false` holds it in the sprint before its worker binds. With no key the item decides: a story with a worker is in the sprint, and one with none is in the backlog (`work_plan_vocab.in_backlog`) |
| `rank` | a finite number, lower is sooner: the backlog's order. The person's drag on the board writes it |
| `step` | `todo`, `mocks`, `build`, `review`, `merged` or `released`. A read moves it forward by itself; see below |
| `release` | the name of the release the item ships in |
| `tags` | up to 8 free labels, each up to 32 chars |

The sprint is the item's `round`: an item not in the backlog is in the sprint of
its round. Whether a story is in the backlog is worked out on every read and never
written, so a board whose conductor never planned shows its waiting stories (no
worker, no `backlog` key) as backlog rows without a write to its ledger. The board header holds the release list, `releases`: up to 16, each
`{name, state, note?, shipped_at?}`, with `state` `planned` or `shipped`. A 17th
name is refused: update a release instead of adding one.

- `create` with `plan={"backlog": true, "rank": 3}` stores an item before you
  dispatch it. A marked backlog item, an epic and a sub-task (`level: "task"`, done by
  its story's worker) take no seat in the goal's `concurrency_cap` (the store's
  own open bound still counts them), and none of them can be bound, locally or on
  another crew; a plan write that would make a bound item one of them is refused.
  None of them is flagged stale or holds the patrol's person-wait hold open: no
  worker owes it a report. A backlog story is the conductor's next move while a
  seat is free, so the patrol holds only once every seat is taken.
- `plan` with `item_id` and `plan` lays the given keys over the item's plan: a
  key given replaces, a key given as `null` clears, a key left out keeps.
  `{"backlog": false}` pulls the item into the sprint, which takes a seat and is
  refused with `goal_concurrency_cap_reached` when none is free. `false` is stored
  and keeps it in the sprint until its worker binds. `null` clears the key: that
  takes a seat too (refused the same way when none is free), as any unmarked
  story holds one, but the item stays a backlog row until a worker is bound.
- `release` with `release={name, state?, note?}` adds a release or updates the
  one it names. Shipping it stamps `shipped_at` once.
- `work_ledger_read`'s `conductor.next_pick` is the item to pull and dispatch
  next when a seat frees: the lowest-ranked open backlog story with no worker,
  marked or not (never an epic or a sub-task), unranked ones after ranked ones,
  oldest first. It is derived on every
  read and never stored. A compact read carries each planned row's `plan`.
  The Board's read also sends `conductor.seats_held`, the seats the cap counts
  (`null` until a goal is recorded). It can exceed the stories with a worker,
  because an unmarked story with no worker is a backlog row yet holds a seat.
- A work-ledger patrol turn ends with two `[seats]` lines when the board has
  something to start or close (a Conductor is sent the first only when it
  changed since the last one it was sent, and the second once per context;
  its own session ledger's snapshot at the top of a patrol turn follows the
  same rule: whole once per context, then only the rows that changed),
  counted the same way: the stories holding a seat
  with no worker, then, only while a seat is free (`concurrency_cap` minus the
  seats held, or with no goal recorded), the marked backlog and its next pick,
  the room on this computer and each crew, and the finished worker sessions still
  open; then one fixed instruction. A full board's backlog adds nothing. A
  finished worker is counted once per session, named by its newest closed item,
  and never while an open item uses that session; a crew's, only while
  `session_close(crew=)` can reach that crew.

A planned item's `step` moves by itself on every read (`work_plan_vocab.shown_step`),
so the conductor writes `todo`, `mocks` and `build` and never the rest:

| What happened | Step a read shows |
|---|---|
| a worker's report carried a `pr` | `review` |
| the item is accepted and has a `pr`, or its bar is `pr_merged` | `merged` |
| the item is merged and the release its `release` names is `shipped` | `released` |

A move only goes forward: a step written by hand that is already further along
is kept. The moved step is derived, never stored, so a closed item still reaches
`released` when its release ships. `work_ledger_read` and the Crew board show
it; the `goal-board` page, which reads the crew log's fold, shows the stored step.
In `work_ledger_read` an item with no `plan` gets none.

The Crew board's read goes further, so a board nobody planned still shows each
story's step. An open story with no pull request reads `todo` with no worker
bound and `build` with one, and a pull request GitHub reports merged (the
board's `pr_facts`) reads `merged`; a stored `mocks` is never moved to `build`.
It is the read's `plan.step` only: the item keeps no plan. The same read gives
each bound row `runs_on`, the crew its worker runs on or this machine's own name.

The person's drag on the Crew board writes only `plan.rank`, and only on a backlog
row (an unplanned story with no worker is one), as a `rank` entry
with actor `person` (`dashboard/handlers/crew_board_rank.py`, through
`POST /api/crew-board/action` with `action: "rank"`). The rest of the plan stays
the conductor's. Every plan write lands as a `plan` event on the item, and the
whole committed plan rides its crew-log entry, so a rebuild restores it.

## The crew log must be on

Every write here is recorded in the crew log, so the whole board depends on it.
The crew log is on by default. With `KIROCREW_CREW_LOG` set to a falsy value (`0`,
`false`, `no`, `off`) or to any value it does not recognise at gateway start, `work_ledger_record` and `work_report` both
answer `409 crew_log_off`, and `work_ledger_rebuild` is refused for the same reason.
Reads are unaffected. To switch it back on, unset the variable (or remove it from
`~/.kiro/crew/.env`) and restart the gateway.

A deployment that sets the flag off has no board writes at all, so leave it on
wherever a conductor runs, rather than discovering the refusal from a worker that
cannot report.

**The acceptance condition is named before dispatch, not after.** It is one of
six kinds: `pr_checks` (a pull request's checks are all green), `pr_merged` (a
pull request has merged), `edition_check` (a check an installed edition
provides through `kirocrew acceptance-check`, for work that lands where the
evaluator cannot read it itself), `git_commit` (a local branch, named by an
absolute repository path, has a commit past a base sha), `file` (a path
exists), or `human_approval`
(you accept it — legitimate for a design review,
and never machine-evaluated). There is deliberately no "run this command" kind,
so "the tests pass" is expressed as `pr_checks` on the pull request that carries
the work, and CI's verdict is the one that counts.

A condition may name a value that only exists once the item starts — a pull
request number is the common case. The conductor stores it as `TBD`, the worker
reports the real number, and the conductor promotes it into the condition by
hand after looking at it. A worker's claimed `pr` is never read as the bar,
because a worker that could fill in its own bar could point it at somebody
else's already-green pull request.

Limits: 32 open items per conductor (an item in a terminal state -- accepted,
rejected, abandoned -- does not count toward the open cap). There is no limit on
how many items a board creates over its life. Every item stays on the board, listed
and readable. In a conductor mode chat's Milestones list you can hide a milestone
that was not done (the Hide button on its row): that hides its row in your browser
only, the list's count and Recap still count it, "Show again" under the list brings
it back, and the board itself keeps the item. The crew log's fold, which feeds a crew's status and the pipeline
board, keeps open items and
the 32 most recently closed items whole and only counts older closed ones, so it is
bounded by what is open, not by history. Those counts (the conductor header's
`created_total`, and "N of M items accepted" in a crew's status) still cover every
item the board ever created. A conductor may dispatch a
conductor only once by default — depth is capped at 2, so a second-level
conductor's own children are workers. An operator who runs a deeper
organization raises the cap with `work_ledger.max_depth` (2 to 10); `work_ledger_read`
reports the cap in force as `max_depth`, and a `depth_exceeded` refusal names
the setting. Lowering the cap does not close ledgers that are already open: it
refuses new ledgers and new items at the levels it removes. A bound team lead's or
goal conductor's `work_report` runs without an approval prompt: their allowed
tools include `@kirocrew-work/work_report`, as every worker's do, so a deeper run
that nobody watches still wakes its parent. The pipeline and security conductors
keep it gated. A worker holds one open item at a time.

## Other refusals

With the crew log on, a write can still be refused. Each answer carries a `code`:

| Code | What happened | What to do |
|---|---|---|
| `503 crew_log_unrecorded` | The store took the write but the crew log did not confirm it, so the write is undone and counts as not done. If the undo itself fails, the board turns `cache_dirty`. | When the message says the write has been undone, retry it; that holds for a `create` too, whose item was removed. When it says the write could not be undone, read the board before retrying (a `cache_dirty` refusal: see the next row). |
| `409 cache_dirty` | An undo failed, so the board's files may not match the record. Reads and writes of the board (`work_ledger_read`, `work_ledger_record`, `work_brief`, `work_report`) are refused until it is repaired. | Run `work_ledger_rebuild`. To keep the files as they stand instead, remove the marker file the message names. |
| `400 work_entry_too_large` | The write does not fit one crew-log line. | Shorten the fields you sent. |
| `400 work_item_too_large` | The item predates the record and, written whole, does not fit one line; usually its acceptance is too large. | The conductor shrinks it with `work_ledger_record action=accept` and a smaller acceptance. |
| `409 crew_log_incomplete` | `work_ledger_rebuild` refused: the crew log cannot rebuild this board completely (an unreadable unit, or a goal the log never recorded). | Follow the message: repair those units, or record the goal again, then rebuild. |

## Dispatch order: create, bind, seed

The conductor mints the item, attaches the session, and only then sends the seed
prompt. That order is not cosmetic. Binding before seeding means a worker's
first `work_brief` always finds its item; the other order leaves a running
worker with no binding, which is neither visible in the ledger nor recoverable.
A bound item with no seed is visible, and gets seeded on the next cycle.

The seed is the worker's whole contract. A worker session inherits no context
from the conductor beyond it.

## `work_brief` — what a worker reads

A dispatched worker calls `work_brief` first. It takes no arguments: which item
you are bound to is resolved from your own session, never supplied. It returns
the item's `title` and `acceptance` — together, the definition of done — plus
the round, the conductor's latest `decision`, your own last reported status, and
your own `session_key`: the key your item is bound to, which session tools such
as `session_rename` take as a target on an agent that mounts them. It is never
another session's key. A dashboard conductor reads its own key as
`conductor.slot_key` in `work_ledger_read`.

**`decision` is the only field to read as an instruction.** Everything else it
returns is state. It does not return the conductor's goal or any sibling item: a
worker has neither.

A session that is not a dispatched worker gets `not_bound`, which is also how a
root conductor learns it has no parent, and how a `kirocrew-worker` started with
`spawn_run` learns that its task message is the whole task. A worker calls
`work_brief` first whatever its first message says, so it never works out for
itself whether it is bound, and one that is bound cannot skip its brief. Only
`work_brief`'s refusal names the message as the task: a refused `work_report`
may come from a worker whose item moved to another session.

## `work_report` — what a worker writes

One call, four statuses, and a fifth under a Feature Preview:

| `status` | Meaning | Who acts next |
|---|---|---|
| `progress` | moving, nothing needed from anyone | nobody |
| `blocked` | an external dependency stopped the work | the conductor clears or re-plans around it |
| `question` | a decision the conductor owns is needed | the conductor answers |
| `done` | the worker claims acceptance is met | the conductor verifies |
| `reply` | the worker's answer to a follow-up the conductor sent it; needs no evidence and claims nothing finished. Accepted only while `work_ledger.remote_dispatch` is `true` (default `false`, read on every call); with it off, `reply` is refused as an unknown status. Like any report it replaces the item's last status, and like `done` it leaves the next move with the conductor, so it is never flagged `stale` | the conductor relays it |

**`blocked` and `question` differ by who must act.** That is why they are
separate values and not one "stuck". A build the worker does not control is
`blocked`; a choice only the conductor can make is `question`.

**`reason` says when a `blocked` or `question` report waits on a person.**
`approval` means a tool approval timed out or is waiting, and `needs_human`
means the worker says only a person can unblock it: credentials or a
permission, spend, an irreversible step or deleting someone else's work, a
costly preference nobody can infer, or a choice the person asked to make. It
is the worker's claim; the conductor checks it against those five and decides
any choice that fits none, so a worker with a recommendation reports
`question` without it. A wait on a build, service or other item
carries no reason. It is refused on `progress` and `done`, and every report
replaces it. When every open item waits on a person (`approval` or
`needs_human`), the conductor relayed each with a current `ask` record
(`work_ask_record`), and nothing on the ledger changed since the conductor's
last turn, the conductor's `work-ledger` watch holds: no turns, no extension,
and the goal popover says it is waiting on you. A worker's new report releases
it, and so does a `decide` or `close` (both clear the `ask`); the conductor's
other writes do not.

**`wake_at` says a `progress` report is a wait until a known time.** The item is
not flagged `stale` before that time, so the conductor mode sidebar does not call the
worker stalled; once it passes, the staleness window runs from it. The exception is
a worker whose own loop is active but cannot fire (held on an unanswered approval,
or past its budget or cycle cap): its `wake_at` is ignored and the normal window
runs, because the wait it declared leans on a loop that wakes nobody. A `wake_at`
that does not parse with a zone, is in the past or is more than a day ahead is
refused (`wake_at_invalid`, `wake_at_in_past`, `wake_at_too_far`), and so is one
on any other status (`wake_at_requires_progress`): a longer wait is a `blocked`
report. Every report replaces it. Nothing wakes the conductor at that time yet; a
worker still idle one window after it is flagged `stale` like any other. A
remote-dispatch report does not carry it to the hub's board yet.

**`discussion` is where a discussion the worker hosts stands.** It is an object: `phase` (`talking`, `checking`, `asking` or `done`), `round`, `minutes`, `direction` (up to 200 chars), `agreed` (up to 8 lines), `disputed` (up to 5 `{point, sides}`), `checking` (up to 3 lines), `recent` (up to 6 `{who, text}`), `rounds` (up to 6 `{round, lines}`, `round` 1 to 99, `lines` up to 4 `{who, text}` with `who` up to 20 chars and `text` up to 120: the talk so far, one short line a participant each round) and `thread` (up to 512 chars), an http(s) URL or an `/artifacts`, `/chat`, `/schedule`, `/capabilities` or `/settings` path to the full back-and-forth. The worker sends the whole object every time; each report replaces it, and one without it clears it. A part over its cap, malformed or unknown is refused whole (`field_too_long` or `invalid_value`), and the refusal's `field` names the part, such as `discussion.agreed[3]`: nothing is cut. It rides the `work/recorded` entry and the work fold, so `work_ledger_read` and the goal board read it. The goal board shows an open item that carries one as "Discussing", with its counts on the row and the rest behind a toggle; the conductor mode Board draws `rounds` there as the talk, round by round, and marks the row live while `phase` is `talking` or `checking` and the host's turn runs. A question for the person still goes through `status: question` and the board's needs-you band.

**A report is the only thing that wakes a conductor.** `blocked`, `question`
and `done` (and `reply`, while `work_ledger.remote_dispatch` is on) pull its
`work-ledger` loop forward to within seconds. `progress`
does not, which is what makes a pause cheap: a worker that stops to wait reports
`progress` and its conductor spends no turn hearing it. A worker turn that ends
having reported nothing wakes nobody, and neither does a worker's session
closing. What covers a worker that crashed or went silent is the item's own
`stale` and `orphaned` flags, read on the conductor's ordinary patrol tick;
those also cover a worker whose process died with its session still open, which
no wake ever did.

**A report the harness never delivered is not silence.** When a worker's
`work_report` or `work_brief` call fails before it reaches the ledger (KAS
answers a tool name it cannot resolve with `Tool "work_report" is not
available.` and never calls the server), the gateway sees the failed call in
the worker's own turn and records it beside the item. The item then reads
`report_undelivered: {tool, at}` on `work_ledger_read` (full and compact) and on
the Crew board ("couldn't send its report", or "couldn't read its brief" for a
failed `work_brief`), the conductor's watch is pulled forward, and the wake it
delivers names the item with `reason=report_undelivered`. The flag is not a
ledger write: the next `work_brief` or `work_report` call that gets through
clears it. A conductor that sees it checks the worker's session and pull request
and tells you what it finds, rather than calling the worker stalled.

**A change of the host's posture wakes it too.** The host posture is the worse
of memory (`ample`, `tight`, `critical`, as `resource_status` reads it) and disk
(a temp root low on space or inodes is `tight`, under 3% space or 200 inodes
`critical`); its causes are memory and each low temp root's space or inodes.
When it gets worse (a higher level, or a cause the last posture wake did not
name), every conductor with an active `work-ledger` patrol is woken once, at
once, with the reading:
`[work-ledger wake] host posture is tight (memory 3.1 GB free; /tmp LOW on space, 6% space free, 40% inodes free (90000 inodes))`.
When it gets better (a lower level, or fewer causes), that wake comes only once
the better posture has held for 10 minutes without a break. A reading that falls
back inside those 10 minutes wakes nobody and starts them again, so a disk that
sits right at the low-space line wakes each conductor on its first crossing, not
on every flip. The price is that a recovery reaches the conductor up to 10
minutes late; `resource_status` and the `[RESOURCES]` line show the live reading
all the while.
A patrol held because every open item waits on a person is released by a
posture wake too, so the wake still reaches the conductor; a flip that wakes
nobody releases nothing.
The same posture again wakes nobody, and `ample` wakes nobody until a worse
posture was seen. While it stays `tight`, one more wake comes each time free
memory falls another 1 GB, or the worst temp root another 2 points of free space,
below the reading at the last posture wake (under `critical`, 0.5 GB and 1 point);
a recovery wakes nobody and leaves that reading where it is, so memory that
recovers and falls back wakes it at most once while disk space holds, not on
every fall:
`[work-ledger wake] host posture still tight and worse (memory 2.9 GB free, was 4.0 GB at the last wake)`.
These share the posture's hourly wake budget of 12, one per 300-second patrol
tick. A worker bound to an open item also wakes it when its process tree
first holds a quarter of host memory (again only after it drops below a fifth),
or, while the posture last announced is `tight` or `critical`, grows 2 GB since the last wake about it:
`[work-ledger wake] worker it_1a2b3c4d grew to 16.2 GB (27% of RAM; +3.1 GB since the last wake)`.
That wake is charged to the item's own budget. It reads the sizes the session
watchdog already measures, so it is off when `session.watchdog_rss_max_mb` is 0,
and `resource_status` then says so. For a conductor, `resource_status` also lists each worker
bound to an open item on its own board, by item id: its memory, process count,
largest test run, whether a turn is running, and the free space of its working
volume. No other session is shown.

**A message the worker has not read is shown, and wakes the conductor.** A
conductor's `session_send` to its own worker cuts into the worker's running turn
by default, unless the person is driving that turn. When the turn cannot take
it, the message waits in the worker's queue; when it can, the worker still reads
it only at its next step, which one long tool call can hold off. The item then
reads `messages_unread: {count, oldest_secs}` on `work_ledger_read` (full and
compact), counting every message this conductor sent that the worker has not
read yet. `session_status` and `session_read_message` say how long the oldest
queued message has waited (`queue_oldest_secs`). A message that asked for the
running turn, and has waited ten minutes (`ledger_wake.UNREAD_WAKE_SECS`), wakes
the conductor's work-ledger watch once with `reason=message_unread`, naming the
worker (`target=`) and the age, even while
the watch is holding because every item waits on a person. On a harness that
reports a steer read only when its turn ends (Claude), a steer the worker's turn
took is not called unread: the model may have read it at its next step. It is
counted as `unconfirmed=<n>` beside the unread count, and a wake with nothing
proven unread says `reason=message_unconfirmed` with `turn=running` instead: the
worker has most likely read it, so the conductor checks the worker before it
sends anything again. Such a turn keeps its
steers until it ends, so on a long turn they wake the conductor once per worker
turn; a message that queues later in that turn still wakes on its own. A message restored
from the queue after a gateway restart carries no age, so it never causes this
wake. Neither does a remote worker, whose queue is on its peer. A message the
worker's turn took in and then ended with an error, before the harness could
confirm it was read, is not queued to run again: it counts in `messages_unread`
until the conductor next sends to that worker, and it wakes the conductor at once
with `reason=message_unconfirmed` and `turn=failed`, because only the conductor
can send it again.
That holds whether the worker is idle or already running its next turn.

The other way round works the same. A worker's `session_send` to its conductor
waits in the conductor's queue while the conductor's turn runs, and runs only
once that turn ends. Two go into the running turn instead: a reply to a message
that turn sent the worker, and a note from a worker that manages its conductor
after a handoff. Those are in the turn already and wake nothing. A queued note
that named no delivery and has waited ten minutes
wakes the conductor's own work-ledger watch once with `reason=report_unread`,
naming the worker (`from=`), the count and the age. The wake goes into the
conductor's running turn, unless the owner sent that turn: then it comes when the
turn ends. A note sent with `steer=false` chose to wait and wakes nothing.

Reports belong at real milestones, not on a timer.
`summary` is capped at 500 characters.
A longer one is **cut to the cap, not refused**: the stored value carries a note
saying how many characters were dropped, and `work_report`'s reply repeats it
with the length the caller sent, so a worker learns it overran in the same
round-trip that accepted the report instead of spending another one rewriting
it. Evidence goes in `artifacts` as pointers — a branch, a commit, a path, a
pull request number. A `done` with no `artifacts` and no `pr` is refused
`done_without_evidence`; a check that could not run is still an artifact when
it says so, e.g. `{"tests": "not run: harness unavailable"}`.
`artifacts`, `pr` and `status` are still refused when they
are wrong or oversized: a truncated pointer is a broken pointer, while prose cut
at the cap still reads.

## A question the worker did not report

A worker that stops on you without a `work_report` is reported for it. When a
bound worker's turn ends on a question line (`[Q2a] ...`) or an `[OPTIONS: ...]`
line, waits on a tool approval, or opens a question card, the gateway files a
`question` report on its item: reason `approval` for an approval, `needs_human`
otherwise. Its `summary` starts `Gateway:` and quotes the question, and its
`artifacts` carry `waits_in_chat`, naming where the question waits. A command a
safety policy blocked in that turn shows no approval anywhere, so it is listed in
`refused_calls`. The worker's own `artifacts` and `discussion` stay on the item
beside them. Only the gateway writes those keys: a worker's own report that
names them has them dropped. The report wakes the conductor and shows on the
Board like the worker's own.

Nothing is filed for a turn you typed into that chat yourself, while a
`question`, `blocked` or `done` the worker filed is still unanswered (a `done`
whose check failed after it is the worker's move again, so it is filed), or when
the worker asks the same question again. Answering the approval or the card in the
worker's chat clears it.

## A turn the model road ended

A worker's turn can end with no reply at all, because its model account cannot be
used: it is signed out, it could not mint credentials, or its credentials were
refused. The chat shows the error row it always showed, and the gateway files a
`blocked` report on the worker's item. It carries no `reason`: the item waits on
a service, not on a person, so it wakes the conductor and adds nothing to what
needs you. Its `summary` starts `Gateway:` and says in fixed words which of the
three it was, and its `artifacts` carry `model_road` with the cause:
`signed_out`, `credentials_unavailable` or `credentials_refused`. Nothing the
provider said is copied, since that text can name an account or a host. Only the
gateway writes `model_road`.

One report stands for the whole outage. A turn that was retried and then worked
files nothing, and neither do the turns that die after the report, until the
conductor answers it (a `decide`, or a steer) or the worker reports again. A
`question`, `blocked` or `done` the worker filed and nobody answered is left as
it is, and so is a question the gateway filed for you. A chat that holds no item,
and a turn that failed for any other reason (a throttle, a plain 5xx, a spent
allowance, a tool error), are not touched.

## A person's steer

An item can carry a `steer` event: the time, actor `person`, and the person's own
text, redacted and cut to 500 characters. It records that the person typed into
the crew member (the worker session) that holds the item, from a conductor mode chat.
It is also written, with fixed text and nothing from the tool call, when the
person answers a tool approval in that crew member's chat while the item's last
report is `blocked` or `question` with reason `approval` and nobody has answered
it yet (`work_ledger_worker.record_approval_answered`), and when the person
answers a question card the gateway reported
(`work_ledger_waits.record_question_card_answered`). One is written per such
report, so the Board, the sidebar count and goal-board stop showing the item as
needing you once the approval it asked for is answered.
`work_ledger_read` shows it in the item's events. A steer moves no field: status,
acceptance and verdict stay where they were, and acceptance stays the evaluator's.
A person's steer outranks the conductor's decision. It is written when your
message reaches the crew member, whether you typed it in the side panel's steer
box or in the crew member's own chat.

## The owner's order

A board can carry `orders`: the newest 20, each the time, the key of the front chat
it was typed in, and the owner's own text, redacted and cut to 500 characters. An
order records that the owner typed a message in the board's front chat and that the
gateway handed it to the board's own chat as the owner's message. It is written
before the message is delivered, one per message; when the board is busy for more
than about two seconds the message is delivered first and its order follows.

Only the gateway writes an order. No tool action, no worker report and no route an
agent can call does: `work_ledger_record` has no such action. `work_ledger_read`
shows the orders in the board's header (`conductor.orders`), oldest first. An order
moves no item and no field; read it as the owner's own instruction to you, which
your chat has been handed as a turn or a steer.

In the crew log an order is a person's `steer` entry that names no item: the text
is its `event`, its id and time are `event_id` and `event_ts`, and the front chat
is `artifacts.front`. A rebuild restores the board's orders from those entries.

## Why `done` is a claim

A worker's `done` never closes an item. The conductor runs the acceptance
evaluator against the item's own condition and records the answer with
`work_ledger_record` as a `verdict`.
The evaluator is the `accept_eval` tool on `kirocrew-work`. Called with no
arguments it reads the stored condition of every item whose worker reported
`done` from the conductor's own ledger, so the conductor reads nothing first and
copies no document; an item that is not `done` is never evaluated. With
`item_id` it checks that one item and reads only its row. Each answer
carries what the worker reported (`reported`: its summary and claimed `pr`), the
`fails` so far and the worker's session key; an item that has read `pending` past
its budget also carries `pending_overdue`, the conductor's last `decision` and its
stored `acceptance`, and a bar that is not concrete yet comes back with its stored
`acceptance` too. A reply too large for the tool-result limit leaves those fields
out, stored bars first, and says so (`truncated`); if it is still too large it
names the last items under `omitted` for a call of their own. A `pass` is
then recorded and closed by one write, a `close` that carries the `verdict`.
The tool runs the
goal-conductor skill's bundled script in-process with typed arguments, takes no
command or path to run, and is auto-approved for the conductor and the team
lead, so an unattended verify cycle waits on no click. The script still runs by
shell for an older spec. The verdicts are:

- `pass` / `fail` — final for that cycle.
- `pending` — the condition is not true yet; keep waiting, for at most 24 hours on
  end. Past that the item reads `pending_overdue`. The conductor does not ask:
  the first time it keeps waiting, which starts a fresh 24 hours, and says so;
  the second time it drops the item and reports it. A `human_approval` bar is
  never overdue: it waits for your answer.
- `refused` — the evaluator will not answer the condition as written, and no
  amount of waiting changes that. A **draft** pull request whose checks have not
  finished lands here, because a draft is the author's own "not ready" and a
  readiness gate on the draft flag never resolves — so a `pr_checks` item is
  opened non-draft, or marked ready before the worker reports. A condition that
  names a command to run lands here too, and so does an `edition_check` whose
  check says a person must decide.
- `error` — a broken condition or environment, including a bar still set to `TBD`.

Only a `pass` lets an item close `accepted`. A `close` with `state: accepted` on
an item with no verdict, or whose latest verdict is anything else, is refused
(`invalid_value` on `state`) and the item stays open; close it `rejected` or
`abandoned` instead. A `human_approval` item gets its `pass` from your answer.

So the strongest true thing a worker can say is that it believes the bar is met.
The conductor's own read is also filtered: only items currently reporting `done`
are evaluated, because a world-state check can return a genuine `pass` on
unfinished work — a stub written before the real content, a pull request green
before the last commit.

A conductor stops patrolling only when every item is terminal (accepted,
rejected or abandoned) and nothing is queued (a queued item has no ledger row
yet), or when the user says stop, in words or through a round
or time budget they set. An item that fails acceptance three times is closed
`rejected` and the rest keep going. A decision that needs a person parks only
that item: the conductor asks about it and keeps patrolling the others. The
conductor and the team lead carry one rule in their own agent prompts: act on a
clear recommendation and report it; ask only for credentials or a permission,
spend, an irreversible step or deleting someone's work, a costly preference
they cannot infer, or a choice the person said they want to make.

Parallel work is bounded in code, not only in the prompt. Each goal may hold at
most `concurrency_cap` items open at once. `resource_status` decides the wave;
a bound the user set is `concurrency_cap`, written by a `goal` write (1 to 32).
With none set it is 32, the store's own open bound, which refuses first with
`item_cap_exceeded`. A `create` past a lower cap is refused
`goal_concurrency_cap_reached`, and the board writes nothing. That is not a
stop: the next item that lands frees a seat, and the conductor waits for it
rather than asking to raise the cap. Closed items never count toward it.

The total has no cap. The read returns the goal's item count, closed items and
every round's re-plans included, as `goal_items_used` on the `conductor` block,
compact reads included. Only a goal write with `new_goal=true` (a goal the user
replaced) starts a new count; rewording the goal, moving the round or changing
the cap keeps it. A board that never records a goal, such as a pipeline or
security conductor's queue, has no concurrency cap. After two rounds in a row with
nothing accepted the conductor tells the user and re-plans the failing items
once; a third stops new dispatches until the user answers.

## Not the same as the session ledger, or subagents

Two records carry the word, and a third mechanism gets reached for instead of
either. Confusing them is the common mistake:

| | Work ledger | [Session ledger](session-ledger.md) | [Subagents](subagents.md) |
|---|---|---|---|
| Holds | work items shared by two sessions | one session's own goal, phase, next step | a task plus a retained transcript/result, but no shared acceptance ledger |
| Who writes | a conductor and its workers, disjoint field sets | the session itself | n/a |
| Survives | compaction, restart, and the worker's own session ending | compaction and restart | the retained conversation/result for its bounded grace window |
| Unit | an item with an acceptance condition | a phase and a next step | a task string |
| Completion | settled by the acceptance evaluator | the session marks its ledger finished | the parent reads the result |
| Steerable | yes — each worker is its own session you can open | n/a | yes while running via `spawn_steer`; follow-ups use `spawn_continue` while retained |

Reach for subagents for bounded background fan-out that needs no visible,
long-lived workstream or shared acceptance record. Reach for a conductor when
each piece needs its own long-lived session, its own acceptance bar, and a
record that outlives any one transcript.

A conductor keeps both ledgers: the work ledger for the items, and its own
session ledger for its goal, its current round, and the approaches it already
rejected. Items never go in the session ledger — two records that can disagree
is the failure that avoids.

## The `kirocrew-worker` agent

A conductor names `kirocrew-worker` for a leaf item. That spec is a **superset**
of your default agent, not a narrowed one: everything your default agent grants,
plus the two reporting tools. A worker writes files, runs builds and drives git,
so anything a narrowed spec withheld would be something some item needs.

Two things are subtracted. Cron **scheduling** grants, because a recurring job
would outlive the item, the session and the dispatch — the tools stay mounted,
they just no longer run unattended. And opt-in tool sets nobody assigned to the
worker itself, so a server you mounted on your own agent is not thereby handed
to every worker you dispatch.

Because the spec is derived from the default agent on disk, a server you mount,
a grant you add and the model you pick reach the worker at its next refresh. It
is re-derived every gateway start and re-checked before every worker session.
An explicit model pick on the worker file is the one thing carried across.

`work_brief` and `work_report` are auto-approved: a worker that must ask
permission to say it is blocked will not say it, and an unattended dispatch is
exactly the case the ledger exists for.

## Crew board

The work ledger is storage the agents read and write, and the dashboard shows it
read-only. A session that owns a work ledger has **Crew board** in its session
actions menu; other sessions do not show the entry. It opens
`/crew-board?conductor=<session key>`, which lists the goal, the round and the
items: those needing your decision first, then open work, then finished items.
Each row shows what the worker reported and how the conductor ruled.

An item whose conductor session is gone is marked orphaned, because nothing reads
its reports any more. For such an item the board offers **Stop current turn**,
which cancels the worker's running turn and keeps its session, branch and
reports. There is no take-over. To ask where a goal stands, you can still ask the
conductor session — it answers from the record.

### The board's Timeline

The board's **Timeline** view draws what happened to each item over the last 6, 12
or 24 hours. It reads `GET /api/crew-board/timeline?conductor=<session key>&hours=12`,
deliberately narrower than the board read: it answers with each line's time, kind
and report status — and a verdict's value on a verdict line — and nothing else. No
line's text leaves the gateway, because a `bind` line's text is a worker's session
key and a report's is the summary the board read already sends, redacted, on the
row. That is what lets this read send EVERY line of the window instead of the board
read's newest twenty per item. The window also carries the newest line from BEFORE
it that opens a stretch (a `plan` write never does), so an item already running
when the window opened is drawn from its left edge; an item closed before the
window is left out. A `plan` line the person wrote (a rank drag on Up next,
`apply_person_rank`) carries `by: "person"`: the writer owns its text
(`work_ledger_plan.PERSON_RANK_TEXT`), the route reads it with
`is_person_rank_text`, and no text is sent. No schema field records the writer. Only 6, 12 and 24 hours are served,
and anything else is refused with `invalid_hours`.

The ledger records what a conductor WRITES, never what it reads. So the Timeline's
Conductor lane ticks on its own writes (`create`, `bind`, `decision`, `verdict`,
`plan`, `ask`, `close`; never a `plan` line marked `by: "person"`) and names the
longest stretch of the window it wrote nothing in, from its newest write before the
window when the read carries one, so a window with no tick at all is one gap; no surface claims a conductor "looked" at a time, because nothing
stores that. Nothing on the Timeline is a forecast or a share of "done" either:
the ledger holds no such number, and the view draws only the lines it wrote.

A worker's report is a diamond on its item's lane. Consecutive `progress`
reports are coalesced by the store, which keeps only the newest, so a long run
with no status change in it leaves ONE progress line and draws ONE diamond,
however many times its worker reported. The stretch itself is unbroken: the
`bind` or `decision` before it is what opened it.

### When a run is done

A conductor ends its run by sending you one final report in the turn that
closes its last item. Once that turn is over and no item is open, the gateway
stops the conductor's patrol loop itself. The board reads that: once it has items and no loop is active on the
conductor's session, the run is **done** when every item is closed and **stopped**
when some are still open. A rejected or abandoned item counts as closed but not
done. Nothing is stored for this, so a new goal, a re-armed patrol or a new item
puts the run back to working on the next read; the board read also waits for a
new goal's first item before it calls anything settled. The board read
(`GET /api/crew-board`) and the conductor mode chat's Sessions row both carry this
as `run` (`settled`, `open`, `accepted`, `not_done`, `at_limit`, `patrol_on`; the row only once
the board has an item); the code is `dashboard/conductor_mode_run.py`. A stop the
conductor made and one you made look the same to the board, so it never says who
stopped the run. `at_limit` marks a patrol that ended at its time or budget bound,
and `patrol_on` whether the loop is on: a new goal that waits on its first item with
no loop on is not shown as working.

## Cleaning up finished ledgers

Nothing reclaims the ledger store automatically — not on tab close, not at
gateway start, and no agent-reachable tool can delete it. Cleanup is one
operator command:

```bash
kirocrew ledger-sweep
```

That is a **dry run**: it lists the session and conductor-work ledgers that look
finished, with each one's kind, store directory, age, and why it qualified, and
deletes nothing. It prints the purge spelling for the window the report was
built with; running it is a second, explicit invocation.

Flags: `--purge` (irreversible), `--older-than-days N` (default 30) and
`--purge-unreadable`, which also removes records the sweep could not parse —
they are listed but kept without it. `--purge-unreadable` only works with
`--purge`; alone it is refused. A purge exits 1 when any delete failed, after
finishing the rest and naming each store it could not delete.

The sweep is conservative by design. A conductor holding an open item is never a
candidate at any age, neither is one with no items at all, and each delete is
re-decided under the store's own lock, so a ledger that came back to life
between the report and the purge is refused rather than erased.

## Related docs

- [Agents](agents.md): the conductor and worker specs, and how to switch agents per session
- [Session ledger](session-ledger.md): one session's own durable record — a different ledger
- [Subagents](subagents.md): in-turn fan-out, for work that needs no supervision
- [Monitor loops](monitor-loops.md): the repeated-wake mechanism a conductor patrols with
- [Agent questions](agent-questions.md): how a conductor puts a decision that is not its own to you

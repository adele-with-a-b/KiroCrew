# Remote dispatch (preview)

Read this only while `work_ledger.remote_dispatch` is on: the `crew` and
`work_item` arguments of the session tools exist only then and point here.
With it off, none of this applies and the gateway refuses `crew=`
(`remote_dispatch_disabled`).

With it on, you can put a leaf item's worker on a connected crew (another
machine). The session lives there, shows in that crew's sidebar group, and runs
under that crew's own approvals and credentials. The crew must have the switch
on too; a different version only warns, and a call that crew does not know
fails `crew_peer_incompatible` naming both versions. `agent.session_control` must be on
here, as for every session tool.

**Remote workers are visible sessions.** Dispatch a worker on another machine as
its own session there, never as hidden subagents of a session on that machine.
Only a visible session can be read, steered, stopped and patrolled. A hidden
subagent has no item to report on, so its work never reaches the ledger.

**Conductor mode owner turns only.** Every `crew=` call, and every placed create,
is admitted only in a turn the owner typed in their own persistent conductor mode
chat. Anything else is refused (`not_user_turn`, `owner_only`, `conductor_mode_only`,
`crew_owner_unverifiable`, `crew_caller_is_worker` and others): a plain chat on
any other agent, a patrol wake, a `session_send` turn, a cron, and a conductor
another session created (a Bot's lead excepted, below). `work_ledger_read` and
`action=decide` need no owner turn.

**A Bot's lead only when the owner turned on `work_ledger.remote_dispatch_bot_leads`.**
A lead is a worker a Bot's own chat opened while that Bot's Workers can conduct
switch is on. With the setting off (the default) a lead's every `crew=` call is
refused `owner_only`. With it on, a lead follows this page as a conductor mode
chat does: a turn the owner typed in the lead's own chat, and the two settings
below, admit it the same way, the two settings only after the owner has typed a
turn in which the lead dispatched while the setting was on. It reaches only the
chats it opened. Every create there names an item of the lead's own board
(`work_item=`): one without is refused `crew_lead_needs_item`, so the worker always
shows on the board. A chat it opens there is a plain chat on that crew, under that
crew's approvals, and not a worker of its Bot. Refused either way: the Bot's own
chat, a lead's own workers, any other chat a chat opened, and a chat on a memory
other than its own Bot's. A message the owner types while a lead is working joins
the running turn and does not open `crew=`: when a lead is refused at the owner
check, ask the owner to send it again once the turn has ended.

**So on a patrol wake** you may read, verify, `accept`, `close` and `decide` a
remote item, but not `session_send`, `session_read_message`, `session_stop` or
`session_close` it. A `decide` reaches the worker's crew, but an idle worker
reads it only at its next `work_brief`; nothing wakes it. When a remote worker
needs a message, record the `decide`, tell the user, and send it in the next
owner turn. Skip a remote item in the patrol drift check for the same reason.

**Unless the owner turned on `work_ledger.remote_dispatch_granted_turns`.** Then
any turn of your chat may use `crew=` (a note from another session included),
as long as your active loop is the default patrol the gateway armed and the
owner has dispatched from this chat under it. Do not replace that loop with
`monitor_start`: a loop you armed carries no grant. Act in the turn the note
opens; do not defer to the next wake.

**Or unless the owner turned on `work_ledger.remote_dispatch_patrol_wake`.** Then a
wake of the default patrol (the one the gateway armed when you dispatched) may
use `crew=` like an owner turn: create, send, read, stop and close. Try the
call; a refusal `crew_owner_unverifiable` means one of: the setting is off;
this wake is not that patrol; the owner has not yet dispatched from this chat
since the patrol was armed; or another message joined this wake (a
`session_send` from another session, a note, a person's steer). In the last
case the next wake can try again. The patrol's own `[work-ledger wake]` line
for one of your items is not such a message: a worker's report that lands
while the wake runs leaves `crew=` open. A loop you
armed yourself with your own text does not count, so keep the default patrol.
A cron, a `session_send` turn and a worker (a Bot's lead excepted) are refused
either way.

**Dispatch a remote item** (`work_dispatch` is local only). Call `crew_list`
first (read-only): it shows each registered crew's id, state, version match,
headroom, `open_workers`, tags, and agent and model names. `logins: true` also
shows each crew's login states (`gh`, `glab`, `az`: valid, expired or unknown),
as `requires.logins` reads them; it is slower, because each crew checks its
logins first. It is a snapshot; the crew's own gate still decides.

1. `work_ledger_record` `action=create`, as for a local item.
2. `session_create` with `work_item=<item_id>`, `title` and
   `agent="kirocrew-worker"`, `agent_kind="template"` (optionally `model`). A
   crew create refuses `folder`. The session is created already bound, so **skip
   `bind`**. Name a crew with `crew=`, or omit it and the hub picks the
   connected crew with the most headroom after its own reservations; the reply
   then says which crew, and you pass that crew's id as `crew=` on every later
   call. When the work needs a login or a kind of machine, add
   `requires={"logins": ["gh"], "tags": ["gpu"]}`: placement skips crews that
   lack any of it, and a named crew is checked.
3. `session_send` the seed with `crew=` and the returned key as `target`. The
   worker is on another machine and cannot see your checkout: the seed names
   the repo URL and the branch to push.

The crew create reply ends with `patrol=` like a local `bind`: the hub arms
your default work-ledger patrol when you have no active loop. When it says no
patrol runs, arm `monitor_start` with `watch="work-ledger"` before you end the
turn, or nothing pulls the worker's reports.

**No room, or no answer: run it here.** A named crew short on memory, CPU or
disk answers `crew_busy` and creates nothing. With no `crew=`, placement skips
crews that are busy, unreachable, on another version or have the switch off,
and answers `crew_none_available` when none admits the item. A crew that is not
connected answers `proxy_peer_not_connected`, and one whose version cannot be
read (its Crew is stopped, or it refused the read), `crew_version_unknown`. In all four the item stays
open and unbound, and the reply says so: run it on this machine in the same
turn (`session_create` without `crew` or `work_item`, `work_ledger_record`
`action=bind`, then `session_send` the seed, since `work_dispatch` would make a
second item), and tell the user where it ran. Do not wait for the crew. With `requires`, a refusal
`crew_requirements_unmet` names what each crew lacked (`login gh (expired)`,
`tag gpu`): tell the user which crew to sign in or tag rather than retrying.
A crew named `could not be checked` is not a sign-in or tag fix: retry once in
a later owner turn (`crew_list` shows that crew's state).
A crew that already holds a session for this item (an earlier create whose reply was lost) is skipped and named under `skipped`; that leftover session stays on the crew, so tell the user to close it there.
A login named `still checking` is not a missing sign-in: retry once in a later
owner turn. Any other refusal may have reached the crew, so do not dispatch a
second worker for it; a create refused `crew_peer_lacks_work_items`, or one
that keeps failing, goes to the user.

**Driving it.** `session_send`, `session_read_message`, `session_stop` and
`session_close` take the same `crew=` and reach only a crew session you created
or one an open item of yours is bound to. Both survive a hub restart. A
finished item's session takes `session_close` alone. Closing a remote item ends its
worker's Trust and records its session as pending close (`close_pending` on
the row). In an owner turn the session is closed for you once its crew is
connected. On a patrol wake it is closed only once its worker is idle and
reported `done`; otherwise `session_close(crew=)` it in the next owner turn.
`session_read_message(crew=)` takes `since` like the local read: pass the
`next_since` it returned to get only what is new.
A `session_send` with `crew=` cuts into a busy worker unless you pass
`steer: false`, which makes the message wait for the worker's turn to end. The
reply says what the crew did: steered, started a turn (it was idle), or queued
and why. "Inside a tool call" means the worker took your message and reads it
when that call returns, which can be minutes; nothing was cut short. A steer
never goes into a turn a person is driving there. If the reply says the crew's
agent takes a peer's steer only with `agent.peer_steer_loss_recovery`, that
setting is off on the worker's crew, and its owner turns it on there. A
`decide` whose forward fails says it "did NOT reach the worker's crew"; record
it again to retry. A remote row adds `worker_instance_id`, `crew_state`,
`crew_down_since`, `pending_approval`, `remote_error` and
`remote_reports_skipped`. While remote dispatch is on, every bound row carries
`runs_on`: the crew's name for a remote worker, `local` for one on this machine.

**Closing, and what is still open there.** `session_close` with `crew=` has
three answers. `Closed`: the session is gone from that crew. `Error`: it is
still open and still yours; read the reason. `NOT closed yet`: the crew gave no
answer that settles it (not connected, being installed, on another version, or
its own close failed), so the hub kept your close and makes it again by itself
once that crew answers, also after a hub restart. Do not report that worker
closed and do not send the close again. A session whose close is kept takes no
`session_send` (`crew_target_closing`): open a new one for new work. A message
to a session its crew already closed is refused (`crew_slot_not_found`) and
never opens it again.

`session_status` lists, under your local sessions, every session you opened on
another crew and have not closed, with its crew and its state there: `working`,
`idle`, `needs_approval`, `asking`, `closing` (your close is kept: wait),
`closed` (that crew no longer holds it: `session_close` it once with `crew=` to
drop the row) or `unknown` (that crew's list was not read). The list is the
hub's own record and comes in any turn; the state is read only in a turn that
may use `crew=` (above), and the answer says when it was not. Read it before
you say nothing of yours runs on another machine: a finished worker left `idle`
there is yours to close.

**Reports reach you by a pull.** The hub pulls every report the worker filed
since the last pull from each open remote item's crew, in order, and files each
as an ordinary report, so
`accept_eval.py`, `accept` and `close` work as for a local item. Your
work-ledger patrol pulls once per tick, before it reads the ledger, with no
model turn, so a remote `done`, `blocked`, `question` or `reply` wakes you at
the next tick like a local one; a `work_ledger_read` pulls too. Nothing pulls
between ticks and the worker never writes back to this hub, so keep the patrol running while a remote item is open. A lost
crew's retire is also checked only on a pull, so it can land up to two patrol
intervals late. Each pull reads each crew once and is best effort (a read takes at
most 32 items in about 6 seconds), and a row whose pull failed keeps its last
state until the next pull files what it missed. A worker on a crew that went away reads not running once its last pull is old, so its row goes stale like a quiet local worker. Quiet and stale time count from when this hub filed the report, not the crew's clock. `remote_reports_skipped` counts
places in the worker's reports the hub could not file (a report it can never
file, or a worker log that rolled past the last pull); above 0, read the
worker's session for what you missed. When you leave Trust, a remote worker's grant ends only at the next pull; with no patrol running it lasts until it expires (default 6 h) or the session closes.

**Follow-ups use `reply`.** To ask a finished worker something, keep its item
open, `session_send` the question with `steer: true` in an owner turn, and tell it to answer with
`work_report status=reply`. A `reply` wakes you once pulled and claims nothing,
so it needs no acceptance: relay its summary to the worker that asked. A
`reply` replaces the item's status like any report, so verify a `done` before
you send its worker a follow-up.

**A lost crew.** A crew counts as down when its tunnel is, and also when the
tunnel is up but nothing answers behind it (`crew_down_since` set, with
`remote_error` `crew_version_unknown`; the same error with no `crew_down_since`
means the crew answered and refused the read, which is not an outage). When an item's crew has been seen down longer than
`work_ledger.remote_dispatch_retire_minutes` (default 30), the next pull
retires that binding: the item is open and unbound again, the row shows
`redispatch_due` and `retired_crews`, and any later report from the retired
worker is ignored, `done` included. The clock counts only while this hub is
running and sees the crew down, so a restart starts it again. Redispatch in an
owner turn with `session_create(work_item=)` and no `crew=`: placement skips
retired crews, and its reply names the old worker's `previous_branch` when that
worker reported one. Seed the new worker to start from that branch, if any, and
push a NEW one. An explicit `crew=` create may still name a retired crew and
returns no branch. The retired session can only be closed. Once its crew is
back, a pull closes it, and retries a failed close later; the row's
`close_pending` counts the ones still open. To close one now,
`session_close(crew=)` it in an owner turn. Once the hub has closed it, `session_close(crew=)` on it
answers `closed: true, destroyed: true` without calling the crew, and
`send`, `read` or `stop` answer `crew_target_destroyed`: it was your session,
and it is gone. An item keeps at most 8 retired sessions not yet closed; a
retire past that is refused `retired_history_full` and the binding stays.

**A stuck or wrong crew.** When a crew worker reports `blocked` on a login, or
the crew lacks a tool or account the item needs, the item can move to another
crew: `work_ledger_record action=retire item_id=<id> reason=login_blocked` (or
`reason=wrong_crew`), then redispatch as above. Retire closes the live worker,
so it needs a turn the owner sent, as `session_close(crew=)` does. On a wake
turn it is refused `crew_owner_unverifiable` and nothing changes: leave the item
and tell the owner, who retires it from their own turn. The retire keeps the
item, its history and the worker's last branch, closes the old session once its
crew is connected, and placement skips that crew. A locally bound item is
refused `retire_not_remote`.

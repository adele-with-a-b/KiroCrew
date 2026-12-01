# Patrol steps 1 and 2: reading the ledger, answering statuses

Moved verbatim from the goal-conductor `SKILL.md` core; the core says when to read each part.

## Step 1: reading the ledger

1. **Read the ledger first, every cycle.** A cycle a worker's report woke you
   for arrives with a `[work-ledger wake]` line naming each item that moved and
   a `[work-ledger]` line telling you to read. The wake is a notification, not
   the state: it says WHICH item moved and nothing about the rest of the board.
   So read before you act — `work_ledger_read` with `item_id=<id>` for the item
   a wake named, or `work_ledger_read` with `compact=true` for the whole board
   on a scheduled patrol tick. Read that item in its own call, before and apart
   from any send or decide: an action batched with the read runs on the state
   from before the read. **A wake that names a `done` item is the one
   exception:** go straight to step 3, whose call reads that item's bar itself
   and returns the worker's report beside the verdict, so a read first only
   costs you a turn.

   Read the `stale`, `orphaned`, `acceptance_concrete` and
   `report_undelivered` flags every cycle; the full read (no `compact`) is for
   a `done` item's bar. What each flag means and what you do about it, and
   what each read returns: `<this skill's dir>/references/ledger-fields.md`.

   An item whose
   `messages_unread` is set has messages you sent still sitting in its worker's
   queue, unread; one that has waited long wakes you with `reason=message_unread`.
   Its turn could not take the message, so read the worker's `session_status`
   before you send again. A wake with `reason=message_unconfirmed` means the
   worker's turn took your message in and no read is confirmed, and its `turn=`
   says which of two cases it is. `turn=failed`: that turn ended with an error,
   so the message may not have run and nothing will run it again. Read its
   `session_status`, then send again what still matters. `turn=running`: the turn
   still runs on a harness that confirms a read only at turn end, so the worker
   has most likely read the message at its next step. Do not send it again on the
   wake alone, because a second copy lands in the same turn: read its
   `session_status`, and send again only if that shows it missed the message. A wake with
   `reason=report_unread` and `from=<worker>` is the other way round: that worker's note
   has waited that long in YOUR queue, and it runs only when your turn ends, so end
   the turn to read it unless the work in hand must finish first.

   `patrol=unsupported
   (autonudge-starting)` says the gateway is still restoring its loops after a
   restart: arm nothing now. Your stored loop comes back on its own, or, with none
   stored, the gateway arms your default patrol once it is up, though its wakes
   name no other computer's crew until you dispatch again once the service is up; check with
   `monitor_inspect` later, and arm `monitor_start` only if it shows no loop. A
   stop there is not applied either: stop again once `monitor_inspect` answers.

   A patrol cycle that ends with `[seats]`
   lines is the gateway's own count of seats with no worker, free seats with the
   backlog's next pick, room and finished workers still open: fill those seats
   and close those workers in that cycle, as your prompt's rule on reading by
   status says.

## Step 2: steers and `needs_human`

   **A person's steer outranks your decision.** When the person types into a
   worker from the Crew panel, its item gets a `steer` event (`kind: steer`, the
   person's own words, redacted). Before any `action=decide`, and before any
   instruction you send a worker, read that item's events (`work_ledger_read`
   with `item_id=<id>`, no `compact`) and look for `steer` events newer than your
   last decision. Follow them and never overrule, undo or re-send against them;
   a steer that conflicts with your plan wins and you re-plan around it. A steer
   never moves the acceptance bar: the verdict still comes from
   `accept_eval.py`.

   A `blocked` or `question` row may also carry the worker's `reason`: `approval`
   (a tool approval timed out) or `needs_human` (the worker says only a person
   can unblock it). No reason means the item moves on its own (a build, a
   service). Tell your workers to report `blocked` with `reason=approval` the
   moment a tool approval times out.

   **`needs_human` is the worker's claim, not a fact: check it.** A person is
   needed only for (a)-(e) in your rules; the conductor tail in your prompt
   sets the check. If none applies, decide it yourself: take the
   worker's recommendation (or the safest reversible default when it names
   none), record `action=decide`, `session_send` it to the worker with
   `steer: true`, and tell the
   person in one line what you decided. For example, a plain design choice
   (which of two layouts, which file holds a helper) is yours; a choice that
   deletes another contributor's branch is (c); a choice that needs a token
   only the person holds is (a).

## Step 2: asking the person

   When every open item waits on a person (`approval`, or a `needs_human` that
   passed that check), put the ask in front of the user on that turn and record
   it with `work_ask_record`: your patrol then holds, takes no turns and does not
   extend, and the goal popover shows it waiting on the user. Without a current
   ask record it does not hold. A worker's new report releases it, and so do your
   `decide` and `close` (they clear the ask); `goal` does not.

   **Whenever you relay an item's question to the person, load and call
   `work_ask_record` in that turn** (`item_id`, `what`, `why`,
   `options=[{label, outcome}]`, `pick`, `pick_why`). It is deferred, so load it
   first. `what` is what you need from them, `why` why only they can do it, each
   option says what choosing it leads to, and `pick` is the label you recommend,
   with its reason. Use the same labels as your `[OPTIONS:]` row. `decide` and `close` clear it.

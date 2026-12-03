# Only my messages

A chat's title row carries a switch, **Only my messages**. On, the transcript
keeps every message the person sent and the reply to each, and draws each run of
consecutive turns nobody typed (a check-in, a scheduled delivery, a note from
another chat, an automation's send) as one fold line. Off, the transcript is
exactly what it is without the feature: the rows the page draws are the same
array, nothing is stored, sent or loaded differently.

The switch is per chat and remembered in the browser (`mc-own-turns:<chat>`,
present only while on). It is a view of the loaded transcript: it changes no
stored row, no frame and no request.

## The one rule: who opened this turn

`website/src/pages/chat/turnOwner.ts` is the only place that answers "who opened
this turn". Every reader imports it; none re-derives it.

- A `user` row opens a turn **the person** started, unless it carries a mark that
  says who else sent it: `meta.relay` (a note the gateway delivered from another
  chat), or a `meta.turnActor` in the closed list `AUTOMATION_TURN_ACTORS`
  (`cron`, `crew`).
- A `nudge` row and an `inject` row that opens a turn open a turn **nobody
  typed**. An inline app's message (`injectKind: mcp_app`) is the exception: it
  is a press inside an app the person is using, and counts as theirs.
- `turnActor: app`, a card's reply (`meta.cardOrigin`), and any stamp the list
  does not hold count as the person's.

The rule reads marks, never text. The gateway defuses a forged delivery line only
on a send from another chat, so a person can type the exact text of a delivery
line or a report header; a rule that read it would fold their message. It may err
one way only: a turn nobody typed may be shown as the person's (a missed fold),
a person's message is never folded. Two consequences follow, both by design:

- A note stored before `meta.relay` existed, and any row whose mark was lost,
  stays open.
- A send made through the API by a script that holds the person's access is
  drawn as the person's: no mark tells it from typing.

`turnStretches` cuts the transcript at every message of the person's and every
prompt nobody typed. A message typed into a running turn starts the person's own
stretch, so it and what is written after it stay open. Rows before the first
loaded prompt, and a sub-agent's report that lands after a turn nobody typed
while the person's own fan-out may still be open, have no known owner and are
never folded.

## What folds, and what never does

`website/src/pages/chat/ownTurnsFold.ts` turns the page's display rows into the
folded ones. It runs last in `useTranscriptRows`, after grouping, the running
flag, the deferral and the inline-app promotion, and hands back the very array
it was given when nothing folds.

- A run is one or more consecutive turns nobody typed. It is one fold line,
  whatever its length, and the line's count is the number of turns.
- The newest turn never folds, finished or not: a turn nobody typed folds when
  the next turn starts, never under the reader's eyes.
- A turn that holds an approval or a form still waiting for an answer, or an
  error no recovery followed, never folds.
- A question that waits on the person is read from the sessions list's own
  answer for the chat (`needsYouOf`, `lib/needsYou.ts`): no second count and no
  parse. The answer names the row of the oldest waiting ask and how many wait.
  With one ask waiting, when its row sits inside a run, that run's line says
  **Needs you** in the list's colour with the list's words. With more than one
  question waiting in a chat, the turns from the oldest waiting question on stay
  unfolded until the questions are answered. When the list reports a wait but
  names no row (an approval, a question card), or names a row that is not
  loaded, no turn folds until the wait is over.

A fold line is a display row of kind `turn` carrying `ownFold`. Closed, it holds
every row of its run, so a jump to one of them lands on the line. Open, it is a
header with no rows of its own and the run's rows follow it as ordinary rows:
opening a line adds rows below it and moves nothing above it. A line is open
while the reader has opened any turn of its run, so a run that grows at either
end stays as the reader left it. Opening a line does not turn the switch off;
open lines are not remembered across chats.

The line's row key is named by the run's first turn, which holds while turns
join the run at its end; its scroll-anchor identity is named by the run's last
turn, which holds while an older page of history feeds the run's head.

## Live equals reloaded

Each kind of row that opens a turn nobody typed carries the mark the rule reads
on the live row as on the stored one: `nudge` and `inject` are roles, a
delivered note's `chat_message` echo carries `meta.relay`, and a queued send's
row is rebuilt in the browser from the drain's `queue_pop` frame, which carries
the entry's `turnActor` (`chat_turn/drained_rows.py`; the browser copies it in
`store/chat/queue.ts`, as a short string only). The person's own rows need no
mark at all, so no road by which a person's message becomes a row can lose one.

## The switch and the key

`pages/chat/page/OwnTurnsChip.tsx` is a `role="switch"` button, first in the
title row's trailing group. It is drawn only where that row is (not while the
title sits in the top bar, not on a worker chat's breadcrumb header) and only in
a chat that holds a turn nobody typed; the view folds nothing where the switch
is not drawn, so no chat can be left folded with no way back. In a narrow row it
is an icon tile, and its tip then names the switch.

The key is the registry action `toggle-own-turns` (`lib/shortcutRegistry.ts`,
Alt+Shift+O by default, rebindable). The keyboard handler broadcasts
(`lib/ownTurnsToggle.ts`) and the page that shows the switch answers; with no
switch on screen the chord is claimed and does nothing. The tip spells the chord
as it is bound now and leaves it out when it is unbound.

## The reading place

`useOwnTurnsPlaceHold` (`pages/chat/page/useOwnTurnsView.ts`) notes a row
before a press and puts it back after the rows are drawn again: for the switch,
the nearest drawn message the person typed; for a fold line, the line itself. It
runs after the virtual list's own place-keeping and corrects what is left, for
the few frames in which rows that entered the window settle their height.

## Older history

The view folds the loaded part only, and its counts are of the loaded part. The
transcript's own paging is unchanged: the load-earlier bar and the automatic
load at the top work with the switch on, and a page that lands feeds the run at
its head without renaming its line. A chat whose newest loaded page holds no
message the person typed shows its fold lines and the newest turn; earlier
messages of the person's appear as earlier pages load.

## Tests

- `website/src/pages/chat/turnOwner.test.ts`: every road by which a person's
  message becomes a row, each kind of row nobody typed as stored and as it
  arrives live, the stretches.
- `website/src/pages/chat/ownTurnsFold.test.ts`: what folds, what never does,
  the waiting question, opened lines, the line's identity.
- `website/src/pages/chat/page/transcriptRows.ownTurns.test.ts`: off is the same
  array and the same keys; on, the line's row and key.
- `website/src/pages/chat/page/useOwnTurnsView.test.tsx`: the per-chat memory,
  the key, opened lines, the wait read from the sessions list, the reading place.
- `website/src/pages/chat/page/OwnTurnsChip.test.tsx`,
  `website/src/pages/chat/OwnTurnsFoldLine.test.tsx`: roles, names, tips, the
  Needs-you colour.
- `website/src/store/chat/queue.turnActor.test.ts`,
  `test/test_queue_pop_turn_actor.py`: the sender stamp on a drained queue row,
  in the browser and in the frame.

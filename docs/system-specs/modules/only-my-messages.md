# Only my messages

A chat's title row carries a switch, **Only my messages**. On, the transcript
keeps every message the person sent and the reply to each, every reply that
carries a label to find again (a reference or question label opening a line, or
an `[OPTIONS:]` line's choices), whoever started its turn, and the reply each
turn nobody typed ended on. It draws each run of
consecutive turns nobody typed (a check-in, a scheduled delivery, a note from
another chat, a hook's feedback, an automatic recovery, an automation's send),
with their prompts, steps, errors, retry notices and stop cards, as one fold
line, cut where a reply it keeps drawn sits. Off, the transcript is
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
- A sub-agent's completion, a synthesis and a workflow's result
  (`injectKind: workflow`) answer the request that started them, so they open
  no stretch of their own: each belongs to the stretch it sits in, the one the
  last turn-opening row above it opened. Rows carry no turn id, so the result
  goes by position, not by who started the workflow: when the person's turn is
  the last one opened above it, its result and the reply to it stay with that
  turn, but a turn nobody typed that lands between the start and the result
  takes them (stamped replies aside), and a result that lands after the
  person's next message goes with that message.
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
stretch, so it and what is written after it stay open. A row nobody typed that
lands inside a turn and opens none of its own stays in the stretch it landed in
(`isOtherRowInTurn`): a note or a wake steered into a running turn
(`meta.steer`), and an `inject` row that dispatches nothing (a note from a
terminal, the command line or an app, `meta.noteSession`; a hook's halt marker;
a policy-block notice; an automatic recovery, `injectKind: recovery`; a kind this
build does not know). Inside the person's stretch the fold folds that row alone,
as a turn nobody typed, and nothing written after it. A replay of the person's
own request (`injectKind: user_replay`), an inline app's message, a sub-agent's
completion and a synthesis are never such a row.

A turn nobody typed that the person's message cut is queued again behind it
(`chat_turn/turn_ledgers.py`, `_requeue_owner_cut`) and comes back inside the
person's stretch as a `recovery` or `user_replay` row that carries the cut
turn's actor (`meta.turnActor`). Such a row whose actor is in the closed list
`cron`, `crew`, `autonudge`, `resource` (`isRerunOfTurnNobodyTyped`; the
actors `_queue_recovery` can write for a turn no person started, and no
recovery is queued for a turn an agent started) opens a stretch nobody typed
when the person's stretch it lands in is in a run turn of theirs: the newest
row before it that opens a run turn is a message of the person's. Then the
automation's actor cannot be that turn's, and it is an earlier, cut turn coming
back: it and the rows after it, up to the person's next message, fold as one
turn. This holds also when their stretch began on a second message typed into
their own running turn. The actor is the turn's, set once at its entry
(`turn_entry.py`), so a message the person typed into a running turn nobody
typed (a steer) or parked behind it leaves the actor as it was: when the newest
row that opens a run turn is nobody's, a recovery of that turn is the turn the
person answered, and it stays the person's, drawn with the reply to their
words. With no row that opens a run turn loaded before it, nothing proves it
nobody's, and it stays the person's. Any other actor, or none, reads as the
person's. The gateway drains a recovery alone and never merges entries
of two actors (`_dequeue_next_message`), so no row holds the person's words
under an automation's actor. A cut note from another chat whose run again
carries no such actor stays drawn: the run again copies the cut turn's actor
and addresses, and no mark of the note's sender was found on it.
Rows before the first
loaded prompt, and a sub-agent's report that lands after a turn nobody typed
while the person's own fan-out may still be open, have no known owner and are
never folded.

## The one label rule

`website/src/pages/chat/replyAsks.ts` is the only place in the browser that
answers "does this reply carry something to find again". It reads the line the
way the gateway's waiting-ask record does (`dashboard/needs_you.py`, `_LABEL_RE`
and `question_labels`, with the fence walker `_FenceWalk` in `constants.py`),
ported rule for rule: lines split where Python's `splitlines` splits them; up to
three spaces, then an optional list marker, heading marks and an opening
emphasis, then `[R<n>]` or `[Q<n><letter>]` not followed by `(`; a fence line, a
line inside a fence and a quoted line never count; a fence closes only on a run
of its own character at least as long with nothing after it; and a fence run
after a list marker, a quote marker or four or more spaces leaves the rest of
the text unread. The gateway's record reads question labels only, since only a
question waits; this rule also reads reference labels, since a reference is
found again too. A reply whose `[OPTIONS:]` line draws at least one choice
(`app-sdk/protocol/options.ts`, `parseOptions`) carries an ask as well. That is
the parser that draws the chips, read as it reads them: the last marker in the
reply, on whatever line, with no fence handling, so a reply counts exactly when
it draws choices. Only an
agent reply counts (`role: assistant`): not a system notice, and not an envelope
another writer appends (a workflow result, a sub-agent's completion,
`isEnvelopeRow`). The answer is remembered per row object, so a streaming flush
reads no settled row's text again. The fold, the navigator's marks and the
reading place's restore (`foldMemberOf`) all read this rule.

No fixture is shared between the gateway's tests and the browser's, so the two
copies are held together by their own tests and this text; a change to either
must change both.

## What folds, and what never does

`website/src/pages/chat/ownTurnsFold.ts` turns the page's display rows into the
folded ones. It runs last in `useTranscriptRows`, after grouping, the running
flag, the deferral and the inline-app promotion, and hands back the very array
it was given when nothing folds.

- A run is one or more consecutive turns nobody typed. It folds as one line up
  to the first row drawn on its own (below: a reply with a label or choices,
  the reply a turn ended on, the named ask's row, a reply a card block is open
  on), and what follows that row folds as a line of its own. So a run whose
  turns each ended on a reply draws one line per turn, each with its reply
  below it.
- A turn nobody typed folds whole but for the replies below: its prompt, its
  steps, its errors, its retry notices and its stop cards. An error, a retry
  notice or a stop card inside the answer to the person's own message stays
  drawn with that answer.
- A reply that carries a label or choices (the one label rule above) stays
  drawn on its own, also in a turn nobody typed: its prompt and steps fold in
  the line before it, and the rows after it in a line of their own. That line
  also opens when the line that holds the turn's prompt is open, so a row that
  becomes drawn inside an open line (a card block opened on a reply there)
  closes nothing below it. The chat's order is kept.
- So does the reply a turn nobody typed ended on, whatever its length: the
  agent's own reply (`role: assistant`, not a system notice, not an envelope,
  `isEnvelopeRow`) that carries the turn's end (`endsItsTurn`: the runner's
  stamp, or the store's live mark before the refresh brings the stamp) and
  draws text (`isHiddenInvisibleAssistantRow` with file chips and the Steered
  chip left out). A stretch that holds more than one run turn (a sub-agent's
  completion or a synthesis continues it) keeps each such reply. A row that
  carries the end and draws no text (a steering note only) hands its place up
  (`endedTurnOn`): the walk moves up from it past every row that draws no text
  (a steering-note-only row included), every system notice and every row that
  is not a reply (a step, an error), to
  the first reply above it that draws text, which stays drawn; it hands nothing
  past the person's row, a row that opens a turn, or a reply still streaming.
  It is the walk the reply footer moves up by (`replyTurnStats`,
  `replyFooter.ts`), here reading the live mark too. A say-nothing reply
  (invisible text only) that carries the end hands nothing up, so a turn that
  ended quiet has no reply and folds whole. A progress note with no end on it
  folds with the turn's steps.
- The line's count is the number of turns whose prompt it holds; a line that
  holds only the rows after a drawn reply (the rest of a turn whose prompt is in
  the line before) says one.
- While the transcript is running, the newest turn and what follows it never
  fold: nothing folds under the reader's eyes while it is written. A turn the
  page drew while it was written stays drawn after it ends, until the next
  turn's prompt arrives: `useTranscriptRows` notes that turn's prompt
  (`heldTurnKey`) while it runs with the switch on, in this chat, and the fold
  holds it (`held`) while it is the newest turn. Then it folds with the next
  turn's arrival, never at its own end, all but the reply it ended on. Leaving the chat drops the note. A page
  that enters the chat (from another chat too), a reload
  and a switch turned off and on noted nothing, so there an ended turn folds
  like any other turn nobody typed: a turn whose last row that is not a status
  row carries its end (`endsItsTurn`) is not held again by a running flag that
  comes before the next prompt. Known limit: a held turn folds when the next
  turn's prompt arrives, and no reading place is held for that change: a reader
  still inside that turn sees it close into its fold line.
- A turn that holds an approval or a form still waiting for an answer never
  folds.
- A reply with a label's card block open on it
  (`linkPreview/linkPreviewGaps.ts`, `openBlockMessages`) stays drawn on its own
  while the block is open, and folds as above once it closes: a turn that
  starts while the person reads a block does not take the block away.
- A question that waits on the person is read from the sessions list's own
  answer for the chat (`needsYouOf`, `lib/needsYou.ts`): no second count and no
  parse. The answer names the row of the oldest waiting ask and how many wait.
  That row stays drawn on its own, like a reply with a label.
- A row or a turn that stays drawn splits its run: what lies before it and after
  it folds as lines of their own. A turn the grouper drew as one block is cut
  into blocks at such a row; an opened line draws a cut turn's steps as a block,
  the way the switch off draws them. Known limit: a row nobody typed folded
  inside the person's turn cuts their turn's block in two, each piece drawn as
  a finished block, so a reply written before that row can read as the turn's
  end; nothing of theirs is hidden.
- When the record names no row (an approval held elsewhere, a question card)
  or a row that is not loaded, its asks have no row the fold can keep drawn.
  Then the fold line nearest the composer says **Needs you** in the list's
  colour, how many asks wait (the list's own "open asks" words), and the
  oldest's label and first words. The other lines say nothing of the wait.
- When the named row is loaded and one ask waits, no line says anything of
  the wait.
- When the named row is loaded and more than one waits, the record names the
  oldest ask's row only. For a chat an installed app's store of waiting asks
  knows, it counts every waiting record and names the oldest one's reply, so
  the newer asks can sit in later replies, in turns that fold. (Only for a chat
  no store knows does the gateway read labelled questions from the newest reply
  alone.) So the fold line nearest the composer says **Needs you** and the
  count, without words, when its run starts after the named row's message; a
  last run that lies before the named row could hold no newer ask and says
  nothing. An approval or a form keeps its own turn drawn. A newer ask whose
  reply carries a question label is drawn itself by the label rule, so the
  count matters for an ask the rule cannot draw (a store's record on a reply
  with no label line). Naming every waiting ask's row would take a new field on
  every sessions-list row; it is not done.

A fold line is a display row of kind `turn` carrying `ownFold`. Closed, it holds
every row of its run. Open, it is a
header with no rows of its own and the run's rows follow it as ordinary rows:
opening a line adds rows below it and moves nothing above it. A line is open
while the reader has opened any turn of its run, so a run that grows at either
end stays as the reader left it; a line that holds the rest of a turn is open
also while the line that holds that turn's prompt is (`OwnTurnsFold.promptIds`).
"Hide" on an open line closes what opening it opened (`toggleFold`): it drops
every turn of its run and, on a line that holds the rest of a turn, that
turn's prompt, so the turn's lines close together from any of them. A line of
another turn stays as it was, and a line that another opened turn of its run
keeps open stays open. "Show" is unchanged. Opening a line does not turn the
switch off;
open lines are not remembered across chats.

The line's row key is named by the run's first turn, which holds while turns
join the run at its end; its scroll-anchor identity is named by the run's last
turn, which holds while an older page of history feeds the run's head.

## Every jump opens its fold

Every road that scrolls the chat to a message goes through `navToMessage`
(`pages/chat/useNavToDisplayIndex.ts`): a hit of Search all chats, a `?msg=`
link, "Show in chat", a pin, a quote, a label's card jump and its Back pill, the
turn navigator. With the switch on, a jump to a message inside a closed line
opens that line (`revealFold`, no reading place held) and lands on the message;
the switch stays on. The reading place a chat is restored to on entry or after a
reload opens the line it lies in from the first rows drawn
(`foldMemberOf`), so the restore finds its row. A place on a row that is drawn
(a reply with a label, a reply a turn ended on, a turn still waiting) opens nothing, then or once that
turn joins a run. A place on the named ask's row or on a reply a card block
keeps drawn is read without them, so it still names its turn, whose line then
opens once it would fold (a shortcut: deciding from the folded rows would cover
it). The same shortcut misses a place on a row after such a row: it names the
turn's prompt, while that row sits in the line of the rest of the turn, which
opens with the prompt's line only while that line is drawn as a line of its
own. The pinned prompt and the turn
keys only ever aim at a drawn prompt, never at a closed line.

## The turn navigator and the turn keys

Off, the navigator and Alt+Up / Alt+Down are as without the feature. On, they
mark and step through the turns the person opened (`isPersonRow`) and the
replies with a label that stay drawn outside them (the one label rule), and
"Turn n of N" counts those: a run nobody typed has no mark, so no step lands
inside a closed line. A reply a turn nobody typed ended on is drawn and has no
mark: the navigator reads the label rule itself (`hooks/useChatNavigation.ts`),
not the fold.

## Live equals reloaded

Each kind of row that opens a turn nobody typed carries the mark the rule reads
on the live row as on the stored one: `nudge` and `inject` are roles, a
delivered note's `chat_message` echo carries `meta.relay`, and a queued send's
row is rebuilt in the browser from the drain's `queue_pop` frame, which carries
the entry's `turnActor` (`chat_turn/drained_rows.py`; the browser copies it in
`store/chat/queue.ts`, as a short string only). The person's own rows need no
mark at all, so no road by which a person's message becomes a row can lose one.

The reply a turn ended on is read the same way live and reloaded where the
store's mark and the runner's stamp name the same row: the store marks the
turn's last reply when the turn ends (`meta.turnEnded`, `store/chat/runState.ts`),
the refresh brings the runner's stamp (`turn_stats`), and `endsItsTurn` reads
either, so that reply stays drawn before the refresh and after it, a
steering-note-only end's hand-up included. Two known cases differ until the
refresh, and are not fixed here: a turn that ends after a tool call with no
closing text, whose progress note before that call the store leaves unmarked,
so it folds until the refresh brings the stamp on it; and a notice left below
the reply that takes the live mark in its place, so the reply folds until the
refresh brings its stamp.

## The switch and the key

`pages/chat/page/OwnTurnsChip.tsx` is a `role="switch"` button, first in the
title row's trailing group. While the title sits in the phone's top bar, the
switch is a `menuitemcheckbox` row of the bar's More actions menu, under Search,
with a check while on, and an accent dot on the menu's button says it is on (the
concurrency dot wins when both are due; `pages/chat/page/MobileTopBar.tsx`).
Either is drawn only in a chat that holds a turn nobody typed, and neither on a
worker chat's breadcrumb header; the view folds nothing where no switch is
drawn, so no chat can be left folded with no way back. In a narrow row the chip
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
message the person typed shows its fold lines, its replies with a label, the
replies its turns ended on and,
while it runs, the newest turn; earlier
messages of the person's appear as earlier pages load.

## Tests

- `website/src/pages/chat/turnOwner.test.ts`: every road by which a person's
  message becomes a row, each kind of row nobody typed as stored and as it
  arrives live, the stretches.
- `website/src/pages/chat/replyAsks.test.ts`: the label lines that count and
  the ones that do not (mid-line, code, quotes, links), the gateway's fence
  rules one by one and its line breaks, the `[OPTIONS:]` line, and the rows
  that are never an agent's reply (an envelope included).
- `website/src/pages/chat/ownTurnsFold.test.ts`: what folds, what never does,
  a labelled reply drawn alone in a turn nobody typed, a note steered into the
  person's turn, a note from a terminal, a hook's notice and a recovery in the
  person's turn, a replay of their request, a turn nobody typed cut by the
  person and run again behind them, a recovery of a turn the person steered
  into, the errors and recoveries of a
  folded turn and the error in the person's answer, a turn that ended under a
  running flag, a turn the reader saw run held until the next prompt, an opened line over a cut turn, the rest of a turn opening with
  its prompt's line,
  the waiting question (the named row first and in the middle of its run, one
  or more waiting, its row not loaded or not named), opened lines, the line's
  identity, a reply with a card block open, the turn a saved reading place
  names, and a chat where nearly every turn is one nobody typed while several
  asks wait (the newest reply holding them, a turn still running at the tail,
  an unrecovered error in the middle); the reply a turn nobody typed ended on
  (three turns of three kinds with each reply drawn, a short reply, two quiet
  ends in one line, a steering-note-only end handing its place up, a progress
  note folding, the stamp and the live mark folding alike, the reading place,
  and a chat with no turn nobody typed handed back as it was).
- `website/src/pages/chat/page/transcriptRows.ownTurns.test.ts`: off is the same
  array and the same keys; on, the line's row and key, the waiting ask's row
  and a card block's reply drawn between lines, a turn that ran while the chat
  was open staying drawn until the next prompt and folding on a remount, a
  switch flip and a return from another chat, all but the reply it ended on.
- `website/src/pages/chat/page/useOwnTurnsView.test.tsx`: the per-chat memory,
  the key, opened lines, the wait read from the sessions list, the reading place,
  the line a jump opens, the line a reload's reading place opens, a reply with a
  label that opens nothing, a card block keeping its reply.
- `website/src/pages/chat/page/ownTurnsHide.test.tsx`: "Hide" on the later line
  of a turn closes it and the line that opened it, "Hide" on the first line
  still closes both, and a line of another turn that was open stays open.
- `website/src/pages/chat/page/ownTurnsJumps.test.tsx`: every road that jumps to
  a message opens the closed line it is in, and only that.
- `website/src/pages/chat/page/ownTurnsNavigator.test.tsx`: the turn navigator's
  marks off and on.
- `website/src/test/MobileTopBar.ownTurns.test.tsx`: the phone's menu row and
  the dot on its button.
- `website/src/store/chat/queue.ownTurnsAnswers.test.ts`,
  `website/src/test/UseWebSocketCoverage.test.tsx`: an answer from a card's
  answering line, queued or steered, live and after a reload, is the person's
  row.
- `website/src/pages/chat/page/OwnTurnsChip.test.tsx`,
  `website/src/pages/chat/OwnTurnsFoldLine.test.tsx`: roles, names, tips, the
  Needs-you colour.
- `website/src/store/chat/queue.turnActor.test.ts`,
  `test/test_queue_pop_turn_actor.py`: the sender stamp on a drained queue row,
  in the browser and in the frame.

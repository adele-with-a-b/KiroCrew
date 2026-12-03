# On this fork a chat that starts to wait on the owner raises one bell note, told once per wait

Decided by: the owner of this fork
Date: 2026-12-03

## Decision

On this fork, when a chat starts to wait on the owner, the bell gets one note
for that chat, with a desktop banner and a phone push. One note per chat: a
second ask in the same chat updates that note. When nothing waits any more the
note settles by itself into one dimmed row.

1. **One source.** The note is raised from the `needs_you` value on the chat's
   row of the slots list, on the path that broadcasts the list. Nothing else
   decides it: no second reading of the transcript, no store of waiting asks.
2. **One note per chat**, on its own channel `system.needs_you`, which the
   owner may mute or re-prioritise like any channel that is not an approval's.
   No app, agent or other session can publish, replace, dismiss or mute it.
3. **Told once per wait.** Which asks the owner was already told of is kept
   with the chat itself, so a restart does not shout again. The same wait never
   shouts twice: not after a restart, not when a turn nobody typed asks the
   same again, not when a store of waiting asks becomes unreadable and comes
   back, not when an ask set aside is brought back. A new ask does shout, also
   under an id used before, once the earlier ask has ended. An ask that is only
   out of sight is still told. Where the list cannot tell an ended ask from a
   hidden one, the note stays quiet. Quiet means quiet on every surface: no
   sound, no banner in the open dashboard, no desktop banner, no phone push
   and no post to a chat route.
4. **An app's store alone never shouts.** An ask that an installed app's store
   of waiting asks holds raises the note only when the store ties it to a
   reply Crew wrote in that chat, and the store's asks shout once for each
   such reply, however many questions the store adds for it. A reply that
   reuses an old label beside a fresh one can shout twice: once for the fresh
   label Crew reads, once for the store's ask of the old one. Any other ask of
   a store is counted and shown in the note, quietly.
5. **The settled row says "Answered" only when Crew can tell.** That is when
   the ask stopped waiting at the owner's own message, or when the app's store
   records the question as answered. In every other case it says "No longer
   waiting".
6. **An approval never raises this note.** A chat whose only waiting ask is an
   approval gets a row in the bell and nothing else from this note; an
   approval that joins a waiting chat updates its note without an alert.
7. **Two surface switches.** The owner can turn off the banner and the phone
   push of this note separately, and the note itself. A switch that is off wins
   also where the owner raised the channel's priority.

## Why

- A chat that waits on the owner was shown only as a row of the session list:
  an owner on another page, in another window or away from the desk was not
  told. The owner ordered a note for it.
- One note per chat, updated in place, keeps a chat with five open questions
  from filling the bell with five rows.
- The ids of asks recur (a label is used again, an options line has one id per
  chat), so "told once, told for ever" would silence a new question, and
  "told on every change" would shout again for a question the owner already
  knows of. The record of what was told therefore follows each wait.
- An app writes its store without Crew seeing a reply: a store that could
  shout by itself could push the owner's phone at will, past the rate limit
  of the app's own notes and past the owner's mute of that app.
- A settled row that says "Answered" for a question that was withdrawn or
  expired tells the owner something untrue about their own chat.
- Point 6 keeps the recorded decision on approvals as it is. That entry,
  `2026-10-29-crew-member-approvals-notify.md`, says: "A Crew Mode crew
  member's tool approval raises the chime, the unread mark, the bell note, the
  in-app banner and the OS toast like any chat's." An approval already alerts
  on its own protected channel; a second banner from this note for the same
  approval would be one alert too many, and this entry reverses nothing of
  that one.
- The first pass after a start is quiet: the owner can already see those
  waits, and a banner and a push for each on every restart would teach the
  owner to ignore them.

## Evidence

- The owner's rulings, given on 2026-12-03 in a private channel to the fork's
  maintainers. There is no public link to them.
- The pull request of this fork that adds the note names this entry.

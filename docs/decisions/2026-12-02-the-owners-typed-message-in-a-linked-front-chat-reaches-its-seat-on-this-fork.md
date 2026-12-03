# On this fork the owner's message typed in a linked front chat reaches its seat as the owner's own, and only the owner's own typing does

Decided by: the owner of this fork
Date: 2026-12-02

## Decision

On this fork, a chat that owns a board (a seat) can have one front chat, set and
removed only by the owner's own act. A message the owner types in the front
reaches the seat with the same force as one typed in the seat itself: it stops a
turn Crew started there and runs first, it is never queued behind the running
work, never dropped, and no agent passes it on. Only the owner's own typing is
forwarded; a message that reaches the front any other way stays the front's own.

## Why

- A seat's chat owns a board, and every worker report and every check-in opens a
  turn in it. The owner reads and types in that same chat, so the owner's own
  lines are buried under turns nobody typed.
- The owner asked for a small second chat to type in, on one condition: an
  instruction typed there reaches the busy chat with the same force as typing in
  the busy chat itself.
- The gateway delivers it, with no agent in between, by the same test that
  decides the owner's typed message cuts a Crew-started turn. An agent gains no
  right: none can forward a message and none can write the board's record of it.
- Each forwarded message leaves one record on the seat's board before it is
  delivered, so the seat can read what the owner ordered and when.

## Evidence

- The owner's order, given on 2026-12-02 in a private channel to the fork's
  maintainers. There is no public link to it.
- The pull request of this fork that adds the link, the delivery and the board's
  order record names this entry.

# On this fork the seat's answer to a line the owner typed in its front shows in the front, as a row no model reads

Decided by: the owner of this fork
Date: 2026-12-03

## Decision

On this fork, when the owner types a line in a front and the seat answers it,
the gateway copies what the seat's agent said to that line into the front. The
owner reads the answer where the line was typed, without opening the seat.

- The copy is a display-only row (a `notice` of kind `seat_answer`). Only the
  gateway writes it. Nothing copied into a front ever enters a model's context,
  also after the link is removed and the front runs turns of its own again.
- It is written once, when the answer is complete, and before that when the seat
  stops to wait on a question card or a tool approval: the answer so far, then
  one line saying where the seat waits.
- A line that opened its own turn in the seat gets what the seat's chat keeps in
  view when a turn's steps are folded away: the turn's last message, and before
  it any message the agent marked to stay in view. A line that joined a turn
  already running gets every message the agent wrote after it, up to the first
  row another sender opened.
- Tool steps, thinking, notices, notes, check-ins and the text of turns the
  owner's line is not in are never copied.
- A tool approval and a blocking question card are still decided only in the
  seat, on their own cards. The front says so and names the seat.
- Every notice the owner reads names the linked chat by its title and its key.
  No notice calls a chat "seat" or "front"; those are the code's words. The
  chat a notice is read in is "this chat".
- One copy holds at most 20,000 characters, then one line says the rest is in
  the linked chat.
- A line that ran no turn in the front rings nothing there. The answer's arrival
  rings once.

This extends the entry of 2026-12-02,
`2026-12-02-the-owners-typed-message-in-a-linked-front-chat-reaches-its-seat-on-this-fork.md`,
and reverses nothing in it: the line still reaches the seat as the owner's own,
only the owner's own typing is forwarded, and no agent turn runs in the front.

## Why

- With the line delivered and the answer left in the seat, the owner still had
  to open the busy chat to read it. The front was a place to type and not a
  place to work from.
- An agent chooses the words of its reply. Copied as conversation, those words
  would be instructions to the front's agent the day the link is removed. As a
  display-only row they are words on a screen and nothing else.
- Copying every line of a long turn would bury the answer under working notes.
  The seat's own chat already has a rule for what stays in view; the front
  follows it, so the owner reads the same answer in both chats.
- An approval answered from a second chat would be a second road to a decision
  that has one card and one wait. The front points to it and adds no road.
- "Seat" and "front" name roles the owner never chose words for. A title and a
  key name the chat the owner sees in the list.

## Evidence

- The owner's rulings, given on 2026-12-03 in a private channel to the fork's
  maintainers. There is no public link to them.
- The pull request of this fork that adds the copy names this entry.

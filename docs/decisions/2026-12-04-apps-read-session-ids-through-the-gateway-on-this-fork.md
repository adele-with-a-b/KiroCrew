# On this fork an app reads open and closed chats' session ids through one gateway route, not from the session map file

Decided by: the owner of this fork, through the fork's Conductor
Date: 2026-12-04
Upstream verdict: fork-only for now; nothing is sent upstream.

## Decision

On this fork, an app that needs a chat's key, native session ids, provider,
agent name or creation time, open or closed, reads them from
`GET /api/chat/session-ids`, reachable only through its own owner-approved exact
`permissions.api` entry `=/api/chat/session-ids`. The app is shown the chats its
approved slot scope covers. A closed chat is judged from its saved metadata line,
and a chat that cannot be judged is left out. Incognito and temporary chats are
never listed, open or closed, and neither is a live Conductor-mode worker. A
private chat is named only by an id the caller sent: up to 100 `sid` values, and
the sent ids that belong to a private chat the caller would otherwise be shown
come back in `private_sids`, with nothing else about it. A chat another chat
opened is listed with `dispatched: true` and nothing about its creator. The
answer carries ten fields per chat and nothing else, and it is not complete: an
absent chat proves nothing. Reading `session_map.json` as a file is no contract.

## Why

- The session map file has no version and is planned to change shape, holds far
  more than the four facts an app needs (paths, channel bindings, privacy flags),
  any agent can write it, and no rule allows an app backend to read it. A gateway
  route gives the four facts from the map the gateway itself keeps, and nothing
  more.
- A route that an entry the app already holds would cover (its own prefix, an
  exact `/api/chat`, the `/api/chat/slots` prefix, a config entry) would hand it
  closed chats with no new approval; so only the route's own exact entry, approved
  anew, reaches it, and a wider entry is refused in the handler.
- A chat another chat opened is listed, with the boolean only: a closed chat's
  Conductor-mode worker status cannot be rebuilt from stored facts (the roots are
  known in memory only), the app applies its own rule to the boolean, and such a
  chat's live frames already reach an app holding the same scope. A live
  Conductor-mode worker, which the gateway can tell, is never listed.
- The consuming app filed some private chats before its own fix and must find
  them again; a closed private chat has no slot, so only this route can say it.
  It says so only for an id the caller already holds, so it tells the caller
  nothing new about the chat.
- What a closed private dashboard chat leaves behind, and so what the route can
  say. Its session is mapped when it starts like any dashboard chat's
  (`session_allocation_parts/get_or_create.py`, the registration `set` names no
  memory mode), it is not resumed (the same file, `memory_mode != "persistent"`
  drops the resume), and closing it keeps its map row (`remove()` preserves the
  mapping, `session.md` "Lifecycle"). Its transcript is kept with its mode on the
  metadata line, incognito and temporary alike
  (`2026-09-25-incognito-and-temporary-chats-keep-their-transcript.md`; the
  `memory_mode` row of `slot_persistence/metadata_codec.py`). So for a closed
  incognito or temporary dashboard chat whose map row and transcript remain, a
  sent id that the row holds comes back in `private_sids`. No word is said when
  the row is gone (a row still on its first session whose native session file is
  gone is removed whole by a stale path; a deleted chat's row is deleted), when
  the transcript is gone or its line cannot be read, or for a channel chat made
  private by the channel modifier once it is closed (its key is not a dashboard
  key). The map's privacy flags are written only by that channel modifier
  (`messaging/privacy_mode.py`, `_land`, the one caller of `set_flag` for a mode);
  a private dashboard chat is marked by its slot's `memory_mode`, which its line
  keeps.
- Known gap, accepted: the saved metadata line a closed chat is judged from is a
  file the agent's own tools can write. An agent that rewrites its chat's line can
  change `origin` or `app` and make the chat visible to an app; it can remove
  `memory_mode`, and a closed private dashboard chat is then listed to an app in
  scope; it can change `linked_session_key` and `created_by`, which decide
  whether the chat is judged at all and its `dispatched` flag; and it chooses the
  text of `agent` and `created_at`. The app then reads that chat's ids, agent and
  creation time. That is the same trust the `history_deleted` frame and the app
  filter of `/api/sessions` already place in the line. No gateway-held record is
  built for it.
- Who is served unscoped: only the owner's dashboard session and an internal call
  that carries no app claim at all (the gateway's own). A dashboard session that is
  not the owner's is refused `403 owner_only` by the slot checkpoint, as on the
  per-chat ids route. A caller whose request carries an app claim is that app,
  whatever carried it, an app's agent on the internal transport included.
- No App Kit seam level names the route: a number of this fork's own would collide
  with upstream's numbering. An app learns the host offers the route by calling it;
  an absent route answers a `404` without the `slot_not_found` code.

## Evidence

- The owner's rulings, given on 2026-12-04 through the fork's Conductor in the
  fork's private work channel. There is no public link to them.
- The pull request of this fork that adds the route and this entry names it.

# door-fixture: a small test store for the store's door, read contract 1

A small test store's folder. It holds no real path, name, host or chat: every key, word and
time in it is made up. The contract it serves is the store's read contract, number 1 (the views
`door_chats_v1` and `door_waiting_v1`).

| File | What it is |
|---|---|
| `schema.sql` | The store's schema as a new file of the store's own code holds it. Generated, never edited by hand; the store's own test fails when it differs. Only the two views may be read. |
| `rows.sql` | Nine chats' rows; it only inserts. |
| `read_door.py` | The read recipe of a second process, standard library only (Python 3.9 and later). It checks the door's number first and reads nothing more of a file of another number, at that read. |

Build the store and read it (in WAL, as the store's own file is):

```sh
sqlite3 test.db 'PRAGMA journal_mode = WAL;'
sqlite3 test.db < schema.sql
sqlite3 test.db < rows.sql
/opt/homebrew/bin/python3 read_door.py test.db
```

Run the reader on a SQLite that opens a store at rest. The store's command leaves the file between writes
with no `-wal` and no `-shm` beside it. Some builds open that read-only and make both side files
themselves (Homebrew's Python, `/opt/homebrew/bin/python3`, the store's own command's; a standalone
Python with its own SQLite 3.50.4); macOS's own (`/usr/bin/python3`) refuses it, and the reader then
prints `{"state": "could not open"}`. A test of the reading project should read once after the writer's
connection is closed and both files are gone, as the store's own test does.

The nine chats, and what each view holds of them:

| Chat key | What it is | `door_chats_v1` | `door_waiting_v1` |
|---|---|---|---|
| `fixture:chat-1` | none waiting: one question answered, one reference | a row | one row, `status` `answered` |
| `fixture:chat-2` | one waiting; Crew's message id filled; a "Not now" press | a row, `quiet_at` set | one row, `waiting` |
| `fixture:chat-3` | two waiting: `Q1a` of numbering 0, and `Q1a` again after its numbering started again | a row | two rows, `epoch` 0 and 1 |
| `fixture:chat-4` | not filled to its end (`filled_at` null) | no row | no row (its waiting question included) |
| `fixture-session-5` | a terminal session, keyed by its session id | **no row** | **one row, `waiting`**: only the join leaves it out |
| `fixture:chat-6` | closed in Crew | no row | no row (its waiting question included) |
| `fixture:chat-7` | its agent not known | no row | no row (its waiting question included) |
| `fixture:chat-8` | none waiting: one set aside, one withdrawn, one past its 30 days (swept: words emptied) | a row | two rows, `aside` and `withdrawn`; the swept one has none |
| `fixture:chat-9` | three waiting a reader may not expect | a row | three rows, `waiting`: `R1` (a reference the person marked as a question), `Q1a` (a first Q line that asks nothing), `Q2a` (asked again in other words) |

So `door_waiting_v1` holds every question of a shown chat, whatever its status, and a terminal session's
questions too: a reader says `WHERE status = 'waiting'` and joins on `door_chats_v1`. A reader without the
join shows `fixture-session-5`'s question; one without the filter shows chat-1's and chat-8's. A question
is named by `(key, epoch, label)`, never by its label alone (chat-3), and its label need not start with `Q`
(chat-9's `R1`). chat-9's `Q2a` shows its FIRST words in `line`; the newer words are a row of the table
`versions` (in `rows.sql`), which no view shows and a reader does not read.

The reading, in SQL, inside one short read transaction of a read-only connection (`read_door.py` does
exactly this, then closes the connection):

```sql
SELECT name FROM sqlite_master WHERE type = 'view';   -- both door_chats_v1 and door_waiting_v1, or stop (wokeignore:rule=master)
SELECT key, through_at, seen_at, quiet_at FROM door_chats_v1;
SELECT w.key, w.epoch, w.label, w.asked_at, w.line, w.reply_ts, w.crew_mid, w.crew_ts,
       w.turn_by_person, w.asks_owner
  FROM door_waiting_v1 w JOIN door_chats_v1 c ON c.key = w.key
 WHERE w.status = 'waiting' ORDER BY w.key, w.asked_at, w.epoch, w.label;
```

`read_door.py test.db` prints one JSON line with one of three results, which never mean the same:

- `{"state": "read", "chats": {...}}`: for each of chat-1, chat-2, chat-3, chat-8 and chat-9 its three
  times and its waiting questions (none, one, two, none, three). `{}` would mean the store shows no chat.
- `{"state": "could not open"}`: no answer now (no file, the open refused, busy past the timeout, not a
  database, or a file with no door view at all: a store being made, whose writer commits the views after
  it makes the file). The reader keeps its own rule for that read, and never reads it as "no questions".
- `{"state": "other contract", "doors": [...]}`: the file has door views, but not both of number 1 (the
  ones it has are listed). Nothing of it is read at this read.

The reader latches on neither: it asks again at its next read, whatever the last one gave.

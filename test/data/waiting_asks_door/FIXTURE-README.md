# door-fixture: a small test store for the ref-links store's door, read contract 1

A folder to copy whole into another repo. It holds no real path, name, host or chat: every key, word and
time in it is made up. The contract it serves is the ref-links README's part "The door's read contract"
(number 1: the views `door_chats_v1` and `door_waiting_v1`).

| File | What it is |
|---|---|
| `schema.sql` | The store's schema as a new file of the store's own code holds it. Generated, never edited by hand; the store's repo fails a test when it differs. Only the two views may be read. |
| `rows.sql` | Four chats' rows; it only inserts. |
| `read_door.py` | The read recipe of a second process, standard library only (Python 3.9 and later). |

Build the store and read it:

```sh
sqlite3 test.db < schema.sql
sqlite3 test.db < rows.sql
python3 read_door.py test.db
```

The four chats, and what each view holds of them:

| Chat key | What it is | `door_chats_v1` | `door_waiting_v1` |
|---|---|---|---|
| `fixture:chat-1` | none waiting: one question answered, one reference | a row | one row, `status` `answered` |
| `fixture:chat-2` | one waiting; Crew's message id filled; a "Not now" press | a row, `quiet_at` set | one row, `waiting` |
| `fixture:chat-3` | two waiting: `Q1a` of numbering 0, and `Q1a` again after its numbering started again | a row | two rows, `epoch` 0 and 1 |
| `fixture:chat-4` | not filled to its end (`filled_at` null) | no row | no row (its waiting question included) |

So `door_waiting_v1` holds every question of a shown chat, whatever its status: a reader that wants the
waiting ones says `WHERE status = 'waiting'`. A question is named by `(key, epoch, label)`, never by its
label alone (chat-3).

The reading, in SQL, inside one short read transaction of a read-only connection (`read_door.py` does
exactly this, then closes the connection):

```sql
SELECT key, through_at, seen_at, quiet_at FROM door_chats_v1;
SELECT w.key, w.epoch, w.label, w.asked_at, w.line, w.reply_ts, w.crew_mid, w.crew_ts,
       w.turn_by_person, w.asks_owner
  FROM door_waiting_v1 w JOIN door_chats_v1 c ON c.key = w.key
 WHERE w.status = 'waiting' ORDER BY w.key, w.asked_at, w.epoch, w.label;
```

`python3 read_door.py test.db` prints one JSON line: for each of chat-1, chat-2 and chat-3 its three times and
its waiting questions (none, one, two); chat-4 is not in it. On a file that gives no answer (none there,
busy past the timeout, no door of number 1) it prints `null`: the reader keeps its own rule for that read,
and never reads it as "no questions".

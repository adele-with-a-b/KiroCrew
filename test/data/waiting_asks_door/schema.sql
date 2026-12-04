-- The ref-links store's schema, as a new file of the store's code holds it (sqlite_master, in order).
-- Made by the store's code, never by hand: tests/test_door_fixture.py --schema prints it, and the test
-- fails when this file differs. Only door_chats_v1 and door_waiting_v1 may be read (read contract 1).

CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT) WITHOUT ROWID;

CREATE TABLE chats(
  chat TEXT PRIMARY KEY, kind TEXT NOT NULL,            -- 'crew' | 'terminal'
  agent TEXT, agent_unknown INTEGER NOT NULL DEFAULT 0, -- no source said which agent runs it: tried again at each advance
  epoch INTEGER NOT NULL DEFAULT 0,
  state TEXT,                                           -- what the parse carries between two advances (JSON)
  rev INTEGER NOT NULL DEFAULT 0,                       -- moves with every write to the chat's parse: a writer that read an older one starts over
  through_at REAL,                                      -- the newest reply read for this chat
  seen_at REAL,                                         -- the last write for this chat
  read_at REAL,                                         -- the last read that reached the END of the chat's newest session:
                                                        -- never moved by sent(), by a read cut at its byte bound, or by an older session's advance

  filled_at REAL,                                       -- its transcript was first read to its end; null: still being filled
  quiet_at REAL,                                        -- his last press on Crew's "Not now"
  closed_at REAL,
  swept_at REAL,                                        -- a sweep removed its records while it was closed: a return reads it from its first line
  label_replies INTEGER NOT NULL DEFAULT 0              -- how many of its replies held a label line, every session in order (the finder's `replies`)
  ) WITHOUT ROWID;

CREATE TABLE sessions(
  sid TEXT PRIMARY KEY, chat TEXT NOT NULL, seq INTEGER NOT NULL,   -- seq: the order of a chat's sessions
  path TEXT, ino INTEGER, offset INTEGER NOT NULL DEFAULT 0, tail TEXT,
  began TEXT,                                           -- its first row's stamp: what orders a chat's sessions (_enroll)
  restart INTEGER,                                      -- a session the chat moved to: 1 when its numbering starts again at R1
  replayed INTEGER NOT NULL DEFAULT 0) WITHOUT ROWID;

CREATE TABLE records(
  chat TEXT NOT NULL, epoch INTEGER NOT NULL, label TEXT NOT NULL,
  kind TEXT NOT NULL, line TEXT NOT NULL, ask TEXT NOT NULL,
  item_label TEXT, rec TEXT, links TEXT,
  reply_uuid TEXT NOT NULL, reply_ts TEXT NOT NULL, asked_at REAL NOT NULL, pos INTEGER,
  crew_mid TEXT, crew_ts TEXT, asks_owner INTEGER NOT NULL DEFAULT 0, turn_by_person INTEGER,
  asks INTEGER NOT NULL DEFAULT 1,                      -- 0: a first Q line that asked nothing
  choices TEXT NOT NULL DEFAULT '[]',                   -- a question: the choices its asking reply offered (JSON list of strings)
  status TEXT NOT NULL, status_at REAL NOT NULL, status_line TEXT,
  answer TEXT, answer_uuid TEXT, answered_how TEXT,
  named_at REAL, named_reply TEXT, mentions INTEGER NOT NULL DEFAULT 0,
  expires_at REAL, gone_at REAL,                        -- gone: past its 30 days, its words emptied, its key kept
  revived INTEGER NOT NULL DEFAULT 0,                   -- written again after it was gone: its words are that later line's
  p TEXT,                                               -- the parse's own view of the record (JSON), never a reader's
  parse INTEGER NOT NULL,
  reply_links TEXT NOT NULL DEFAULT '[]',               -- a question: the links on the lines of the reply its `line` is from that sit in no labelled block (JSON list of strings)
  reply_links_more INTEGER NOT NULL DEFAULT 0,          -- how many more such links that reply had: past REPLY_LINKS_MAX, or longer than REPLY_LINK_CHARS
  label_replies_at INTEGER,                             -- chats.label_replies at the reply that wrote it (its first line, a re-ask in other words,
                                                        -- a new version; never a mention): the chat's minus this is how many labelled replies back it is
  PRIMARY KEY(chat, epoch, label)) WITHOUT ROWID;

CREATE INDEX records_waiting ON records(chat, asked_at) WHERE status = 'waiting';

CREATE INDEX records_expiry ON records(expires_at) WHERE expires_at IS NOT NULL;

CREATE TABLE versions(
  chat TEXT NOT NULL, epoch INTEGER NOT NULL, label TEXT NOT NULL, reply_uuid TEXT NOT NULL,
  at REAL NOT NULL, line TEXT NOT NULL, text TEXT NOT NULL, asks INTEGER NOT NULL,
  PRIMARY KEY(chat, epoch, label, reply_uuid)) WITHOUT ROWID;

CREATE TABLE carry(chat TEXT PRIMARY KEY, quiet_at REAL) WITHOUT ROWID;

CREATE TABLE forgotten(chat TEXT NOT NULL, sid TEXT NOT NULL, before REAL NOT NULL,
  at REAL NOT NULL, PRIMARY KEY(chat, sid)) WITHOUT ROWID;

CREATE VIEW door_chats_v1 AS
  SELECT chat AS key, through_at, seen_at, quiet_at FROM chats
  WHERE kind = 'crew' AND closed_at IS NULL AND filled_at IS NOT NULL AND agent_unknown = 0;

CREATE VIEW door_waiting_v1 AS
  SELECT r.chat AS key, r.label, r.epoch, r.status, r.asked_at, r.expires_at, r.line, r.crew_mid, r.crew_ts,
         r.reply_ts, r.turn_by_person, r.asks_owner
  FROM records r JOIN chats c ON c.chat = r.chat
  WHERE r.kind = 'question' AND r.gone_at IS NULL AND c.filled_at IS NOT NULL AND c.agent_unknown = 0
        AND c.closed_at IS NULL;


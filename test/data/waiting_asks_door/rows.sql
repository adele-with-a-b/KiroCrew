-- The store's door, read contract 1: a small test store's rows. Every key, word and time is made up.
-- Run it on a store file that has the schema already (schema.sql, or one the store's own code made); it only
-- inserts. Times are UTC epoch seconds (2026-11-25, 10:00 to 16:30; one record of 2026-10-20); stamps are the
-- transcript's ISO form.
-- Nine chats:
--   fixture:chat-1     none waiting: one question answered (in door_waiting_v1, status 'answered') and one
--                      reference (no view shows references)
--   fixture:chat-2     one waiting, Crew's message id filled, a "Not now" press at 11:15
--   fixture:chat-3     two waiting: Q1a of numbering 0, and Q1a again after its numbering started again (epoch 1)
--   fixture:chat-4     not filled to its end (filled_at NULL): in neither view, its waiting question too
--   fixture-session-5  a terminal session (kind 'terminal', keyed by its session id): its waiting question IS in
--                      door_waiting_v1, and the chat is not in door_chats_v1: only the join leaves it out
--   fixture:chat-6     closed in Crew: in neither view, its waiting question too
--   fixture:chat-7     its agent not known: in neither view, its waiting question too
--   fixture:chat-8     none waiting: one set aside, one withdrawn, one past its 30 days (swept: its words emptied,
--                      gone_at set; in no view)
--   fixture:chat-9     three waiting that a reader may not expect: R1, a reference the person marked as a question; Q1a,
--                      a first Q line that asks nothing; Q2a, asked again in other words (the view's line is the
--                      first words, the new ones are a row of versions, which no view shows)

INSERT INTO chats(chat, kind, agent, agent_unknown, epoch, through_at, seen_at, filled_at, quiet_at, closed_at) VALUES
  ('fixture:chat-1', 'crew', 'fixture-agent', 0, 0, 1795602600.0, 1795602605.0, 1795602605.0, NULL, NULL),
  ('fixture:chat-2', 'crew', 'fixture-agent', 0, 0, 1795604400.0, 1795604405.0, 1795604405.0, 1795605300.0, NULL),
  ('fixture:chat-3', 'crew', 'fixture-agent', 0, 1, 1795609800.0, 1795609805.0, 1795609805.0, NULL, NULL),
  ('fixture:chat-4', 'crew', 'fixture-agent', 0, 0, 1795611600.0, 1795611605.0, NULL, NULL, NULL),
  ('fixture-session-5', 'terminal', 'fixture-agent', 0, 0, 1795615200.0, 1795615205.0, 1795615205.0, NULL, NULL),
  ('fixture:chat-6', 'crew', 'fixture-agent', 0, 0, 1795617000.0, 1795617005.0, 1795617005.0, NULL, 1795617300.0),
  ('fixture:chat-7', 'crew', NULL, 1, 0, 1795618800.0, 1795618805.0, 1795618805.0, NULL, NULL),
  ('fixture:chat-8', 'crew', 'fixture-agent', 0, 0, 1795621200.0, 1795621205.0, 1795621205.0, NULL, NULL),
  ('fixture:chat-9', 'crew', 'fixture-agent', 0, 0, 1795624200.0, 1795624205.0, 1795624205.0, NULL, NULL);

INSERT INTO records(chat, epoch, label, kind, line, ask, reply_uuid, reply_ts, asked_at, pos, crew_mid, crew_ts,
                    asks_owner, turn_by_person, asks, status, status_at, status_line, answer, answered_how,
                    expires_at, gone_at, parse) VALUES
  ('fixture:chat-1', 0, 'R1', 'reference', '[R1] Plan one.', '[R1] Plan one.',
   'fixture-reply-1:0', '2026-11-25T10:00:00.000Z', 1795600800.0, 0, NULL, NULL,
   0, 1, 1, 'reference', 1795600800.0, NULL, NULL, NULL, 1798192800.0, NULL, 0),
  ('fixture:chat-1', 0, 'Q1a', 'question', '[Q1a] Question one? I would say yes.', '[Q1a] Question one? I would say yes.',
   'fixture-reply-1:0', '2026-11-25T10:00:00.000Z', 1795600800.0, 1, NULL, NULL,
   0, 1, 1, 'answered', 1795602600.0, NULL, 'Answer one', 'label', 1798194600.0, NULL, 0),
  ('fixture:chat-2', 0, 'Q1a', 'question', '[Q1a] Question two? I would say no.', '[Q1a] Question two? I would say no.',
   'fixture-reply-2:0', '2026-11-25T11:00:00.000Z', 1795604400.0, 0, 'fixture-message-2', '2026-11-25T11:00:01.000Z',
   0, 1, 1, 'waiting', 1795604400.0, NULL, NULL, NULL, NULL, NULL, 0),
  ('fixture:chat-3', 0, 'Q1a', 'question', '[Q1a] Question three? I would wait.', '[Q1a] Question three? I would wait.',
   'fixture-reply-3:0', '2026-11-25T12:00:00.000Z', 1795608000.0, 0, NULL, NULL,
   1, 0, 1, 'waiting', 1795608000.0, NULL, NULL, NULL, NULL, NULL, 0),
  ('fixture:chat-3', 1, 'Q1a', 'question', '[Q1a] Question four? I would go.', '[Q1a] Question four? I would go.',
   'fixture-reply-4:0', '2026-11-25T12:30:00.000Z', 1795609800.0, 0, NULL, NULL,
   0, NULL, 1, 'waiting', 1795609800.0, NULL, NULL, NULL, NULL, NULL, 0),
  ('fixture:chat-4', 0, 'Q1a', 'question', '[Q1a] Question five? I would say yes.', '[Q1a] Question five? I would say yes.',
   'fixture-reply-5:0', '2026-11-25T13:00:00.000Z', 1795611600.0, 0, NULL, NULL,
   0, 1, 1, 'waiting', 1795611600.0, NULL, NULL, NULL, NULL, NULL, 0),
  ('fixture-session-5', 0, 'Q1a', 'question', '[Q1a] Question six? I would say yes.', '[Q1a] Question six? I would say yes.',
   'fixture-reply-6:0', '2026-11-25T14:00:00.000Z', 1795615200.0, 0, NULL, NULL,
   0, 1, 1, 'waiting', 1795615200.0, NULL, NULL, NULL, NULL, NULL, 0),
  ('fixture:chat-6', 0, 'Q1a', 'question', '[Q1a] Question seven? I would say no.', '[Q1a] Question seven? I would say no.',
   'fixture-reply-7:0', '2026-11-25T14:30:00.000Z', 1795617000.0, 0, NULL, NULL,
   0, 1, 1, 'waiting', 1795617000.0, NULL, NULL, NULL, NULL, NULL, 0),
  ('fixture:chat-7', 0, 'Q1a', 'question', '[Q1a] Question eight? I would wait.', '[Q1a] Question eight? I would wait.',
   'fixture-reply-8:0', '2026-11-25T15:00:00.000Z', 1795618800.0, 0, NULL, NULL,
   0, 1, 1, 'waiting', 1795618800.0, NULL, NULL, NULL, NULL, NULL, 0),
  ('fixture:chat-8', 0, 'Q1a', 'question', '[Q1a] Question nine? I would go.', '[Q1a] Question nine? I would go.',
   'fixture-reply-9:0', '2026-11-25T15:30:00.000Z', 1795620600.0, 0, NULL, NULL,
   0, 1, 1, 'aside', 1795620900.0, NULL, NULL, NULL, NULL, NULL, 0),
  ('fixture:chat-8', 0, 'Q2a', 'question', '[Q2a] Question ten? I would say yes.', '[Q2a] Question ten? I would say yes.',
   'fixture-reply-9:0', '2026-11-25T15:30:00.000Z', 1795620600.0, 1, NULL, NULL,
   0, 1, 1, 'withdrawn', 1795621200.0, '[Q2a] Withdrawn: not needed now.', NULL, NULL, 1798213200.0, NULL, 0),
  ('fixture:chat-8', 0, 'Q3a', 'question', '', '',
   'fixture-reply-10:0', '2026-10-20T10:00:00.000Z', 1792490400.0, 2, NULL, NULL,
   0, 1, 1, 'answered', 1792491000.0, NULL, NULL, 'label', 1795083000.0, 1795514400.0, 0),
  ('fixture:chat-9', 0, 'R1', 'question', '[R1] Plan nine.', '[R1] Plan nine.',
   'fixture-reply-11:0', '2026-11-25T16:00:00.000Z', 1795622400.0, 0, NULL, NULL,
   0, 1, 1, 'waiting', 1795622400.0, NULL, NULL, NULL, NULL, NULL, 0),
  ('fixture:chat-9', 0, 'Q1a', 'question', '[Q1a] Plan nine is ready.', '[Q1a] Plan nine is ready.',
   'fixture-reply-11:0', '2026-11-25T16:00:00.000Z', 1795622400.0, 1, NULL, NULL,
   0, 1, 0, 'waiting', 1795622400.0, NULL, NULL, NULL, NULL, NULL, 0),
  ('fixture:chat-9', 0, 'Q2a', 'question', '[Q2a] Question eleven? I would say yes.', '[Q2a] Question eleven? I would say yes.',
   'fixture-reply-11:0', '2026-11-25T16:00:00.000Z', 1795622400.0, 2, NULL, NULL,
   0, 1, 1, 'waiting', 1795624200.0, NULL, NULL, NULL, NULL, NULL, 0);

-- chat-9's Q2a asked again in other words at 16:30: the record keeps its first line (above); the new words are here.
INSERT INTO versions(chat, epoch, label, reply_uuid, at, line, text, asks) VALUES
  ('fixture:chat-9', 0, 'Q2a', 'fixture-reply-12:0', 1795624200.0, '[Q2a] Question eleven, said again? I would say yes.',
   '[Q2a] Question eleven, said again? I would say yes.', 1);

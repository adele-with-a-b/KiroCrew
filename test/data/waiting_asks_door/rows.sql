-- The ref-links store's door, read contract 1: a small test store's rows. Every key, word and time is made up.
-- Run it on a store file that has the schema already (schema.sql, or one the store's own code made); it only
-- inserts. Times are UTC epoch seconds (2026-11-25, 10:00 to 13:00); stamps are the transcript's ISO form.
-- Four chats:
--   fixture:chat-1  none waiting: one question answered (in door_waiting_v1, status 'answered') and one
--                   reference (no view shows references)
--   fixture:chat-2  one waiting, Crew's message id filled, a "Not now" press at 11:15
--   fixture:chat-3  two waiting: Q1a of numbering 0, and Q1a again after its numbering started again (epoch 1)
--   fixture:chat-4  not filled to its end (filled_at NULL): in neither view, its waiting question too

INSERT INTO chats(chat, kind, agent, agent_unknown, epoch, through_at, seen_at, filled_at, quiet_at) VALUES
  ('fixture:chat-1', 'crew', 'fixture-agent', 0, 0, 1795602600.0, 1795602605.0, 1795602605.0, NULL),
  ('fixture:chat-2', 'crew', 'fixture-agent', 0, 0, 1795604400.0, 1795604405.0, 1795604405.0, 1795605300.0),
  ('fixture:chat-3', 'crew', 'fixture-agent', 0, 1, 1795609800.0, 1795609805.0, 1795609805.0, NULL),
  ('fixture:chat-4', 'crew', 'fixture-agent', 0, 0, 1795611600.0, 1795611605.0, NULL, NULL);

INSERT INTO records(chat, epoch, label, kind, line, ask, reply_uuid, reply_ts, asked_at, pos, crew_mid, crew_ts,
                    asks_owner, turn_by_person, status, status_at, answer, answered_how, expires_at, parse) VALUES
  ('fixture:chat-1', 0, 'R1', 'reference', '[R1] Plan one.', '[R1] Plan one.',
   'fixture-reply-1:0', '2026-11-25T10:00:00.000Z', 1795600800.0, 0, NULL, NULL,
   0, 1, 'reference', 1795600800.0, NULL, NULL, 1798192800.0, 0),
  ('fixture:chat-1', 0, 'Q1a', 'question', '[Q1a] Question one? I would say yes.', '[Q1a] Question one? I would say yes.',
   'fixture-reply-1:0', '2026-11-25T10:00:00.000Z', 1795600800.0, 1, NULL, NULL,
   0, 1, 'answered', 1795602600.0, 'Answer one', 'label', 1798194600.0, 0),
  ('fixture:chat-2', 0, 'Q1a', 'question', '[Q1a] Question two? I would say no.', '[Q1a] Question two? I would say no.',
   'fixture-reply-2:0', '2026-11-25T11:00:00.000Z', 1795604400.0, 0, 'fixture-message-2', '2026-11-25T11:00:01.000Z',
   0, 1, 'waiting', 1795604400.0, NULL, NULL, NULL, 0),
  ('fixture:chat-3', 0, 'Q1a', 'question', '[Q1a] Question three? I would wait.', '[Q1a] Question three? I would wait.',
   'fixture-reply-3:0', '2026-11-25T12:00:00.000Z', 1795608000.0, 0, NULL, NULL,
   1, 0, 'waiting', 1795608000.0, NULL, NULL, NULL, 0),
  ('fixture:chat-3', 1, 'Q1a', 'question', '[Q1a] Question four? I would go.', '[Q1a] Question four? I would go.',
   'fixture-reply-4:0', '2026-11-25T12:30:00.000Z', 1795609800.0, 0, NULL, NULL,
   0, NULL, 'waiting', 1795609800.0, NULL, NULL, NULL, 0),
  ('fixture:chat-4', 0, 'Q1a', 'question', '[Q1a] Question five? I would say yes.', '[Q1a] Question five? I would say yes.',
   'fixture-reply-5:0', '2026-11-25T13:00:00.000Z', 1795611600.0, 0, NULL, NULL,
   0, 1, 'waiting', 1795611600.0, NULL, NULL, NULL, 0);

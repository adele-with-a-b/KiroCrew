/**
 * The row a turn that ENDED carries its per-turn stats on: its last
 * assistant-role row for a completed turn (`_attach_turn_stats`), the newest
 * reply the runner recorded for any other end (`_persist_partial_reply`,
 * chat_turn/turn_reply_seams.py). The meta survives a reload; the runner's
 * `chat_segment` finalize is a live wire event, not a property of a row.
 *
 * A turn that produced no assistant message carries no stats, and neither does
 * an answer still streaming. A reply an error cut short DOES carry stats (the
 * runner stamps every turn end).
 *
 * Its own module, with no imports, so the protocol parsers (`options.ts`),
 * `searchableText` and the spoken tail (whose row type is narrower than a
 * `ChatMessage`) can read it without the display layer;
 * `pages/chat/groupDisplayItems.ts` re-exports it.
 */
export const isTurnEnd = (msg: { role?: string; meta?: unknown }): boolean =>
  msg.role === 'assistant' &&
  !!(msg.meta as Record<string, unknown> | null | undefined)?.turn_stats

/**
 * `isTurnEnd`, or the row a turn watched live ended on: the store marks it
 * (`meta.turnEnded`, in the store's run-state step `finalizeTurnTranscript`)
 * when the turn ends, before the slot refresh brings the server's stamp. For the
 * readers that draw or speak a reply the way its turn's end does (a reply
 * written wholly inside a thinking block, and "Only my messages" deciding whether
 * the newest turn has ended); the turn-boundary readers keep `isTurnEnd`, the
 * server's stamp.
 */
export const endsItsTurn = (msg: { role?: string; meta?: unknown }): boolean =>
  isTurnEnd(msg) ||
  (msg.role === 'assistant' && (msg.meta as Record<string, unknown> | null | undefined)?.turnEnded === true)

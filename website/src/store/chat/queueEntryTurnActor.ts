/**
 * The sender stamp of a drained queue entry (`meta.turnActor`: an app, a
 * script's schedule, another agent), read off the `queue_pop` frame.
 *
 * No `chat_message` echo follows a drained user row, so the row the pop
 * rebuilds IS the row until the next reload. The stored row carries the stamp,
 * so the rebuilt one carries it too: a reader that tells a person's turn from
 * an automated one (`pages/chat/turnOwner.ts`) gets the same answer before and
 * after a reload.
 *
 * Read from the FRAME only, like the sender and the author: the page's own
 * queued row never says who sent it.
 */

/** Longest stamp kept. The gateway's values are short words. */
const MAX_ACTOR_LENGTH = 32

export function queueEntryTurnActor(meta: unknown): { turnActor?: string } {
  const actor = meta && typeof meta === 'object' ? (meta as Record<string, unknown>).turnActor : undefined
  return typeof actor === 'string' && actor && actor.length <= MAX_ACTOR_LENGTH ? { turnActor: actor } : {}
}

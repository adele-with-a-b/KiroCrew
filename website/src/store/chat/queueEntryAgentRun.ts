/**
 * The agent run a drained queue entry was taken in (`meta.agentRun`: the
 * gateway's one id per run of queued agent messages that reached the model as
 * ONE turn, `_dequeue_agent_run`), read off the `queue_pop` frame.
 *
 * The stored row carries the id, and no `chat_message` echo follows a drained
 * user row, so the row the pop rebuilds carries it too: a Bot's chat reads the
 * run's rows as one turn (`components/chat/agentRows.ts`) before a reload as
 * after one.
 *
 * Read from the FRAME only, like the turn actor: the page's own queued row
 * never says which run it joined.
 */

/** Longest id kept. The gateway's ids are twelve hex digits. */
const MAX_RUN_LENGTH = 64

export function queueEntryAgentRun(meta: unknown): { agentRun?: string } {
  const run = meta && typeof meta === 'object' ? (meta as Record<string, unknown>).agentRun : undefined
  return typeof run === 'string' && run && run.length <= MAX_RUN_LENGTH ? { agentRun: run } : {}
}

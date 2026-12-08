/**
 * The gateway's mark on a queued entry another agent sent (`meta.agentSent`,
 * `AGENT_SENT_WIRE_KEY` in `dashboard/slot_queue_repository.py`): a crew actor
 * or a `session_send` sender. Read off the slot-detail listing and the
 * `queue_push` frame, so a Bot's chat draws the waiting entry as the folded
 * row its drained row gets (`components/chat/agentRows.ts`) and never as the
 * person's own bubble. Only the gateway writes it; a person's send has none.
 */

/** Who sent a queued entry, as far as the gateway knows: the sending chat's
 *  key and its title at the send, when the entry came from another chat. */
export interface AgentSentMark {
  senderKey?: string
  senderTitle?: string
}

/** Longest key or title kept; the gateway bounds the title itself. */
const MAX_FIELD = 200

function field(v: unknown): string | undefined {
  return typeof v === 'string' && v && v.length <= MAX_FIELD ? v : undefined
}

export function queueEntryAgentSent(meta: unknown): { agentSent?: AgentSentMark } {
  const raw = meta && typeof meta === 'object' ? (meta as Record<string, unknown>).agentSent : undefined
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return {}
  const senderKey = field((raw as Record<string, unknown>).senderKey)
  const senderTitle = field((raw as Record<string, unknown>).senderTitle)
  return { agentSent: { ...(senderKey ? { senderKey } : {}), ...(senderTitle ? { senderTitle } : {}) } }
}

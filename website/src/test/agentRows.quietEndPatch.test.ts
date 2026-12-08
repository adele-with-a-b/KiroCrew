/**
 * A folded agent row's "Read" follows the live quiet-end stamp.
 *
 * A turn that ends on `nothing_to_do` writes no reply row: the gateway stamps
 * `meta.ends_turn` on the applied call's tool row and patches it live
 * (`chat_message_update` keyed by the row's `ts`, `chat_turn/tool_results.py`).
 * Until the patch lands the row's turn carries no end-of-turn stamp, so the row
 * shows no state; once it lands, "Read · nothing for you". Names are made up.
 */
import { describe, it, expect } from 'vitest'
import reducer, { sseChatMessagePatchByTs } from '../store/chatSlice'
import type { ChatMessage } from '../types'
import { agentRowTurn } from '../components/chat/agentRows'

const SLOT = 'chat-2'
const ENV = '[sent by session chat-atlas via session_send] '
const ROW: ChatMessage = {
  role: 'user', content: ENV + 'report', cls: 'msg msg-u', ts: 't1',
  meta: { relay: { senderKey: 'chat-atlas', via: 'session_send', envelope: [[0, ENV.length]] } },
}
const TOOL: ChatMessage = {
  role: 'tool', content: '🔧 @kirocrew-core/nothing_to_do', cls: 'msg msg-tool', ts: 't2',
  meta: { tool_call_id: 'b', tool_name: 'nothing_to_do', mcp_server: 'kirocrew-core' },
}

describe("a folded agent row's state follows the live quiet-end patch", () => {
  it('no state before the patch, "Read" once ends_turn lands on the tool row', () => {
    const initial = reducer(undefined, { type: '@@INIT' })
    const before = { ...initial, activeSlot: SLOT, messages: [ROW, TOOL] }
    const row = () => before.messages[0]
    expect(agentRowTurn(before.messages, row(), false).state).toBe('none')
    const after = reducer(before, sseChatMessagePatchByTs({ slot: SLOT, ts: 't2', meta: { ends_turn: true } }))
    expect(after.messages[1].meta?.ends_turn).toBe(true)
    expect(agentRowTurn(after.messages, after.messages[0], false).state).toBe('read')
  })
})

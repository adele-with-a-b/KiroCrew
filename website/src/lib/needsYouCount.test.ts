import { describe, it, expect } from 'vitest'
import { createTestStore } from '../test/helpers'
import { selectBotThreadsWaitingOnYou, selectChatsWaitingOnYou } from './needsYouCount'
import type { RootState } from '../store'
import type { ChatSlot } from '../types'

const asked = (words: string) => ({ count: 1, oldest_ts: 1_764_150_000, first_words: words, row_id: null, kinds: ['labelled'], ask_ids: ['label:Q1a'] })

// An ordinary chat that waits on the person, and one that does not.
const fern = { key: 'fern', title: 'Fern bed', needs_you: asked('Q1a Water the ferns before the frost?') }
const trip = { key: 'trip', title: 'Trip planner', needs_you: null }
// A Bot's thread (the Bots page's `member` slot) asking a labelled question, the same
// thread with nothing open, and a session that Bot dispatched, waiting on a tool approval.
const pebble = { key: 'member-pebble', mode: 'member', title: 'Pebble', agent: 'pebble', agent_kind: 'member', needs_you: asked('Q1a Seal the pebble path before the rain?') }
const pebbleQuiet = { ...pebble, needs_you: null }
const pebbleWorker = { key: 'pebble-work', title: 'Path survey', mate_root: 'member-pebble', pending_approval: true,
  needs_you: { count: 1, oldest_ts: 1_764_150_100, first_words: 'Bash · list the path', row_id: null, kinds: ['approval'], ask_ids: ['approval:r1'] } }

const stateOf = (slots: unknown[]) => createTestStore({
  dashboard: { slots: slots as ChatSlot[], unreadSlots: [] } as unknown as RootState['dashboard'],
  chat: { activeSlot: null } as unknown as RootState['chat'],
}).getState()

describe('the tab title counts a Bot thread by its own row, once', () => {
  it("counts a Bot's thread whose row says it waits", () => {
    expect(selectChatsWaitingOnYou(stateOf([fern, trip, pebble]))).toBe(2)
  })

  it("does not count a Bot's thread that does not wait", () => {
    expect(selectChatsWaitingOnYou(stateOf([fern, trip, pebbleQuiet]))).toBe(1)
  })

  it("with no Bot's thread waiting, counts what it counts today: a waiting session of a quiet Bot is no chat of the list", () => {
    expect(selectChatsWaitingOnYou(stateOf([fern, trip]))).toBe(1)
    expect(selectChatsWaitingOnYou(stateOf([fern, trip, pebbleQuiet, pebbleWorker]))).toBe(1)
  })

  it("counts a Bot's thread that waits, and whose session waits too, as one chat", () => {
    const state = stateOf([fern, trip, pebble, pebbleWorker])
    expect(selectChatsWaitingOnYou(state)).toBe(2)
    expect(selectBotThreadsWaitingOnYou(state)).toEqual(['member-pebble'])
  })
})

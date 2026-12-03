/**
 * The `needs_you` notification kind names its notes.
 *
 * The one note a chat raises when it starts to wait on the person carries the
 * kind `needs_you` on the `system.needs_you` channel. Without an entry in
 * `KIND_META` the bell's detail badge and an expanded stack's header would read
 * "Notification", as for a note of no known kind.
 */
import { describe, it, expect } from 'vitest'
import { KIND_META, DEFAULT_META } from '../components/notifications/notifMeta'
import { stackLabelOf } from '../components/notifications/notificationStacks'
import type { Notification } from '../types'

describe('KIND_META.needs_you', () => {
  it('reads "Needs you", as the channel does in Settings', () => {
    expect(KIND_META.needs_you.label).toBe('Needs you')
  })

  it('does not fall back to the default metadata', () => {
    expect(KIND_META.needs_you.icon).not.toBe(DEFAULT_META.icon)
    expect(KIND_META.needs_you.color).not.toBe(DEFAULT_META.color)
  })

  it('is tinted as a wait on the person, like an approval', () => {
    expect(KIND_META.needs_you.color).toBe(KIND_META.approval.color)
    expect(KIND_META.needs_you.borderColor).toBe(KIND_META.approval.borderColor)
  })

  it('names an expanded stack of these notes by the kind, not by the producer id', () => {
    // The notes carry `source: needs-you` on a system channel.
    const note = { ts: '1', kind: 'needs_you', source: 'needs-you', channel: 'system.needs_you', title: 'A chat needs you' } as unknown as Notification
    expect(stackLabelOf(note)).toBe('Needs you')
    // An app's note still names its app.
    const appNote = { ...note, source: 'oncall-radar', channel: 'oncall-radar.ticket-update' } as Notification
    expect(stackLabelOf(appNote)).toBe('oncall-radar')
  })
})

import { afterEach, describe, expect, it, vi } from 'vitest'
import { act, renderHook } from '@testing-library/react'
import { useComposerSend } from './composerSend'
import { useComposerDraftStores } from './composerDrafts'
import { useAutoSendIntake } from './launchIntake'

/**
 * The chat page's send gates while the signed-out banner shows and the socket is
 * still up. The latch is the banner's `mc-auth-required` / `mc-auth-cleared`
 * pair and its `#mc-session-expired` element (api/client.ts).
 */
const ref = <T,>(current: T) => ({ current })
const signOut = () => act(() => { window.dispatchEvent(new CustomEvent('mc-auth-required')) })

describe('the composer send gate on a signed-out page', () => {
  it('refuses with the latch set while the socket is up, and leaves the draft alone', async () => {
    const setInput = vi.fn()
    const dispatch = vi.fn()
    let send: ReturnType<typeof useComposerSend>['send'] = null!
    renderHook(() => {
      const stores = useComposerDraftStores()
      send = useComposerSend({
        connected: true, activeSlot: null, slots: [], dispatch, slotRunning: false, autoFollowAllowed: () => false, scrollBottom: vi.fn(),
        drafts: stores.drafts, fileDrafts: stores.fileDrafts, pasteDrafts: stores.pasteDrafts, sessionRefDrafts: stores.sessionRefDrafts,
        saveDrafts: stores.saveDrafts,
        composerSlotRef: ref<string | null>(null), composerMountedRef: ref(true), activeSlotRef: ref<string | null>(null),
        inputRef: ref('my answer'), pendingFilesRef: ref([]), pendingSessionsRef: ref([]), widgetPrefillRef: ref(null), composerRef: ref(null),
        messageQuote: { consume: () => ({ quote: null }), restage: vi.fn(), recoverInto: (text: string) => text },
        setInput, installPasteBlocks: vi.fn(), setPendingSessions: vi.fn(), readPasteBlocks: () => [],
        mergeSlotTokens: vi.fn(), knowledgeFetchRef: ref({ clearResults: vi.fn(), inject: vi.fn(), pendingKnowledge: null }),
      } as never).send
    })
    signOut()
    await expect(send()).resolves.toBe(false)
    expect(setInput).not.toHaveBeenCalled()
    expect(dispatch).not.toHaveBeenCalled()
  })
})

describe('an armed auto-send on a signed-out page', () => {
  let banner: HTMLElement | null = null
  afterEach(() => { banner?.remove(); banner = null })

  it('keeps the text armed while signed out and sends it once the banner clears', () => {
    // Already signed out when the page mounts: the latch seeds from the banner element.
    banner = document.createElement('div')
    banner.id = 'mc-session-expired'
    document.body.prepend(banner)
    const send = vi.fn(async () => true)
    const autoSendRef = ref<string | null>('my answer')
    renderHook(() => useAutoSendIntake({
      connected: true, send, autoSendTick: 0, autoSendRef, appLaunchSendRef: ref(null), widgetPrefillRef: ref(null),
      setInput: vi.fn(), raisePrefillHint: vi.fn(),
    } as never))
    expect(send).not.toHaveBeenCalled()
    expect(autoSendRef.current).toBe('my answer')
    act(() => {
      banner?.remove()
      window.dispatchEvent(new CustomEvent('mc-auth-cleared'))
    })
    expect(send).toHaveBeenCalledTimes(1)
    expect(send).toHaveBeenCalledWith('my answer', undefined, undefined, false)
    expect(autoSendRef.current).toBeNull()
  })
})

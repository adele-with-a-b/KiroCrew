/**
 * LinkPreviewLayer — runs app-contributed link previews (`contributes.linkPreviews`).
 *
 * The host owns detection: which links (the provider's declared hosts, https
 * only), the hover delay, leave and dismissal. No app code runs until a matching
 * link is hovered. Then the provider's card frame is created: an iframe that is
 * `sandbox="allow-scripts"` with no `allow-same-origin`, loading the gateway's
 * frame document, which imports the app's ESM `entry` and calls its
 * `activate(ctx)`. The card never runs in this document: it gets the hovered URL
 * or text, the anchor's rect and the theme over `postMessage`, and nothing else.
 * The dashboard positions and sizes the frame (`linkPreviewFrames.ts`); the
 * messages are in `linkPreviewProtocol.ts` and the module contract in
 * docs/app-kit/manifest-reference.md.
 *
 * @module linkPreview/LinkPreviewLayer
 */
import { useCallback, useEffect, useRef, useState, type RefObject } from 'react'
import { useQuery } from '@tanstack/react-query'
import { RotateCw } from 'lucide-react'
import { api } from '../api/client'
import ErrorNotice from '../components/ErrorNotice'
import { Btn } from '../components/ui'
import { activeElementIsEditable, isEditableTarget } from '../utils/editableTarget'
import { useFrameLinkBridge } from '../hooks/useFrameLinkBridge'
import { useIsMobile } from '../hooks/useIsMobile'
import { i18nT } from '../i18n/t'
import { resolveLinkPreviews, providerFor, setServedLinkPreviews, type ResolvedLinkPreview } from './linkPreviewRegistry'
import { withoutQuery } from '../appFrame/hosts'
import { currentTheme } from '../appFrame/sandboxFrame'
import { FrameHost, mintFrame, READY_TIMEOUT_MS, type FailureCause, type FrameHostOptions, type PreviewFrame, type ShowScope } from './linkPreviewFrames'
import { resolveTextPreview, setLinkPreviewTextPatterns, setTextPatternsOff, whenTextPatternsAnswered } from './textPatterns'
import { readMessageRef, type PreviewLink, type ShowTrigger } from './linkPreviewProtocol'
import { sendAppNav, sendLinkPreviewNav, setClickOpenProbe, setShowCardHandler, type ShowCardAsk, type ShowCardOutcome } from './linkPreviewNav'
import { findStepLabel, runStep, wholeInView } from './linkPreviewStep'
import { blockSpot, deskScreen } from './linkPreviewBlock'
import { isTrustedEvent } from '../components/trustedClick'
import { answersPage } from './answering/answersPage'
import { currentAnsweringMode } from './answering/answeringLayer'
import AnsweringBar from './answering/AnsweringBar'
import AnswerMarks from './answering/AnswerMarks'

const HOVER_DELAY_MS = 300
/** The scope attribute's session key is `dashboard:<slot>` (`MarkdownRenderer`). */
const SESSION_PREFIX = 'dashboard:'
/** A provider whose frame failed to load or activate is tried again on a hover this long after. */
export const RETRY_AFTER_MS = 30_000
/** The failure card's height, for placing it above the link when it does not fit below. */
const FAILED_CARD_HEIGHT = 96
/** The failure card sits a few pixels from its link: leaving one for the other
 *  crosses that gap, so the card closes only this long after the pointer left both. */
export const LEAVE_GRACE_MS = 300
/** Set on `<html>` while the layer listens for hovers with at least one provider:
 *  the app list has resolved and the pointer listeners are attached. */
export const LISTENING_ATTR = 'data-link-preview-listening'

/** What the failure card says, by cause. */
const FAILED_LINE: Record<FailureCause, string> = {
  timeout: 'components.linkPreview.failed_timeout',
  app: 'components.linkPreview.failed_app',
  unavailable: 'components.linkPreview.failed_unavailable',
}

interface FailedNotice {
  /** The provider key, or '' when the app list itself could not be read. */
  key: string
  cause: FailureCause
  left: number
  top: number
  width: number
  retrying: boolean
}

type Timer = { current: number | undefined }
function cancelGraceOf(t: Timer): void {
  window.clearTimeout(t.current)
  t.current = undefined
}
function closeAfterGraceOf(t: Timer, close: () => void): void {
  cancelGraceOf(t)
  t.current = window.setTimeout(() => { t.current = undefined; close() }, LEAVE_GRACE_MS)
}

/** Where the failure card goes for the element `el`: where the app's card would. */
function spotFor(el: HTMLElement): { left: number; top: number; width: number } {
  const r = el.getBoundingClientRect()
  return FrameHost.cardSpot({ left: r.left, top: r.top, width: r.width, height: r.height }, FAILED_CARD_HEIGHT)
}

// The URL a provider is shown by default (`fullUrl` opts out); shared with every
// point that hands an app a link.
export { withoutQuery } from '../appFrame/hosts'

function selectProviders(d: unknown): ResolvedLinkPreview[] {
  const apps = Array.isArray(d) ? d : (d as { apps?: unknown[] })?.apps
  return resolveLinkPreviews((apps as never[]) || [])
}
const NONE: ResolvedLinkPreview[] = []

/** Overridable in tests: how a frame's URL and capability are minted. */
let mintForFrames: FrameHostOptions['mint'] = mintFrame
export function setLinkPreviewMintForTest(mint?: FrameHostOptions['mint']): void {
  mintForFrames = mint ?? mintFrame
}

export default function LinkPreviewLayer() {
  const { data, isError, refetch } = useQuery({
    queryKey: ['apps'],
    queryFn: () => (typeof api?.listApps === 'function' ? api.listApps() : []),
    select: selectProviders,
  })
  const providers = data ?? NONE
  const providersRef = useRef(providers)
  providersRef.current = providers
  // The phone form, read at each show by a `block: 'desk'` provider's choice (`deskScreen`).
  const phoneForm = useIsMobile()
  const phoneFormRef = useRef(phoneForm)
  phoneFormRef.current = phoneForm
  // In an effect, not render: a change notifies every rendered message, and
  // notifying other components during this one's render is a React error.
  useEffect(() => { setLinkPreviewTextPatterns(providers) }, [providers])
  // What this layer will open a card for, so a link's own hover bubble can step
  // aside; nothing once the layer is gone, since no card opens then.
  useEffect(() => {
    setServedLinkPreviews(providers)
    return () => setServedLinkPreviews(NONE)
  }, [providers])
  // key -> when its frame last failed, and why
  const failedAt = useRef(new Map<string, { at: number; cause: FailureCause }>())
  // The hover whose card could not be shown: the frame failed to load or the
  // module threw. Drawn as a card where the app's card would be, until the
  // pointer leaves the link and the card, or the card is closed.
  const [notice, setNotice] = useState<FailedNotice | null>(null)
  const cardRef = useRef<HTMLDivElement | null>(null)
  const noticeRef = useRef(notice)
  noticeRef.current = notice
  // A pending close of the failure card: the pointer left its link or the card.
  const graceRef = useRef<number | undefined>(undefined)
  // Set by the hover effect: the pointer left the failure card for somewhere
  // other than its link, which ends the hover like leaving the link does.
  const leaveCardRef = useRef<(to: EventTarget | null) => void>(() => setNotice(null))
  // Set by the hover effect: the card's ✕ or a successful Retry ends the hover
  // the card belongs to, so a pending show is dropped and the app is told `leave`.
  const closeCardRef = useRef<() => void>(() => setNotice(null))
  // The live frames, for the link bridge: a card's links open through it.
  const [frameRefs, setFrameRefs] = useState<RefObject<HTMLIFrameElement | null>[]>([])
  const hostRef = useRef<FrameHost | null>(null)
  // What Crew draws under a card is kept free there when the card is placed.
  const reserveBelow = useCallback((frame: PreviewFrame, px: number) => hostRef.current?.setBelow(frame, px), [])
  const hideAllRef = useRef<(reason: string) => void>(() => {})
  // Set by the hover effect: a card closed itself.
  const closedRef = useRef<(key: string) => void>(() => {})
  // The hover in progress and its provider: a frame's failure is shown only under
  // its own hover, and nothing is shown once the user has left it.
  const anchorRef = useRef<{ el: HTMLElement; key: string; appName: string; link: PreviewLink; scope: ShowScope } | null>(null)

  const chip = useFrameLinkBridge(frameRefs)
  // The answering mode a pinned card may start (`answering/answeringMode.ts`).
  const [answering] = useState(() => currentAnsweringMode(() => providersRef.current))
  useEffect(() => answering.start(), [answering])

  useEffect(() => {
    const host = new FrameHost({
      mint: (app, frameId, providerId) => mintForFrames(app, frameId, providerId),
      theme: currentTheme,
      onFailed: (frame, why, cause) => {
        // eslint-disable-next-line no-console -- an app's link preview failing to load is otherwise silent
        console.error(`[link-preview] ${frame.key} failed to load: ${why}`)
        failedAt.current.set(frame.key, { at: Date.now(), cause })
        const a = anchorRef.current
        if (a && a.key === frame.key && a.el.isConnected) {
          setNotice({ key: frame.key, cause, ...spotFor(a.el), retrying: false })
        }
      },
      onTextPatternsOff: (app, ids) => setTextPatternsOff(app, ids),
      // Escape in a card leaves its answering mode first, like Escape on the page.
      onEscape: () => { if (!answering.escape()) hideAllRef.current('escape') },
      onClosed: (key) => closedRef.current(key),
      onFramesChanged: (els) => setFrameRefs(els.map((el) => ({ current: el }))),
      // A card's asks reach only the chat its show sat in (`scope.slot`); the chat
      // page acts only when that chat is the one on screen.
      onOpen: (appName, target, payload, scope) =>
        scope.slot ? sendAppNav({ kind: 'open', slot: scope.slot, appName, target, payload, via: 'link' }) : 'not_on_screen',
      // The chat scrolls away under the card, so a card that is not pinned goes.
      onJump: (_appName, target, scope) => {
        if (scope.slot && sendLinkPreviewNav({ kind: 'jump', slot: scope.slot, target, from: scope.origin })) hideAllRef.current('scroll')
      },
      // A pinned card's step to another of its labels: the jump, then the label
      // centred, and the card shown again beside it (`linkPreviewStep.ts`).
      onStep: (key, ask, hooks) => runStep({ key, ...ask }, hooks),
      // A card's answering-mode messages; none of them sends (`answeringMode.ts`).
      onAnswering: (frame, msg, gate, reply) => answering.onFrameMessage(frame, msg, gate, reply),
      onCardGone: (frame, keepLine) => answering.cardGone(frame, keepLine),
      // A step or jump of the card whose answering mode is on, right after Crew
      // relayed the person's Enter, declared key or button to it: one move a press.
      relayedPress: (frame) => answering.takePress(frame),
    })
    hostRef.current = host
    // A popover a press on a label would close waits while that click may still open it.
    const unprobe = setClickOpenProbe(() => host.clickOpenEnd())
    const themeWatch = new MutationObserver(() => host.setTheme(currentTheme()))
    themeWatch.observe(document.documentElement, { attributes: true, attributeFilter: ['class', 'data-theme'] })
    return () => {
      unprobe()
      themeWatch.disconnect()
      host.disposeAll()
      hostRef.current = null
    }
  }, [answering])

  // Dispose the frames of providers whose app went away (disabled / uninstalled),
  // and of those whose app was updated: a frame keeps the module it loaded, so the
  // next hover must get a fresh one that loads the current entry.
  const revisionsRef = useRef(new Map<string, string>())
  useEffect(() => {
    const host = hostRef.current
    if (!host) return
    const live = new Map(providers.map((p) => [p.key, p.revision]))
    const seen = revisionsRef.current
    for (const f of host.frames()) {
      const revision = live.get(f.key)
      if (revision === undefined || (seen.has(f.key) && seen.get(f.key) !== revision)) host.disposeKey(f.key)
    }
    revisionsRef.current = live
  }, [providers])

  useEffect(() => {
    if (!providers.length) return
    const host = hostRef.current
    if (!host) return
    const doc = document
    let current: { a: HTMLElement; key: string } | null = null
    let timer: number | undefined
    // The link the latest card belongs to and where it was when the hover began.
    // Kept after the pointer moves on into the card: a scroll only dismisses the
    // card when it moved this link.
    let watched: { el: HTMLElement; key: string; left: number; top: number } | null = null
    const watch = (el: HTMLElement, key: string) => {
      const r = el.getBoundingClientRect()
      watched = { el, key, left: r.left, top: r.top }
    }
    // True from a hover until its delay runs out: a scroll that moves the link
    // may still cancel that show.
    let pending = false
    // Where the pointer last moved to in this document.
    let pointer = { x: NaN, y: NaN }
    // A scroll moved the hovered link out from under a shown card, and the
    // pointer has not moved since. The pointer-out the browser fires for that
    // scroll is not the user leaving; the next real move outside the link is.
    let kept = false
    // The card on screen was opened by a click or a tap: leaving its link does
    // not end it, so the pointer can reach its buttons. Escape, a click or tap
    // outside it, or another on its link closes it.
    let stuck = false
    // When that click or tap was (`Date.now()`): a card not up by the frame's
    // ready timeout after it is no longer on its way.
    let clickedAt = 0
    // That clicked card is still up, or still loading. Pinned (it left the hover),
    // it no longer holds hover back, and a click on its link shows it anew; one
    // the app closed is let go by `onClosed`.
    const stuckUp = () => stuck && current !== null && host.hasHoverFrame(current.key)
    // A click on its own link closes it, unless it is an overlay drawing nothing
    // (the app closed its window): that click shows it again.
    const stuckDrawn = () => stuckUp() && current !== null && !host.drawsNoRegions(current.key)

    // Which chat and message the text in `scope` is in: told to an app the owner
    // approved for it, and always the bound of what any card may ask of the chat.
    const whereOf = (scope: HTMLElement) => {
      const session = scope.getAttribute('data-link-preview-session') || undefined
      return {
        session,
        slot: session?.startsWith(SESSION_PREFIX) ? session.slice(SESSION_PREFIX.length) || undefined : undefined,
        message: readMessageRef(scope.getAttribute('data-link-preview-ts'), scope.getAttribute('data-link-preview-mid')) ?? undefined,
      }
    }
    // A plain-text match, read from the span itself (a click on it, or a show a
    // session control asked for): the owner is re-derived from the span's own
    // text, and the provider gets that text and nothing else.
    const textHit = (sp: HTMLElement, scope: HTMLElement) => {
      const text = sp.textContent ?? ''
      const hit = resolveTextPreview(text)
      const p = hit ? providersRef.current.find((x) => x.key === hit.owner) : undefined
      return p ? { a: sp, url: undefined as string | undefined, text: text as string | undefined, p, ...whereOf(scope) } : null
    }
    const linkOf = (e: Event) => {
      const path = e.composedPath()
      // Chat messages only: a link elsewhere in the dashboard (Connections, an
      // OAuth approval, Settings) never reaches an app.
      const scope = path.find((n): n is HTMLElement => n instanceof HTMLElement && n.hasAttribute('data-link-preview-scope'))
      if (!scope) return null
      // composedPath, so a link inside an open shadow root (a rendered widget)
      // is seen, not only its retargeted host.
      const el = path.find((n): n is HTMLAnchorElement => n instanceof HTMLAnchorElement && Boolean(n.href))
      if (el) {
        const p = providerFor(el.href, providersRef.current)
        return p ? { a: el as HTMLElement, url: (p.fullUrl ? el.href : withoutQuery(el.href)) as string | undefined, text: undefined as string | undefined, p, ...whereOf(scope) } : null
      }
      const sp = path.find((n): n is HTMLElement => n instanceof HTMLElement && n.hasAttribute('data-link-preview-text'))
      return sp ? textHit(sp, scope) : null
    }

    const moved = (e: PointerEvent) => Math.abs(e.clientX - pointer.x) >= 1 || Math.abs(e.clientY - pointer.y) >= 1

    const onOver = (e: PointerEvent) => {
      // A finger has no hover: a tap opens the card instead (`onTap`).
      if (e.pointerType === 'touch' || stuckUp()) return
      if (kept && current) {
        // A link the scroll slid under a still pointer is not a hover. A real
        // move off the kept link is a leave first, so its card gets `leave`.
        if (!moved(e)) return
        if (e.composedPath().includes(current.a)) kept = false
        else endHover()
      }
      const hit = linkOf(e)
      if (!hit) return
      begin(hit, e, HOVER_DELAY_MS, 'hover')
    }
    /** Start showing `hit`'s card after `delay`: a hover's short wait, or none for a
     *  tap or click. `again`: show it even when this span's card is already up, so
     *  a click on a hovered span still reaches the app as a click. `forAct`: the
     *  show a session control asked for on the person's act (`showCard`), with no
     *  pointer event of its own: it runs at once, and is told how its show went. */
    const begin = (hit: NonNullable<ReturnType<typeof linkOf>>, e: MouseEvent | null, delay: number, trigger: ShowTrigger, again = false, forAct?: (o: true | 'load_failed' | 'replaced') => void) => {
      // Back on a link (its own or another): a close pending from leaving goes.
      cancelGraceOf(graceRef)
      if (hit.a === current?.a && !again) return
      // The person's own click or tap on a label is newer than a show a session
      // control asked for that is still on its way.
      if (!forAct && trigger !== 'hover') endByPerson()
      const key = hit.p.key
      const lastFailed = failedAt.current.get(key)
      const approved = Boolean(hit.p.sessionKey && hit.session)
      const link: PreviewLink = {
        ...(hit.url ? { url: hit.url } : { text: hit.text }),
        ...(approved ? { sessionKey: hit.session } : {}),
        ...(approved && hit.message ? { message: hit.message } : {}),
      }
      const scope: ShowScope = { slot: hit.slot, origin: hit.message, messages: approved }
      // A different link ends the earlier hover here, whether or not its own
      // pointerout ended it (the failure card's leave grace defers that): its
      // pending show, a Retry's included, is dropped and its app told `leave`.
      if (current && current.a !== hit.a) host.leave(current.key)
      current = { a: hit.a, key }
      stuck = trigger !== 'hover'
      if (stuck) clickedAt = Date.now()
      anchorRef.current = { el: hit.a, key, appName: hit.p.appName, link, scope }
      kept = false
      // No move seen yet (a link slid under a still pointer): this hover's own
      // spot is the baseline, so a later move still counts.
      if (e && Number.isNaN(pointer.x)) pointer = { x: e.clientX, y: e.clientY }
      watch(hit.a, key)
      window.clearTimeout(timer)
      pending = true
      // A different link: a failure card for an earlier one goes.
      setNotice(null)
      if (lastFailed !== undefined && Date.now() - lastFailed.at < RETRY_AFTER_MS) {
        // A failed frame is not final, but it is not retried on every hover
        // either: the card says why it failed, and its Retry loads it now.
        const failed = () => {
          pending = false
          if (current?.a !== hit.a || !hit.a.isConnected) return
          setNotice({ key, cause: lastFailed.cause, ...spotFor(hit.a), retrying: false })
        }
        if (forAct) { failed(); forAct('load_failed') } else timer = window.setTimeout(failed, delay)
        return
      }
      // A `block` provider's card, in the chat on screen: a click, a tap or an
      // asked show stands it in the chat under its label (`linkPreviewBlock.ts`);
      // a hover only makes that frame, so the click that follows does not wait.
      // `block: 'desk'` asks for that on a desk screen only, decided here at each
      // show; elsewhere the card floats as one with no block does.
      const blocks = hit.p.block === true || (hit.p.block === 'desk' && deskScreen(phoneFormRef.current))
      const spot = blocks && approved && hit.slot && hit.message && hit.url === undefined && answersPage()?.slot === hit.slot
        ? blockSpot(hit.a, hit.slot, hit.message) : null
      if (spot && trigger === 'hover') host.warmBlock(key, hit.p.appName, spot.holder)
      const inChat = spot && trigger !== 'hover' ? host.blockFrame(key, hit.p.appName, spot.holder) : null
      // Create the frame during the delay, so the first card is not late by the load.
      const frame = inChat ?? host.hoverFrame(key, hit.p.appName)
      const a = hit.a
      const modifiers = e ? { alt: e.altKey, shift: e.shiftKey, ctrl: e.ctrlKey, meta: e.metaKey } : undefined
      const fire = () => {
        pending = false
        if (current?.a !== a || !a.isConnected) { forAct?.('replaced'); return }
        host.hideUnpinned('other-provider', key)
        const r = a.getBoundingClientRect()
        // `byAct` only here, and only for the show `showCard` made after it took
        // the person's act on the control: that show's card may enter the
        // answering mode once (`FrameHost.takeEnterGrant`).
        void host.show(frame, link, { left: r.left, top: r.top, width: r.width, height: r.height }, modifiers, { trigger, scope, ...(forAct ? { byAct: true } : {}), ...(inChat && spot ? { nth: spot.target.nth } : {}) }).then((ok) => {
          if (ok) failedAt.current.delete(key)
          forAct?.(ok ? true : frame.state === 'failed' ? 'load_failed' : 'replaced')
        })
      }
      // A show for the person's act runs now, so no later hover's timer can drop
      // it unanswered.
      if (forAct) fire()
      else timer = window.setTimeout(fire, delay)
    }
    // The show a session control asked for (`useSessionControlShowCard`) that is
    // still on its way: one at a time. A newer one, the person's own click or tap
    // on a label, Escape or the page losing focus replaces it.
    let asked: { stop: () => void; done: (o: ShowCardOutcome) => void } | null = null
    // These listeners are gone: an ask still waiting on the worker is answered, not run.
    let closed = false
    // How many times the person ended a show themselves: a click or tap on a
    // label or one that closes a clicked card, Escape, the page losing focus.
    // An ask that waits on the worker is not `asked` yet, so it reads this
    // before the wait and is replaced when it has moved by the answer. A newer
    // ask is not counted: asks that wait together are told oldest first, and
    // the older must not cut the newer.
    let ends = 0
    const endAsked = (o: ShowCardOutcome) => {
      const was = asked
      if (!was) return
      asked = null
      // A show that landed keeps its scroll settling, as a step's does.
      if (o !== true) was.stop()
      was.done(o)
    }
    const endByPerson = () => {
      ends += 1
      endAsked('replaced')
    }
    /** `ask`'s label's provider, when the worker's answers say it is the asking app's. */
    const ownerOf = (ask: ShowCardAsk) => {
      const owner = resolveTextPreview(ask.text)?.owner
      return owner ? providersRef.current.find((x) => x.key === owner && x.appName === ask.appName) : undefined
    }
    /** A session control of `ask.appName` asks for its own app's card at a label
     *  of its chat. Refusals in this order, cheapest first: the person's act is
     *  spent last, so a refused call costs them nothing. Then the label is brought
     *  into view the way a card's step brings it (`runStep`), and shown through
     *  the click's own path (`begin`). */
    const showKnown = (ask: ShowCardAsk) => {
      // Another app's label and no app's label read the same as a label that is
      // not there, so a call learns nothing about another app's labels.
      const p = ownerOf(ask)
      if (!p) { ask.done('not_found'); return }
      // The same test as `begin`'s `approved`: the owner approved the chat for it.
      if (!p.sessionKey) { ask.done('not_granted'); return }
      if (!ask.slot || answersPage()?.slot !== ask.slot) { ask.done('not_on_screen'); return }
      if (host.stepOpen() || answering.state?.slot === ask.slot) { ask.done('busy'); return }
      if (!ask.takeAct()) { ask.done('no_click'); return }
      endAsked('replaced')
      const step = { key: p.key, slot: ask.slot, target: ask.target, text: ask.text }
      const mine = { stop: () => {}, done: ask.done }
      asked = mine
      const finish = (o: ShowCardOutcome) => { if (asked === mine) endAsked(o) }
      let landed = false
      const stop = runStep(step, {
        land: () => {
          // Later calls only say where the label is while the scroll settles; a
          // clicked card is kept through that by `onScroll`.
          if (landed) return
          landed = true
          const span = findStepLabel(step)
          const scope = span?.closest<HTMLElement>('[data-link-preview-scope]')
          const hit = span && scope ? textHit(span, scope) : null
          if (!hit) { finish('not_found'); return }
          begin(hit, null, 0, 'click', true, finish)
        },
        done: (r) => {
          if (r !== true) finish(r === 'not_found' || r === 'load_failed' || r === 'not_on_screen' ? r : 'replaced')
        },
      })
      // Already answered here when the label was in view or the chat refused at once.
      if (asked === mine) mine.stop = stop
    }
    /** The handler for that ask. A label out of view may be in no drawn message
     *  (older history, a row the list does not hold), so nothing has asked the
     *  worker whose it is: ask it first, then test the refusals. Only for an app
     *  that has text patterns, and never for a label known as its own. */
    const showCard = (ask: ShowCardAsk) => {
      if (ownerOf(ask) || !providersRef.current.some((x) => x.appName === ask.appName && x.textPatterns.length > 0)) { showKnown(ask); return }
      // The wait is part of the ask's way: the person's own end during it
      // replaces the ask before it takes the act, jumps or shows.
      const at = ends
      whenTextPatternsAnswered(ask.text, () => {
        if (closed || ends !== at) ask.done('replaced')
        else showKnown(ask)
      })
    }
    // Touch: a tap on a matched span opens its card now, and the card stays until
    // the next tap (on it again, or anywhere else in this document). A link keeps
    // its own tap, which follows it. A drag that scrolls ends in `pointercancel`,
    // never here. The person's own tap only: an app's box runs in this document
    // and could hand a label a tap of its own making, for a click grant no
    // person made.
    const onTap = (e: PointerEvent) => {
      if (e.pointerType !== 'touch' || !isTrustedEvent(e)) return
      // The failure card is this document's: its Retry is a tap on the card.
      if (e.target instanceof Node && cardRef.current?.contains(e.target)) return
      const hit = linkOf(e)
      // Its own span's card is shown anew when it is no longer up (closed by the
      // app, pinned away).
      if (hit && hit.url === undefined && (hit.a !== current?.a || !stuckDrawn())) { begin(hit, e, 0, 'tap', true); return }
      if (current) closeStuck()
    }
    // Mouse: a click on a matched span opens its card now, without the hover
    // wait; hover itself is unchanged. A link keeps its own click. A drag that
    // selected text across the span is a selection, not a click on it. A touch
    // tap's own click is `onTap`'s.
    let downType = ''
    const onDown = (e: PointerEvent) => { downType = e.pointerType }
    const onClick = (e: MouseEvent) => {
      // The person's own click only, as for a tap: a scripted click on a label
      // would walk past every refusal of `showCard`.
      if (!isTrustedEvent(e)) return
      // The second click of a double-click (selecting the label) neither closes
      // the card the first opened nor opens it again.
      if (downType === 'touch' || e.button !== 0 || e.detail > 1) return
      if (e.target instanceof Node && cardRef.current?.contains(e.target)) return
      const hit = linkOf(e)
      // A click on a clicked card's link again, or anywhere outside the card (a
      // click inside its frame never reaches this document), closes it. A card
      // that is not up (pinned away, an overlay drawing nothing) is shown again instead.
      if (stuck && current) {
        const again = e.composedPath().includes(current.a)
        if (!again || stuckDrawn()) {
          closeStuck()
          if (again) return
        }
      }
      if (e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return
      if (!hit || hit.url !== undefined) return
      const sel = window.getSelection?.()
      if (sel && !sel.isCollapsed && sel.containsNode(hit.a, true)) return
      begin(hit, e, 0, 'click', true)
    }
    const endHover = () => {
      setNotice(null)
      window.clearTimeout(timer)
      pending = false
      kept = false
      stuck = false
      if (!current) return
      const key = current.key
      current = null
      anchorRef.current = null
      host.leave(key)
    }
    const onOut = (e: PointerEvent) => {
      if (e.pointerType === 'touch' || !current || kept || stuck) return
      const to = e.relatedTarget instanceof Element ? e.relatedTarget.closest('a[href], [data-link-preview-text]') : null
      if (to === current.a) return
      // Into the failure card: the hover goes on, so its Retry can be pressed.
      if (e.relatedTarget instanceof Node && cardRef.current?.contains(e.relatedTarget)) return
      if (!e.composedPath().includes(current.a)) return
      // A failure card is showing: the pointer may be crossing the gap to it.
      if (noticeRef.current) closeAfterGraceOf(graceRef, endHover)
      else endHover()
    }
    leaveCardRef.current = (to) => {
      if (stuck || (current && to instanceof Node && current.a.contains(to))) return
      closeAfterGraceOf(graceRef, endHover)
    }
    closeCardRef.current = () => {
      cancelGraceOf(graceRef)
      endHover()
    }
    // A move inside a card's frame never reaches this document, so a move seen
    // here is outside every card.
    const onMove = (e: PointerEvent) => {
      if (e.pointerType === 'touch') return
      // While a card is kept, the baseline stays where the pointer was when the
      // scroll kept it, so many tiny moves still add up to a real one.
      if (kept && current && !moved(e)) return
      pointer = { x: e.clientX, y: e.clientY }
      if (!kept || !current || stuck) return
      if (e.composedPath().includes(current.a)) { kept = false; return }
      endHover()
      // The pointer may be resting on a link whose hover was skipped above.
      onOver(e)
    }
    const hideAll = (reason: string) => {
      // A block scrolls with its chat: a scroll neither closes it nor ends its click.
      if (reason === 'scroll' && stuck && current && host.holdsBlock(current.key)) { host.hideUnpinned('scroll', current.key); return }
      // Not a scroll: the asked show's own jump scrolls the chat.
      if (reason !== 'scroll') endByPerson()
      setNotice(null)
      window.clearTimeout(timer)
      pending = false
      kept = false
      stuck = false
      current = null
      anchorRef.current = null
      watched = null
      host.hideUnpinned(reason)
    }
    hideAllRef.current = hideAll
    // A clicked card the app closed itself is over: the next click on its span
    // opens it again, and other links hover again.
    closedRef.current = (key) => {
      if (!stuck || current?.key !== key) return
      window.clearTimeout(timer)
      pending = false
      kept = false
      stuck = false
      current = null
      anchorRef.current = null
    }
    // A clicked or tapped card closed by a click or tap: the app hears `leave`
    // as for any card, then the dashboard hides it, so it closes whatever the
    // app does with `leave`.
    const closeStuck = () => {
      endHover()
      hideAll('click')
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key === 'Escape') { hideAll('escape'); return }
      // A card's own shortcuts (pin, copy): only a plain key, only while the
      // dashboard is not taking text, and only to a card that is showing.
      if (e.ctrlKey || e.metaKey || e.altKey || e.isComposing || e.key.length !== 1) return
      // Shadow-aware: the code editor's editable node sits inside a shadow root,
      // where `document.activeElement` only reports its host.
      if (isEditableTarget(e) || activeElementIsEditable()) return
      host.forwardKey(e)
    }
    // Scrolling inside a card happens in its frame and never reaches this window.
    // A scroll that leaves the link where it was (the sidebar, a transcript
    // settling after load) leaves its card. A scroll that moves the link (the
    // chat, or a streaming reply pulling it along) cancels a hover's show still
    // on its way (in its delay, or its frame loading), but a card already shown
    // stays where it is: it closes when the pointer moves off, through the usual
    // leave. A click's or tap's card is kept from the click on: it has no delay,
    // and its frame's load is not one. Until it is up, that holds only in card
    // mode and only for the frame's ready timeout from the click: an overlay is
    // told the scroll, and a click no card came for ends, so hover works again.
    // A clicked card kept on its way opens beside its link where the link is
    // now; with its link out of view it would stand over other text, so that
    // click ends as a scroll would.
    // Only the latest hover's link is known, so a card from an earlier hover
    // (pinned, then unpinned) still goes on any scroll; the latest click's card
    // the app pinned for the answering mode is that click's card again once
    // unpinned (`linkPreviewFrames.ts`, `pin`).
    // shortcut: a scroll that moves the link while a floating clicked card is
    // pinned away still ends the click, so once unpinned that card goes on the
    // next scroll; keep the click there too (`stuck`) if a mode is used
    // mid-stream. A pinned block keeps its click through a scroll (`hideAll`).
    const onScroll = () => {
      if (watched && watched.el.isConnected && !host.hasUnpinnedDetached()) {
        const r = watched.el.getBoundingClientRect()
        if (Math.abs(r.left - watched.left) < 1 && Math.abs(r.top - watched.top) < 1) return
        const shown = host.isShown(watched.key)
        const coming = !shown && !host.isOverlay(watched.key) && Date.now() - clickedAt < READY_TIMEOUT_MS
        if ((stuckUp() && (shown || (coming && wholeInView(watched.el)))) || (!pending && shown)) {
          if (coming) {
            host.moveAnchor(watched.key, { left: r.left, top: r.top, width: r.width, height: r.height })
            // Its new place: a later scroll that leaves it there is not a move.
            watched = { ...watched, left: r.left, top: r.top }
          }
          // The pointer is still where the link was: what the browser reports
          // for this scroll is not the user leaving.
          if (current?.a === watched.el) kept = true
          // Every other card still hears the scroll; only this one stays.
          host.hideUnpinned('scroll', watched.key)
          return
        }
      }
      hideAll('scroll')
    }
    // Focus moving into a card's frame blurs this window too; that is the user
    // using the card, not leaving the page.
    const onBlur = () => {
      window.setTimeout(() => { if (!host.isFrame(document.activeElement)) hideAll('blur') }, 0)
    }

    doc.addEventListener('pointerover', onOver, true)
    doc.addEventListener('pointerout', onOut, true)
    doc.addEventListener('pointermove', onMove, true)
    doc.addEventListener('pointerup', onTap, true)
    doc.addEventListener('pointerdown', onDown, true)
    doc.addEventListener('click', onClick, true)
    doc.addEventListener('keydown', onKey)
    window.addEventListener('scroll', onScroll, true)
    window.addEventListener('blur', onBlur)
    // A hover is a pointerover, which fires once as the pointer enters a link; a
    // pointer already resting on one when these listeners attach is not seen.
    // The document says when the layer is listening, so a hover can wait for it.
    doc.documentElement.setAttribute(LISTENING_ATTR, '')
    const unshow = setShowCardHandler(showCard)
    return () => {
      closed = true
      unshow()
      endAsked('replaced')
      doc.documentElement.removeAttribute(LISTENING_ATTR)
      window.clearTimeout(timer)
      cancelGraceOf(graceRef)
      // A card shown through these listeners must not outlive them. Nor may a
      // failure card or its Retry: the hover's link payload was built from the
      // provider list being replaced, so a Retry must not send it again.
      host.hideUnpinned('disabled')
      anchorRef.current = null
      setNotice(null)
      hideAllRef.current = () => {}
      closedRef.current = () => {}
      leaveCardRef.current = () => setNotice(null)
      closeCardRef.current = () => setNotice(null)
      doc.removeEventListener('pointerover', onOver, true)
      doc.removeEventListener('pointerout', onOut, true)
      doc.removeEventListener('pointermove', onMove, true)
      doc.removeEventListener('pointerup', onTap, true)
      doc.removeEventListener('pointerdown', onDown, true)
      doc.removeEventListener('click', onClick, true)
      doc.removeEventListener('keydown', onKey)
      window.removeEventListener('scroll', onScroll, true)
      window.removeEventListener('blur', onBlur)
    }
  }, [providers, answering])

  // The app list could not be read, so no provider is known. A hover on a chat
  // link says so, and asks for the list again (at most every RETRY_AFTER_MS).
  useEffect(() => {
    if (!isError || providers.length) return
    let timer: number | undefined
    let over: Element | null = null
    let askedAt = 0
    const onOver = (e: PointerEvent) => {
      const path = e.composedPath()
      if (!path.some((n) => n instanceof HTMLElement && n.hasAttribute('data-link-preview-scope'))) return
      const a = path.find((n): n is HTMLAnchorElement => n instanceof HTMLAnchorElement && n.protocol === 'https:')
      if (!a) return
      cancelGraceOf(graceRef)
      if (a === over) return
      over = a
      window.clearTimeout(timer)
      timer = window.setTimeout(() => {
        if (over !== a || !a.isConnected) return
        setNotice({ key: '', cause: 'unavailable', ...spotFor(a), retrying: false })
        if (Date.now() - askedAt >= RETRY_AFTER_MS) { askedAt = Date.now(); void refetch() }
      }, HOVER_DELAY_MS)
    }
    const leave = () => {
      over = null
      window.clearTimeout(timer)
      setNotice(null)
    }
    const onOut = (e: PointerEvent) => {
      if (!over || !e.composedPath().includes(over)) return
      if (e.relatedTarget instanceof Node && over.contains(e.relatedTarget)) return
      if (e.relatedTarget instanceof Node && cardRef.current?.contains(e.relatedTarget)) return
      if (noticeRef.current) closeAfterGraceOf(graceRef, leave)
      else leave()
    }
    leaveCardRef.current = (to) => {
      if (over && to instanceof Node && over.contains(to)) return
      closeAfterGraceOf(graceRef, leave)
    }
    closeCardRef.current = () => {
      cancelGraceOf(graceRef)
      leave()
    }
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape') return
      over = null
      window.clearTimeout(timer)
      setNotice(null)
    }
    document.addEventListener('pointerover', onOver, true)
    document.addEventListener('pointerout', onOut, true)
    document.addEventListener('keydown', onKey)
    return () => {
      window.clearTimeout(timer)
      document.removeEventListener('pointerover', onOver, true)
      document.removeEventListener('pointerout', onOut, true)
      document.removeEventListener('keydown', onKey)
      cancelGraceOf(graceRef)
      leaveCardRef.current = () => setNotice(null)
      closeCardRef.current = () => setNotice(null)
    }
  }, [isError, providers.length, refetch])

  // Retry: dispose the provider's failed frame and load it again for this link.
  // The card stays (its button busy) until the new frame shows a card or fails.
  const retry = () => {
    const n = notice
    if (!n || n.retrying) return
    if (n.key === '') {
      setNotice({ ...n, retrying: true })
      void refetch().then((r) => {
        setNotice((cur) => (cur && cur.key === '' ? (r.isError ? { ...cur, retrying: false } : null) : cur))
      })
      return
    }
    const host = hostRef.current
    const a = anchorRef.current
    if (!host || !a || a.key !== n.key || !a.el.isConnected) { setNotice(null); return }
    failedAt.current.delete(n.key)
    setNotice({ ...n, retrying: true })
    host.hideUnpinned('other-provider', n.key)
    const frame = host.retryFrame(n.key, a.appName)
    const r = a.el.getBoundingClientRect()
    void host.show(frame, a.link, { left: r.left, top: r.top, width: r.width, height: r.height }, undefined, { scope: a.scope }).then((ok) => {
      if (!ok) {
        // Dropped (a newer hover, a provider refresh): Retry can be pressed again.
        setNotice((cur) => (cur?.key === n.key && cur.retrying ? { ...cur, retrying: false } : cur))
        return
      }
      failedAt.current.delete(n.key)
      // The app's card now stands where this one was: end the hover as if the
      // pointer had moved from the link into it, so the app is told `leave`.
      // Only this Retry's own hover: a newer one (even on the same provider) is left alone.
      if (anchorRef.current === a) closeCardRef.current()
      else setNotice((cur) => (cur?.key === n.key ? null : cur))
    })
  }

  return (
    <>
      {chip}
      <AnsweringBar mode={answering} reserve={reserveBelow} />
      <AnswerMarks />
      {notice ? (
        <div
          ref={cardRef}
          role="group"
          aria-label={i18nT('components.linkPreview.load_failed')}
          data-testid="link-preview-failed"
          data-cause={notice.cause}
          className="fixed z-[2147482000] flex flex-col gap-2 rounded-lg border border-border bg-bg-elevated p-3 text-text shadow-lg"
          style={{ left: notice.left, top: notice.top, width: notice.width }}
          onPointerEnter={() => cancelGraceOf(graceRef)}
          onPointerLeave={(e) => leaveCardRef.current(e.relatedTarget)}
        >
          {/* No hand-off: the chat composer's unsent draft sits beside this card, and the hand-off navigates away from it. */}
          <ErrorNotice variant="inline" className="w-full" messageClassName="flex-1" message={i18nT(FAILED_LINE[notice.cause])} onDismiss={() => closeCardRef.current()} />
          <div className="flex justify-end">
            <Btn onClick={retry} disabled={notice.retrying} aria-busy={notice.retrying} data-testid="link-preview-retry">
              <RotateCw className="lucide-inline" aria-hidden="true" />
              {i18nT('components.linkPreview.retry')}
            </Btn>
          </div>
        </div>
      ) : null}
    </>
  )
}

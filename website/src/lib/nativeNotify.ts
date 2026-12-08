/**
 * Native (OS) notification posting that works from an embedded instance pane.
 *
 * An instance pane is the full dashboard SPA inside a cross-origin <iframe>
 * (`InstancesViewport.srcFor`). In that frame `Notification.permission` reads
 * `'denied'`: the desktop's permission handler grants `notifications` to the
 * main frame only (`website/electron/permission-handler.js`,
 * MAIN_FRAME_ONLY_PERMISSIONS), and a browser tab denies it to a cross-origin
 * iframe on its own. So a page-context `new Notification(...)` in a pane is a
 * silent no-op, and a remote crew's approvals and finished turns never reach
 * the OS banner.
 *
 * The frame that DOES hold the grant is the parent. This module relays the note
 * there instead of widening the permission: an embedded pane posts an
 * `mc-native-notify` envelope to `window.parent`, and the parent
 * (`InstancesViewport` onMessage) validates the sender's origin against its
 * currently-warm tunnel ports (`resolveTunnelOrigin`) before constructing the
 * `Notification` itself. The pane keeps every one of its own guards (mute rule,
 * `document.hidden`, `silent`) -- only a note the pane would have shown is
 * relayed. The parent is the gate, and it adds one rule of its own: its own
 * sound settings (`soundMayPlay`) can make the banner silent, never louder.
 *
 * Two call sites: `hooks/useNativeNotification.ts` (bell notes, which is also
 * how an approval reaches the OS) and `hooks/websocket/turnCompletion.ts`
 * (chat finished).
 */
import { isEmbeddedPane } from './embedded'
import { parseLoopbackOriginPort } from './tunnelOrigin'
import { appPathname } from './basePath'
import { isElectron } from './electron'
import { loadSoundSettings, soundMayPlay } from '../hooks/useNotificationSound'

export const NATIVE_NOTIFY_TYPE = 'mc-native-notify'
export const NATIVE_NOTIFY_VERSION = 1

/** Bounds on the relayed strings; a banner never needs more. */
export const NATIVE_NOTIFY_MAX_TITLE = 200
export const NATIVE_NOTIFY_MAX_BODY = 1000
export const NATIVE_NOTIFY_MAX_TAG = 200

export interface NativeNotifyOptions {
  body?: string
  tag?: string
  /** OS sound. Defaults to true: WebAudio is the single source of sound.
   *  False asks for the OS sound, which plays only while `soundMayPlay`. */
  silent?: boolean
  /** Pane-local URL; not relayed (the parent shows its own app icon). */
  icon?: string
  /**
   * Click payload. `url` is the note's deep link, read by the service worker's
   * `notificationclick`, so a banner that replaces a same-tag push banner keeps
   * the push banner's destination. Not relayed.
   */
  data?: { url?: string }
  /**
   * Runs when the user clicks a banner the page itself constructed (the desktop
   * app, or a browser with no service worker). A banner the service worker
   * shows is clicked in `sw.js` `notificationclick` instead. Not relayed.
   */
  onClick?: () => void
}

/**
 * The constructor banners this page raised, the newest per tag, so an answered
 * ask can close its chat's banner: `getNotifications()` lists only what a
 * service worker showed, and the desktop app shows through the constructor.
 * A later banner with the same tag replaced the earlier one on screen, so only
 * the newest is kept. Bounded: the oldest is dropped past the cap.
 */
const KEPT_BANNERS_MAX = 64
const keptBanners = new Map<string, Notification>()

function keepBanner(tag: string | undefined, n: Notification): void {
  if (!tag) return
  keptBanners.delete(tag)
  keptBanners.set(tag, n)
  while (keptBanners.size > KEPT_BANNERS_MAX) {
    const oldest = keptBanners.keys().next().value
    if (oldest === undefined) break
    keptBanners.delete(oldest)
  }
}

function closeKept(tag: string): void {
  const kept = keptBanners.get(tag)
  if (!kept) return
  keptBanners.delete(tag)
  try {
    kept.close()
  } catch {
    /* already gone */
  }
}

/**
 * The service-worker shows this page asked for, by tag: the order number of the
 * last one, and its landing, which settles once the banner is shown or fell back
 * to the constructor (within the 2 s `ready` timeout). A close waits for the show
 * asked before it, so a banner whose show had not landed yet closes too, and it
 * closes nothing once a show for the tag is asked after it: that banner is a
 * newer note's, and its tag replaced the old one on screen. Bounded like
 * `keptBanners`.
 */
let swShowsAsked = 0
const swShows = new Map<string, { seq: number; landed: Promise<unknown> }>()

function noteSwShow(tag: string | undefined, landed: Promise<unknown>): void {
  if (!tag) return
  swShows.delete(tag)
  swShows.set(tag, { seq: ++swShowsAsked, landed })
  while (swShows.size > KEPT_BANNERS_MAX) {
    const oldest = swShows.keys().next().value
    if (oldest === undefined) break
    swShows.delete(oldest)
  }
}

/**
 * Close this device's OS banners for `tags`: the constructor banners this page
 * kept, and in a browser the ones its service worker registration lists, a
 * Web Push banner left from before the page opened among them. Never throws
 * and never waits on `serviceWorker.ready` (which never settles with no
 * registration), only on a show this page asked for before it (see `swShows`).
 * A banner shown for a show asked after the close is never closed. An embedded
 * pane raised its banners through its parent, under the parent's own tag, so it
 * closes nothing.
 */
export function closeNativeNotifications(tags: readonly string[]): void {
  const wanted = new Set(tags.filter((t) => typeof t === 'string' && t))
  if (wanted.size === 0 || isEmbeddedPane()) return
  for (const tag of wanted) closeKept(tag)
  if (isElectron || typeof navigator === 'undefined' || !('serviceWorker' in navigator)) return
  const sw = navigator.serviceWorker as ServiceWorkerContainer | undefined
  if (!sw || typeof sw.getRegistration !== 'function') return
  for (const tag of wanted) {
    const asked = swShows.get(tag)
    const seq = asked?.seq ?? 0
    const newer = () => (swShows.get(tag)?.seq ?? 0) > seq
    Promise.resolve(asked?.landed)
      .then((): Notification[] | Promise<Notification[]> => {
        if (newer()) return []
        // A show that fell back to the constructor kept its banner meanwhile.
        closeKept(tag)
        return sw.getRegistration()
          .then((reg) => (reg && typeof reg.getNotifications === 'function' ? reg.getNotifications({ tag }) : []))
      })
      .then((shown) => {
        if (newer()) return
        for (const n of shown) if (n.tag === tag) n.close()
      })
      .catch(() => { /* a closed banner is best effort */ })
  }
}

/** Wire shape a pane posts to its parent. */
export interface NativeNotifyEnvelope {
  type: typeof NATIVE_NOTIFY_TYPE
  v: typeof NATIVE_NOTIFY_VERSION
  title: string
  body: string
  tag: string
  silent: boolean
}

/**
 * The exact origin to relay to, or null when this frame must not relay.
 *
 * A note body is user content (an approval's tool name, a bell note's text),
 * so the relay is narrower than "any iframe": the embedding page must be a
 * loopback http origin -- the only shape an Instances hub parent can have
 * (`InstancesViewport.srcFor` loads panes from the hub's own loopback host, and
 * `tunnelOrigin.ts` is the parent-side mirror of this rule) -- and this frame
 * must be the full dashboard, not a `/embed/*` document, which the operator may
 * have authorised a different host to DISPLAY (`frame-ancestors`) but not to
 * receive notifications from. An iframe's `document.referrer` is its embedding
 * page's origin under the dashboard's `strict-origin-when-cross-origin` policy;
 * when the browser withholds it there is no target and nothing is sent. Never
 * `'*'`.
 */
export function relayTargetOrigin(): string | null {
  if (!isEmbeddedPane()) return null
  try {
    if (appPathname().startsWith('/embed/')) return null
    if (!document.referrer) return null
    const origin = new URL(document.referrer).origin
    return parseLoopbackOriginPort(origin) === null ? null : origin
  } catch {
    return null
  }
}

/**
 * Whether a call site may proceed to post a native notification.
 *
 * Embedded: true only when there is a relay target -- the pane's own permission
 * is irrelevant (it is denied by design) and the parent applies its own
 * `Notification.permission` check before posting. An embedded frame with no
 * relay target posts nothing (it could not anyway). Top-level: the usual
 * granted check.
 */
export function nativeNotificationPermitted(): boolean {
  if (isEmbeddedPane()) return relayTargetOrigin() !== null
  return typeof Notification !== 'undefined' && Notification.permission === 'granted'
}

/**
 * Post a native notification, or relay it to the parent when embedded.
 *
 * Never throws: Android Chrome throws "Illegal constructor" for page-context
 * Notification even with permission granted, and an uncaught throw on the
 * WebSocket message path kills the rest of the handler.
 */
export function postNativeNotification(title: string, options: NativeNotifyOptions = {}): void {
  const silent = (options.silent ?? true) || !soundMayPlay(loadSoundSettings())
  if (isEmbeddedPane()) {
    const target = relayTargetOrigin()
    if (target === null) return
    try {
      const envelope: NativeNotifyEnvelope = {
        type: NATIVE_NOTIFY_TYPE,
        v: NATIVE_NOTIFY_VERSION,
        title: String(title).slice(0, NATIVE_NOTIFY_MAX_TITLE),
        body: String(options.body ?? '').slice(0, NATIVE_NOTIFY_MAX_BODY),
        tag: String(options.tag ?? '').slice(0, NATIVE_NOTIFY_MAX_TAG),
        silent,
      }
      window.parent?.postMessage(envelope, target)
    } catch {
      /* never let the relay break the caller */
    }
    return
  }
  if (typeof Notification === 'undefined') return
  const { onClick, ...shown } = options
  deliverNativeNotification(title, { ...shown, silent }, onClick)
}

/**
 * Show an OS notification, preferring the service worker registration over the
 * page-context `new Notification(...)` constructor.
 *
 * The constructor throws "Illegal constructor" in an installed iOS PWA (and on
 * Android Chrome, #1828), where the OS only permits notifications through
 * `ServiceWorkerRegistration.showNotification()`. When a service worker is
 * registered we deliver through it; otherwise (a desktop browser with no active
 * registration) we fall back to the constructor. The desktop app always uses
 * the constructor: that is the call Electron renders as an OS banner
 * (electron/permission-handler.js `notifications`), while a service-worker
 * notification there can resolve without showing anything. Both paths swallow their
 * errors: an uncaught throw on the WebSocket message path kills the rest of the
 * handler, and an unsupported platform is not the caller's problem.
 *
 * A constructor banner is kept by its tag (see `closeNativeNotifications`) and
 * takes `onClick`; a service-worker banner's click is `sw.js`'s.
 */
function deliverNativeNotification(title: string, options: NotificationOptions, onClick?: () => void): void {
  const withConstructor = () => {
    try {
      const n = new Notification(title, options)
      keepBanner(options.tag, n)
      if (onClick) n.onclick = () => { onClick() }
    } catch {
      /* unsupported platform */
    }
  }
  if (!isElectron && typeof navigator !== 'undefined' && 'serviceWorker' in navigator) {
    // navigator.serviceWorker.ready never settles when registration failed or
    // was unregistered (stale-shell heal). Race against a timeout so the
    // constructor fallback fires instead of hanging silently.
    const SW_READY_TIMEOUT_MS = 2_000
    const timeout = new Promise<null>((resolve) => setTimeout(() => resolve(null), SW_READY_TIMEOUT_MS))
    const landed = Promise.race([navigator.serviceWorker.ready, timeout])
      .then((reg) => {
        if (reg) return reg.showNotification(title, options)
        withConstructor()
      })
      .catch(withConstructor)
    noteSwShow(options.tag, landed)
    return
  }
  withConstructor()
}

/**
 * Parse an untrusted `postMessage` payload as a native-notify envelope.
 * Returns null unless every field has exactly the expected type. Origin is NOT
 * checked here -- the caller (`InstancesViewport` onMessage) has already
 * resolved `event.origin` to a warm tunnel before it reaches this.
 */
export function parseNativeNotifyEnvelope(data: unknown): NativeNotifyEnvelope | null {
  if (!data || typeof data !== 'object') return null
  const d = data as Record<string, unknown>
  if (d.type !== NATIVE_NOTIFY_TYPE || d.v !== NATIVE_NOTIFY_VERSION) return null
  if (typeof d.title !== 'string' || typeof d.body !== 'string' || typeof d.tag !== 'string') return null
  if (typeof d.silent !== 'boolean') return null
  return {
    type: NATIVE_NOTIFY_TYPE,
    v: NATIVE_NOTIFY_VERSION,
    title: d.title.slice(0, NATIVE_NOTIFY_MAX_TITLE),
    body: d.body.slice(0, NATIVE_NOTIFY_MAX_BODY),
    tag: d.tag.slice(0, NATIVE_NOTIFY_MAX_TAG),
    silent: d.silent,
  }
}

/**
 * Parent side: post the banner for a note relayed by a warm instance pane.
 * The title carries the instance's name so a user with several crews can tell
 * them apart, and the tag is namespaced per instance so two crews' notes never
 * collapse onto one. Only posts when this (main) frame holds the grant; it
 * never prompts -- prompting belongs to a user gesture in Settings. `onClick`
 * runs when the user clicks the banner, so the caller can bring that
 * instance's tab forward: a banner that names a crew and then lands on
 * whichever tab was last active would not keep its own promise. The banner
 * plays its OS sound only while the pane asked for it and this frame's own
 * `soundMayPlay` holds: the sound is made here, so this frame's Sounds
 * switch rules it too.
 */
export function postRelayedNativeNotification(
  instanceName: string,
  instanceId: string,
  note: NativeNotifyEnvelope,
  onClick?: () => void,
): boolean {
  if (typeof Notification === 'undefined' || Notification.permission !== 'granted') return false
  try {
    const n = new Notification(`${instanceName}: ${note.title}`, {
      body: note.body,
      tag: `${instanceId}:${note.tag}`,
      silent: note.silent || !soundMayPlay(loadSoundSettings()),
    })
    if (onClick) n.onclick = onClick
    return true
  } catch {
    return false
  }
}

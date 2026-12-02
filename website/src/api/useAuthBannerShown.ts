import { useEffect, useState } from 'react'

const BANNER_ID = 'mc-session-expired'
const AUTH_EVENTS = ['mc-auth-required', 'mc-auth-cleared'] as const

/**
 * True while the signed-out banner is on the page: the latch `isAuthBannerShown`
 * in `./client` reads, followed through the `mc-auth-required` /
 * `mc-auth-cleared` pair the banner fires, as `shell/appShell.tsx` does. The
 * controls that send read it, because the socket can still be up after the
 * session lapsed, so `connected` alone says they work when every send is refused.
 *
 * Seeded from the banner element rather than by importing `./client`: most
 * suites mock that module wholesale, which is why `KiroPrerequisiteGate` and
 * `KiroSignInNotice` seed the same way. The banner's own X clears it too; the
 * next refused request raises the banner, and with it this, again.
 */
export function useAuthBannerShown(): boolean {
  const [shown, setShown] = useState(() => typeof document !== 'undefined' && document.getElementById(BANNER_ID) !== null)
  useEffect(() => {
    const follow = (e: Event) => setShown(e.type === AUTH_EVENTS[0])
    for (const type of AUTH_EVENTS) window.addEventListener(type, follow)
    return () => { for (const type of AUTH_EVENTS) window.removeEventListener(type, follow) }
  }, [])
  return shown
}

import { useAppSelector } from '../../store'
import { useGatewayConnecting } from '../../hooks/useConnected'
import { useAuthBannerShown } from '../../api/useAuthBannerShown'
import { i18nT } from '../../i18n/t'
import { offlineReason } from '../../utils/offlineReason'

/* The composer's offline gate: its `connected`, and the placeholder that says
   why it is closed. A relay that ended the session or refused it gets the same
   words as the shell's offline notice, since "will not send, reconnecting"
   would contradict it; a plain drop keeps the composer's own wording. The
   cause is read only while the gateway itself is down: the composer's own
   `connected` can be a crew window's tunnel (CrewChatWindow), which the
   relay's cause says nothing about.

   A signed-out page closes the gate even while the socket is up, since every
   send is refused then, and says so first: the banner is the fix there, and
   "offline" points the person at the connection instead. The draft stays. */
export function useComposerOffline(connected: boolean): { connected: boolean, placeholder: string } {
  const offlineCause = useAppSelector(s => (s.dashboard.connected ? null : s.dashboard.offlineCause))
  const connecting = useGatewayConnecting()
  const signedOut = useAuthBannerShown()
  const placeholder = signedOut
    ? i18nT('app.signed_out_sign_in_again_to_send')
    : connecting
      ? i18nT('app.gateway_connecting')
      : offlineCause ? offlineReason(offlineCause) : i18nT('components.chatInput.gateway_offline_message_will_not_send')
  return { connected: connected && !signedOut, placeholder }
}

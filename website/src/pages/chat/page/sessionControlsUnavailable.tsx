import ErrorNotice from '../../../components/ErrorNotice'
import { Glass } from '../../../components/Glass'
import { i18nT } from '../../../i18n/t'
import type { useComposerSessionControls } from './sessionControls'

/**
 * The one "controls unavailable" notice: a failed app list or status probe, or
 * a failed folder read while a control is on screen (why: at its use in the
 * dock's band, `composerDock.tsx`). Drawn by the chat page's dock and by a pane that opted into an
 * app's session controls (`components/paneSessionControls`); nothing otherwise.
 */
export function SessionControlsUnavailable({ controls }: {
  controls: Pick<ReturnType<typeof useComposerSessionControls>, 'sessionControls' | 'sessionControlsError' | 'sessionControlStatusError' | 'chatFoldersError'>
}) {
  const { sessionControls, sessionControlsError, sessionControlStatusError, chatFoldersError } = controls
  if (!(sessionControlsError || sessionControlStatusError || (chatFoldersError && sessionControls.length > 0))) return null
  return (
    <div className="pt-1.5">
      <Glass variant="chip" thickness="thick" radius={8} className="flex px-3 py-1.5">
        <ErrorNotice
          title={i18nT('components.sessionControlHost.controls_unavailable')}
          message={
            (sessionControlsError || sessionControlStatusError || chatFoldersError)
              ?.message
          }
          askAgent
          variant="inline"
        />
      </Glass>
    </div>
  )
}

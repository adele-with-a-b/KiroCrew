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
export function SessionControlsUnavailable({ controls, controlCount, inColumn = false }: {
  controls: Pick<ReturnType<typeof useComposerSessionControls>, 'sessionControlsError' | 'sessionControlStatusError' | 'chatFoldersError'>
  /** How many controls are on screen: the count, not the list, so the dock's
   *  memoized band keeps depending on the count alone. */
  controlCount: number
  /** Drawn in the message column's gutter and width clamp, as the dock slot and
   *  the queue beside it in a pane's status stack are. The chat page's dock
   *  draws it inside the composer's own width wrapper and leaves this off. */
  inColumn?: boolean
}) {
  const { sessionControlsError, sessionControlStatusError, chatFoldersError } = controls
  if (!(sessionControlsError || sessionControlStatusError || (chatFoldersError && controlCount > 0))) return null
  return (
    <div
      className={inColumn ? 'px-4 mx-auto w-full pt-1.5' : 'pt-1.5'}
      style={inColumn ? { maxWidth: 'var(--mc-content-width, 900px)' } : undefined}
    >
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

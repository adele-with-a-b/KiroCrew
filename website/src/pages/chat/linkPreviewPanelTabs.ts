/**
 * An open of an app's own side-panel tab (target `panelTab`): a link-preview
 * card's `card.openPanelTab(tab, payload)` (`linkPreview/linkPreviewProtocol.ts`)
 * or a status go's `panelTab` (`lib/statusGo.ts`).
 *
 * Taken only for the chat on screen, and only for a tab the app itself declares
 * (`contributes.panelTabs[]`; any other is refused `not_declared`): the payload
 * is kept for that chat and tab (`app-sdk/panelTabRequest.ts`), then the tab is
 * revealed. A host may take only some askers (`vias`): the Members page takes a
 * status go's alone, as its thread's own cards and controls opened no tab
 * there before.
 *
 * @module pages/chat/linkPreviewPanelTabs
 */
import { useEffect, useRef, type MutableRefObject } from 'react'
import type { PanelTabDescriptor } from '../../hooks/panelTabRegistry'
import { onLinkPreviewNav, type LinkPreviewNav } from '../../linkPreview/linkPreviewNav'
import { putPanelTabRequest } from '../../app-sdk/panelTabRequest'

/** Who asked for an open: a card's click, a status go, or an app's own control. */
type OpenVia = Extract<LinkPreviewNav, { kind: 'open' }>['via']

export function useLinkPreviewPanelTabs(
  activeSlotRef: MutableRefObject<string | null>,
  descriptors: readonly PanelTabDescriptor[],
  reveal: (d: PanelTabDescriptor) => void,
  vias?: ReadonlyArray<OpenVia>,
): void {
  const latest = useRef({ descriptors, reveal, vias })
  latest.current = { descriptors, reveal, vias }
  useEffect(() => onLinkPreviewNav((req) => {
    if (req.kind !== 'open' || req.target.kind !== 'panelTab') return false
    if (latest.current.vias && !latest.current.vias.includes(req.via)) return false
    if (!activeSlotRef.current || req.slot !== activeSlotRef.current) return false
    const tabId = req.target.id
    const d = latest.current.descriptors.find(x => x.appName === req.appName && x.tabId === tabId)
    if (!d) return 'not_declared'
    putPanelTabRequest(req.slot, d.kind, req.payload)
    latest.current.reveal(d)
    return true
  }), [activeSlotRef])
}

/** The parts a session row draws while its chat waits on the person
 *  (`needsYouOf`, lib/needsYou): the status line that names the oldest ask, the
 *  count of open asks with how long the oldest has waited, and a one-time ring
 *  when the wait has just begun. The row's own `session-needs-you` class paints
 *  the fill and the edge bar (sidebar-and-side-panel.css). */
import { useLayoutEffect, useRef, useState } from 'react'
import { motion } from 'framer-motion'
import { useMinuteClock } from '../chat/command-center/ConductorModeCrewPanel'
import { ChevronRight, Hand, ListChecks, MessageCircleQuestionMark, Moon, ShieldCheck, Tag } from 'lucide-react'
import type { ChatFolder, NeedsYou, NeedsYouKind, ReplyAsk } from '../../types'
import { needsYouAge, needsYouOf, type NeedsYouRow } from '../../lib/needsYou'
import FolderGlyph from '../../components/FolderGlyph'
import { folderNameText } from '../../utils/folderTree'
import { useReducedMotion } from '../../hooks/useReducedMotion'
import { ROW_META_CLS } from '../../components/listShell'
import { fmtNumber } from '../../i18n/format'
import { i18nT } from '../../i18n/t'
import { Btn } from '../../components/ui'
import { NEEDS_LIST_OPEN_EVENT, setDrawnCount, type NeedsListOpenDetail } from './needsList'

/** What the line says when the gateway sent no first words: the words the row
 *  already uses for that state, so the list keeps one vocabulary. A labelled
 *  question always comes with its words, so it falls back to "Needs you". */
const KIND_LABEL_KEY: Record<NeedsYouKind, string> = {
  approval: 'pages.chatSidebar.needs_approval',
  question: 'pages.chatSidebar.needs_your_answer',
  options: 'pages.chatSidebar.loop_waiting_on_you',
  labelled: 'pages.chatSidebar.needs_you_status',
}

/** A ring this young at render still pulses: the wait has just begun. */
const FRESH_WAIT_MS = 10_000

/** The glyph of one kind of ask, drawn in front of the "Needs you" word. */
export function NeedsYouKindMark({ kind, px }: { kind: NeedsYouKind | undefined; px: number }) {
  if (kind === 'approval') return <ShieldCheck size={px} className="shrink-0" aria-hidden />
  if (kind === 'question') return <MessageCircleQuestionMark size={px} className="shrink-0" aria-hidden />
  if (kind === 'options') return <ListChecks size={px} className="shrink-0" aria-hidden />
  if (kind === 'labelled') {
    return (
      <span className="inline-grid place-items-center w-3 h-3 rounded-[3px] bg-needs text-needs-fg shrink-0" aria-hidden>
        <Tag size={8} strokeWidth={3} />
      </span>
    )
  }
  return <Hand size={px} className="shrink-0" aria-hidden />
}

/** The row's status line while it waits: "Needs you · <first words>", or, with
 *  no words, the row's own words for that ask, as its approval line always read
 *  ("Needs approval · <last message>"); under it how many more asks wait behind
 *  the oldest one. A question card's last message is what the agent said BEFORE
 *  it asked, so a question's label stands alone. */
export function NeedsYouLine({ needs, lastMessage, lineCls, iconPx }: { needs: NeedsYou; lastMessage?: string; lineCls: string; iconPx: number }) {
  const kind = needs.kinds[0]
  const status = needs.first_words || !kind ? i18nT('pages.chatSidebar.needs_you_status') : i18nT(KIND_LABEL_KEY[kind])
  const words = needs.first_words || (kind === 'approval' || kind === 'options' ? lastMessage ?? '' : '')
  return (
    <>
      <div className={`${lineCls} text-needs`} title={words ? `${status} · ${words}` : status} data-testid="session-needs-you">
        <NeedsYouKindMark kind={kind} px={iconPx} />
        <span className="truncate min-w-0">
          <span className="font-bold whitespace-nowrap">{status}</span>
          {words ? <span className="text-text font-medium">{` · ${words}`}</span> : null}
        </span>
      </div>
      {needs.count > 1 && (
        <div className={`${lineCls} text-muted`} data-testid="session-needs-you-more">
          <span className="pl-4 truncate">{i18nT('pages.chatSidebar.needs_you_more', { count: needs.count - 1 })}</span>
        </div>
      )}
    </>
  )
}

/** The row's status line once the person pressed "Not now" on its ask: calm and
 *  muted, "Not now · <first words>", so the row says why it no longer waits. */
export function SetAsideLine({ ask, lineCls, iconPx }: { ask: ReplyAsk; lineCls: string; iconPx: number }) {
  const status = i18nT('pages.chatPage.not_now')
  return (
    <div className={`${lineCls} text-muted`} title={ask.first_words ? `${status} · ${ask.first_words}` : status} data-testid="session-set-aside">
      <Moon size={iconPx} className="shrink-0" aria-hidden />
      <span className="truncate min-w-0">
        <span className="font-bold whitespace-nowrap">{status}</span>
        {ask.first_words ? <span>{` · ${ask.first_words}`}</span> : null}
      </span>
    </div>
  )
}

/** The states in which SessionRow shows the row's actions over the count, written
 *  out whole so the class scanner keeps them: the count moves 16px down, clear of
 *  the actions above, and the age fades rather than fall below the row. Faded, the
 *  age still lies over the moved count, so it lets presses through to it. The
 *  `hover: none` state mirrors the actions' own class; SessionRow draws no actions
 *  over the count on a touch screen (its row menu is in flow), and passes
 *  `overActions` false there. Each media part is its own string: the i18n check
 *  reads a class string either as plain utilities or as `[@media(…)]` tokens only. */
const MOVE_CLEAR_CLS = 'transition-transform motion-reduce:transition-none group-hover:translate-y-4 group-focus-visible:translate-y-4 group-has-[:focus-visible]:translate-y-4 '
  + '[@media(hover:none)]:translate-y-4'
const STEP_ASIDE_CLS = 'transition-opacity motion-reduce:transition-none group-hover:opacity-0 group-focus-visible:opacity-0 group-has-[:focus-visible]:opacity-0 group-hover:pointer-events-none group-focus-visible:pointer-events-none group-has-[:focus-visible]:pointer-events-none '
  + '[@media(hover:none)]:opacity-0 [@media(hover:none)]:pointer-events-none'
/** Under a finger the count's press area grows to 24px by an invisible ring outside
 *  its box, so nothing moves. */
const TOUCH_HIT_CLS = '[@media(pointer:coarse)]:relative [@media(pointer:coarse)]:before:absolute [@media(pointer:coarse)]:before:-inset-[3px]'

const COUNT_CLS = 'min-w-[18px] h-[18px] px-[5px] rounded-full bg-needs text-needs-fg text-[11px] leading-[18px] font-extrabold text-center tabular-nums'

/** The row's right edge while it waits: the open asks as a count, and how long
 *  the oldest one has waited. Both are read out by name. The count is a button:
 *  it opens the Needs-you card on the asks it counts (`NEEDS_LIST_OPEN_EVENT`,
 *  which the sidebar's card layer takes), and never opens the chat. `crew`: the
 *  count is a Crew Mode root's crew asks, which the card reads from the Board.
 *  `peer`: a connected crew's row, which has no card here; its count stays the
 *  plain mark it was, so a press on it opens the peer chat as the row's does.
 *  `overActions`: the row draws its actions over this spot (not on a phone, whose
 *  row menu is in flow, nor on a row with no actions): only then does the count
 *  move and the age step aside. */
export function NeedsYouSide({ needs, crew = false, peer = false, overActions = true }: { needs: NeedsYou; crew?: boolean; peer?: boolean; overActions?: boolean }) {
  const now = useMinuteClock()
  const age = needsYouAge(needs.oldest_ts, now)
  const open = i18nT('pages.chatSidebar.needs_you_open_count', { count: needs.count })
  const show = i18nT('pages.chatSidebar.needsList.show_count', { count: needs.count })
  const waited = age ? i18nT('pages.chatSidebar.needs_you_waited', { age }) : ''
  const sideRef = useRef<HTMLDivElement>(null)
  // The card's count is this one: written as it is drawn, read by the open card.
  useLayoutEffect(() => {
    const identity = peer ? null : sideRef.current?.closest('[data-session-row]')?.getAttribute('data-session-row')
    if (!identity) return
    setDrawnCount(identity, { count: needs.count, crew })
    return () => setDrawnCount(identity, null)
  }, [needs.count, crew, peer])
  return (
    <div ref={sideRef} className="shrink-0 self-start pt-3 pl-2 flex flex-col items-end gap-[3px]" data-testid="session-needs-you-side">
      {peer ? (
        <span role="img" aria-label={open} title={open} data-testid="session-needs-you-count" className={COUNT_CLS}>{fmtNumber(needs.count)}</span>
      ) : (
        <Btn type="button" aria-label={show} title={open} data-testid="session-needs-you-count" aria-haspopup="dialog"
          // The row opens its chat on a click and on Enter or Space: this press is the card's alone.
          onClick={e => {
            e.stopPropagation()
            const detail: NeedsListOpenDetail = { keyboard: e.detail === 0, count: { count: needs.count, crew } }
            e.currentTarget.dispatchEvent(new CustomEvent(NEEDS_LIST_OPEN_EVENT, { bubbles: true, detail }))
          }}
          // A held key repeats: only its first press opens the card, so a repeat can
          // never reach a control inside it.
          onKeyDown={e => {
            if (e.key !== 'Enter' && e.key !== ' ') return
            e.stopPropagation()
            if (e.repeat) e.preventDefault()
          }}
          // The row's actions show at its top right, over this spot, on hover and on focus
          // (SessionRow's IconButtonGroup): then the count moves down, clear of them, so a
          // press on it is never Close session's; the age under it steps aside.
          className={`inline-block py-0 border-0 hover:bg-needs hover:border-0 hover:ring-2 hover:ring-needs-line focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring ${COUNT_CLS} ${TOUCH_HIT_CLS} ${overActions ? MOVE_CLEAR_CLS : ''}`}>
          {fmtNumber(needs.count)}
        </Btn>
      )}
      {age && (
        <span role="img" aria-label={waited} title={waited} data-testid="session-needs-you-age"
          className={`${ROW_META_CLS} font-mono text-needs ${overActions && !peer ? STEP_ASIDE_CLS : ''}`}>{age}</span>
      )}
    </div>
  )
}

/** Whether a row's chat waits on the person (`needsYouOf`: the one rule every
 *  Needs-you surface reads), and a Crew Mode root's open asks as its crew summary
 *  line counts them (`CrewRootSummaryLine`'s `onNeedsYou`). */
export function useRowNeedsYou(row: NeedsYouRow, crewApprovals: number) {
  const [crewAsks, setCrewAsks] = useState(0)
  return { needs: needsYouOf(row, crewApprovals), crewAsks, setCrewAsks }
}

/** What a waiting chat waits on, said where its status goes (a crew root's when
 *  its summary has nothing to say); once its ask is set aside ("Not now"), the
 *  calm line that says so. */
export function needsYouStatusLine(needs: NeedsYou | null, ask: ReplyAsk | null | undefined, lastMessage: string | undefined, lineCls: string, iconPx: number) {
  return needs ? <NeedsYouLine needs={needs} lastMessage={lastMessage} lineCls={lineCls} iconPx={iconPx} />
    : ask?.set_aside ? <SetAsideLine ask={ask} lineCls={lineCls} iconPx={iconPx} /> : null
}

/** A waiting row's right edge and its one-time ring. A Crew Mode root's count is
 *  its open asks (`crewAsks`) once its crew summary line has counted them.
 *  `peer` and `overActions` as `NeedsYouSide` takes them. */
export function NeedsYouMarks({ needs, crewAsks = 0, peer = false, overActions = true }: { needs: NeedsYou; crewAsks?: number; peer?: boolean; overActions?: boolean }) {
  return (
    <>
      <NeedsYouSide needs={crewAsks > 0 ? { ...needs, count: crewAsks } : needs} crew={crewAsks > 0} peer={peer} overActions={overActions} />
      <NeedsYouPulse needs={needs} />
    </>
  )
}

/** The row's folder, in the "Needs you" filter's list only: no folder is drawn
 *  around the row there, so its agent line names it. */
export function FolderCrumb({ folder }: { folder: ChatFolder }) {
  return (
    <span className="inline-flex items-center gap-[3px] shrink-0 min-w-0 max-w-[45%] text-text" data-testid="session-row-folder-crumb">
      <FolderGlyph color={folder.color} icon={folder.icon} size={11} className="shrink-0" />
      <span className="truncate">{folderNameText(folder)}</span>
      <ChevronRight size={10} aria-hidden="true" className="shrink-0 text-muted" />
    </span>
  )
}

/** One ring around a row whose wait began moments ago, so the eye catches it
 *  arrive. Never under reduced motion, and never for a wait already under way
 *  when the row is drawn (a reload, a row scrolled back into view). */
export function NeedsYouPulse({ needs }: { needs: NeedsYou }) {
  const reduceMotion = useReducedMotion()
  const [fresh] = useState(() => needs.oldest_ts > 0 && Date.now() - needs.oldest_ts * 1000 < FRESH_WAIT_MS)
  if (!fresh || reduceMotion) return null
  return (
    <motion.span aria-hidden="true" data-testid="session-needs-you-pulse"
      className="absolute inset-0 rounded-md border-2 border-needs pointer-events-none"
      initial={{ opacity: 0.9, scale: 1 }} animate={{ opacity: 0, scale: 1.03 }} transition={{ duration: 2.2, ease: 'easeOut' }} />
  )
}

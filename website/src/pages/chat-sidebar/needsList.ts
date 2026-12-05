/** What the sidebar's Needs-you card lists for the number a row draws: the data
 *  side of `NeedsListEntries`, pure so each rule has a unit test.
 *
 *  The number a row draws is either the gateway's `needs_you.count` (one id per
 *  open ask, `ask_ids`) or, on a Crew Mode root, its crew's open asks
 *  (`NeedsYouMarks`'s `crewAsks`). The card draws one entry per thing that
 *  number counts and says how many more it could not draw, so its entries and
 *  that line always add up to the number. */
import type { NeedsMeAsk } from './needsMeCard'

/** The event the row's Needs-you number sends up to the card's layer: it bubbles
 *  from the number to the sidebar root the layer listens on, so the row carries
 *  nothing for the card (the hover's own rule). `detail.keyboard` is a press made
 *  with Enter or Space. */
export const NEEDS_LIST_OPEN_EVENT = 'needs-list-open'
export interface NeedsListOpenDetail { keyboard: boolean }

/** The attributes the number carries, which the card reads off its row: the
 *  number drawn, and whether it counts a Crew Mode root's crew. */
export const NEEDS_COUNT_ATTR = 'data-needs-count'
export const NEEDS_CREW_ATTR = 'data-needs-crew'

/** What `row`'s number says, read off the row: null when it draws none. */
export function drawnCount(row: Element | null | undefined): { count: number; crew: boolean } | null {
  const el = row?.querySelector?.(`[${NEEDS_COUNT_ATTR}]`)
  const count = Number(el?.getAttribute(NEEDS_COUNT_ATTR))
  if (!el || !Number.isFinite(count) || count < 1) return null
  return { count: Math.floor(count), crew: el.getAttribute(NEEDS_CREW_ATTR) === 'true' }
}

/** One labelled question of a reply: its label (`Q7a`) and the line it opens. */
export interface LabelledLine { label: string; line: string }

// The gateway's own rule (dashboard/needs_you.py `_LABEL_RE`, `_QUOTE_RE`): a
// label opens a line after list, heading or emphasis marks; a quote line never
// counts, nor a line inside a fenced code block.
const LABEL_RE = /^ {0,3}(?:(?:[-*+]|\d{1,9}[.)])[ \t]+)?(?:#{1,6}[ \t]+)?(?:(\*\*|__|\*|_)[ \t]*)?\[(Q\d{1,9}[a-z])\](?!\()/
const QUOTE_RE = /^ {0,3}>/
const FENCE_RE = /^ {0,3}(`{3,}|~{3,})/

/** Each distinct label opening a line of `text`, with that line from the label
 *  on: the first line of a label wins, as the gateway counts it once. */
export function questionLabels(text: string): LabelledLine[] {
  if (!text.includes('[Q')) return []
  const out: LabelledLine[] = []
  const seen = new Set<string>()
  let fence: string | null = null
  for (const line of text.split(/\r?\n/)) {
    const delim = FENCE_RE.exec(line)
    if (fence !== null) {
      if (delim && delim[1][0] === fence[0] && delim[1].length >= fence.length && !line.slice(delim[0].length).trim()) fence = null
      continue
    }
    if (delim) { fence = delim[1]; continue }
    if (QUOTE_RE.test(line)) continue
    const m = LABEL_RE.exec(line)
    if (!m || seen.has(m[2])) continue
    seen.add(m[2])
    const rest = line.slice(m[0].length).trim()
    out.push({ label: m[2], line: rest })
  }
  return out
}

/** The labels the gateway counts, from its ids (`label:Q7a`, `label:Q7a#2`), in order. */
export function countedLabels(askIds: readonly string[] | undefined): string[] {
  return (askIds ?? []).filter(id => id.startsWith('label:')).map(id => id.slice('label:'.length))
}

/** A row's own asks as the card lists them, and how many of the number they draw.
 *
 *  `asks` are the card's own (approvals, question cards, forms, the reply's
 *  options), `labelled` the newest reply's labelled lines, `askIds` the gateway's
 *  ids (absent from a gateway that sends none: every ask then counts as one, the
 *  rule `needsYouOf` falls back to). A form is not in the gateway's number, so it
 *  is drawn but not counted; an options reply is counted only when the gateway
 *  counts `options` (with labels, the options answer them, and the reply is
 *  folded into the labelled entries). On a crew root the number counts its
 *  crew, not its own reply: `ownReply: false` drops the reply and its labels. */
export function rowEntries(asks: readonly NeedsMeAsk[], labelled: readonly LabelledLine[], askIds: readonly string[] | undefined, ownReply = true): {
  asks: NeedsMeAsk[]
  labelled: LabelledLine[]
  counted: number
} {
  const known = askIds !== undefined
  const ids = askIds ?? []
  const has = (prefix: string) => ids.filter(id => id === prefix || id.startsWith(`${prefix}:`)).length
  const labels = countedLabels(ids).map(id => id.split('#')[0])
  const lines = ownReply && known ? labelled.filter(l => labels.includes(l.label)) : []
  const keep = asks.filter(a => a.kind !== 'reply' || (ownReply && (!known || has('options') > 0 || lines.length === 0)))
  let approvals = known ? has('approval') : Infinity
  let questions = known ? has('question') : Infinity
  let counted = 0
  for (const a of keep) {
    if (a.kind === 'approval' && !a.resolved && approvals > 0) { counted += 1; approvals -= 1 }
    else if (a.kind === 'question' && questions > 0) { counted += 1; questions -= 1 }
    else if (a.kind === 'reply' && (!known || has('options') > 0)) counted += 1
  }
  return { asks: keep, labelled: lines, counted: counted + lines.length }
}

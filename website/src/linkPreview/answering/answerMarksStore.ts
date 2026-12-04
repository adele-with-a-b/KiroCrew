/**
 * The small marks Crew draws after an app's labels in the chat: "kept: <words>"
 * while an answer is handed, "Sending…" while the send goes, and the label
 * dimmed with a check and "You: <words>" after it, or "Delivery not confirmed
 * yet." when the send's answer was lost. Drawn by `AnswerMarks.tsx`, never as
 * message text.
 *
 * Where a mark comes from:
 * - A card's `hand` may carry `answers: [{ message: { ts, id? }, text, words }]`
 *   (`readAnswerItems`). `keptMarks` keeps an entry only when `message` names a
 *   row loaded in the mode's chat, that row's text holds the label `text`, the
 *   label is the mode's own app's, and `words` occurs in the handed text. So a
 *   mark never shows words that are not in the message to be sent, and `text`
 *   alone never places one: a label's text repeats across messages. A card that
 *   sends no `answers` changes nothing.
 * - The send takes the kept marks whose words are in the sent text to `sending`
 *   (`sendingMarks`), and the sent row carries them as `meta.answers.items`, so
 *   `sentMarks` reads "sent" back from loaded rows after a reload.
 *
 * The kept, sending and just-sent marks live in this page's memory for the chat
 * on screen only: they go when that chat is left (`followChat`) or the page
 * reloads. Only the dashboard's own page writes them: a frame reaches them only
 * through the mode's checks above.
 *
 * @module linkPreview/answering/answerMarksStore
 */
import { displaySafe } from '../../appFrame/frameProtocol'
import { MAX_STEP_TEXT_CHARS, readMessageRef, type MessageRef } from '../linkPreviewProtocol'
import { answersPage, onAnswersPageChange } from './answersPage'
import { MAX_ANSWERS } from './answeringProtocol'

/** Longest words one mark shows; the mark is cut with "…" well before. */
export const MAX_MARK_WORDS_CHARS = 200
/** Most marks one handed message, or one sent row, places.
 *  shortcut: a fixed bound; raise it if a card asks more questions in one message. */
export const MAX_ANSWER_MARKS = 50

export type MarkState = 'kept' | 'sending' | 'sent' | 'unconfirmed'

/** One answer as a card hands it and as the sent row records it. */
export interface AnswerItem {
  message: MessageRef
  /** The label's whole text, as the chat draws it. */
  text: string
  words: string
}

export interface AnswerMark extends AnswerItem {
  /** The provider key whose label it is. */
  owner: string
  state: MarkState
}

/** A row of the chat as the chat page holds it. */
export interface MarkRow {
  role?: string
  content?: unknown
  ts?: string
  meta?: unknown
}

/** Which app a label text is, or null (`resolveTextPreview`'s owner). */
export type OwnerOf = (text: string) => string | null

/** The entries of a hand's or a row's `answers` list in their one shape. An
 *  entry with no usable `message`, a label that is not 1 to 128 characters, or
 *  words that are not one clean line of 1 to `MAX_MARK_WORDS_CHARS` characters
 *  (as they would be shown) is dropped. */
export function readAnswerItems(raw: unknown): AnswerItem[] {
  const out: AnswerItem[] = []
  for (const a of Array.isArray(raw) ? raw.slice(0, MAX_ANSWERS) : []) {
    if (!a || typeof a !== 'object') continue
    const q = a as Record<string, unknown>
    const m = q.message && typeof q.message === 'object' ? (q.message as Record<string, unknown>) : null
    const message = m ? readMessageRef(m.ts, m.id) : null
    if (!message || typeof q.text !== 'string' || !q.text || q.text.length > MAX_STEP_TEXT_CHARS) continue
    const words = q.words
    if (typeof words !== 'string' || !words || words.length > MAX_MARK_WORDS_CHARS) continue
    // Shown as it is, so it must be the same string the text holds.
    if (displaySafe(words).replace(/\s+/g, ' ').trim() !== words) continue
    out.push({ message, text: q.text, words })
  }
  return out
}

function midOf(row: MarkRow): string | undefined {
  const mid = row.meta && typeof row.meta === 'object' ? (row.meta as { mid?: unknown }).mid : undefined
  return typeof mid === 'string' && mid ? mid : undefined
}

/** Where in `rows` the row `ref` names is, matched as a step finds its message
 *  (`findStepLabel`): the same `ts`, and the same id when both have one. -1 when
 *  it is not loaded. */
export function rowIndexOf(rows: readonly MarkRow[], ref: MessageRef): number {
  return rows.findIndex((r) => {
    if (r.ts !== ref.ts) return false
    const mid = midOf(r)
    return !ref.id || !mid || mid === ref.id
  })
}

const holdsText = (row: MarkRow, text: string) => typeof row.content === 'string' && row.content.includes(text)

/** The row's own `{ ts, id? }`, so a mark names the row as the chat draws it. */
function refOf(row: MarkRow): MessageRef {
  const mid = midOf(row)
  return mid ? { ts: row.ts ?? '', id: mid } : { ts: row.ts ?? '' }
}

const sameLabel = (a: AnswerItem, b: AnswerItem) => a.message.ts === b.message.ts && a.text === b.text

/**
 * The entries of a hand's `answers` that may be drawn as kept: each one's
 * `message` names a row loaded in the chat (`rows`) whose text holds the label,
 * the label is `owner`'s, and its words occur in the handed `text`. At most the
 * hand's `count` of them, one per label, each naming the row as loaded.
 */
export function keptMarks(answers: readonly AnswerItem[], c: { owner: string; text: string; count: number; rows: readonly MarkRow[]; ownerOf: OwnerOf }): AnswerItem[] {
  const out: AnswerItem[] = []
  const most = Math.min(c.count, MAX_ANSWER_MARKS)
  for (const a of answers) {
    if (out.length >= most) break
    if (c.ownerOf(a.text) !== c.owner || !c.text.includes(a.words)) continue
    const row = c.rows[rowIndexOf(c.rows, a.message)]
    if (!row || !holdsText(row, a.text)) continue
    const item = { message: refOf(row), text: a.text, words: a.words }
    if (!out.some((o) => sameLabel(o, item))) out.push(item)
  }
  return out
}

/**
 * The sent marks the loaded rows record: each sent row's `meta.answers.items`.
 * One counts only when the row is the person's and the gateway stored it (it has
 * a `mid`), the item names a row loaded before it whose text holds the label, the
 * label is an app's (`ownerOf`), and the sent row's own text holds the words.
 */
export function sentMarks(rows: readonly MarkRow[], ownerOf: OwnerOf): AnswerMark[] {
  const out: AnswerMark[] = []
  rows.forEach((row, i) => {
    if (row.role !== 'user' || typeof row.content !== 'string' || !midOf(row)) return
    const answers = row.meta && typeof row.meta === 'object' ? (row.meta as { answers?: unknown }).answers : undefined
    const raw = answers && typeof answers === 'object' ? (answers as { items?: unknown }).items : undefined
    for (const it of readAnswerItems(raw).slice(0, MAX_ANSWER_MARKS)) {
      const at = rowIndexOf(rows, it.message)
      const owner = ownerOf(it.text)
      if (at < 0 || at >= i || !owner || !holdsText(rows[at], it.text) || !row.content.includes(it.words)) continue
      out.push({ message: refOf(rows[at]), text: it.text, words: it.words, owner, state: 'sent' })
    }
  })
  return out
}

// -- The page's own marks, for one chat.

let chat: string | null = null
let marks: readonly AnswerMark[] = []
const listeners = new Set<() => void>()

function set(next: readonly AnswerMark[]): void {
  marks = next
  for (const l of [...listeners]) l()
}

/** The chat the page's marks are for, or null. */
export function answerMarksChat(): string | null {
  return chat
}

/** The page's kept, sending and just-sent marks, for `answerMarksChat()`. */
export function answerMarks(): readonly AnswerMark[] {
  return marks
}

export function subscribeAnswerMarks(listener: () => void): () => void {
  listeners.add(listener)
  return () => { listeners.delete(listener) }
}

/** The marks for `slot`: another chat's are dropped first. */
function marksFor(slot: string): readonly AnswerMark[] {
  if (chat !== slot) {
    chat = slot
    marks = []
  }
  return marks
}

/** A hand's kept answers (`keptMarks`) replace `owner`'s kept marks in `slot`;
 *  a label answered again is kept again, whatever it showed. */
export function keepMarks(slot: string, owner: string, items: readonly AnswerItem[]): void {
  const now = marksFor(slot)
  const others = now.filter((m) => m.owner !== owner || (m.state !== 'kept' && !items.some((i) => sameLabel(m, i))))
  if (others.length === now.length && items.length === 0) return
  set([...others, ...items.map((i): AnswerMark => ({ ...i, owner, state: 'kept' }))])
}

/** A hand with no `answers`: `owner`'s kept marks whose words its text no longer
 *  holds go. Nothing else changes, so a card that never sends `answers` has none. */
export function pruneMarks(slot: string, owner: string, text: string): void {
  if (chat !== slot) return
  const next = marks.filter((m) => m.owner !== owner || m.state !== 'kept' || text.includes(m.words))
  if (next.length !== marks.length) set(next)
}

/** The send of `text` begins: `owner`'s kept marks whose words it holds go
 *  `sending`, and are returned for the sent row to carry. */
export function sendingMarks(slot: string, owner: string, text: string): AnswerItem[] {
  if (chat !== slot) return []
  const items: AnswerItem[] = []
  const next = marks.map((m) => {
    if (m.owner !== owner || m.state !== 'kept' || !text.includes(m.words)) return m
    items.push({ message: m.message, text: m.text, words: m.words })
    return { ...m, state: 'sending' as const }
  })
  if (items.length) set(next)
  return items
}

/** The send's answer: `sent` turns `owner`'s sending marks sent, `refused` puts
 *  them back to kept, and a send that may have gone out (`unconfirmed`) marks
 *  them unconfirmed: no check before Crew says sent. */
export function settleMarks(slot: string, owner: string, outcome: 'sent' | 'refused' | 'unconfirmed'): void {
  if (chat !== slot) return
  const state: MarkState = outcome === 'refused' ? 'kept' : outcome
  if (!marks.some((m) => m.owner === owner && m.state === 'sending')) return
  set(marks.map((m) => (m.owner === owner && m.state === 'sending' ? { ...m, state } : m)))
}

/** Watch the chat on screen; when it is not the marks' chat any more, its marks
 *  go. Returns the stop. */
export function followChat(): () => void {
  return onAnswersPageChange(() => {
    if (chat !== null && answersPage()?.slot !== chat) {
      chat = null
      set([])
    }
  })
}

/** Test-only. */
export function resetAnswerMarksForTest(): void {
  chat = null
  marks = []
}

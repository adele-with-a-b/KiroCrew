import { describe, it, expect, afterEach, beforeEach, vi } from 'vitest'
import type { PreviewFrame } from '../linkPreviewFrames'
import type { ResolvedLinkPreview } from '../linkPreviewRegistry'
import { currentAnsweringMode } from './answeringLayer'
import type { AnsweringMode } from './answeringMode'
import { readAnsweringMessage } from './answeringProtocol'
import { setAnswersPage, type AnswersSendOutcome } from './answersPage'

// The lines the layer says in the chat's live region, as said.
const said = vi.hoisted(() => [] as string[])
vi.mock('../../pages/chat/turnStep', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../pages/chat/turnStep')>()),
  sayStepLine: (line: string) => { said.push(line); return true },
}))

const KEY = 'cards-app:cards'
const provider = { key: KEY, appName: 'cards-app', answering: true, title: 'Answer Cards' } as unknown as ResolvedLinkPreview

let mode: AnsweringMode
let stop: () => void
let clearPage: () => void
let outcome: AnswersSendOutcome
let frame: PreviewFrame

beforeEach(() => {
  said.length = 0
  outcome = { kind: 'sent' }
  const el = document.createElement('iframe')
  document.body.appendChild(el)
  frame = { key: KEY, appName: 'cards-app', el } as unknown as PreviewFrame
  mode = currentAnsweringMode(() => [provider])
  stop = mode.start()
  clearPage = setAnswersPage({ slot: 'chat-7', chatTitle: 'garden-log', send: async () => outcome })
})
afterEach(() => {
  stop()
  clearPage()
  document.body.replaceChildren()
})

/** The card's message, read the way the dashboard reads one. */
function card(op: string, fields: Record<string, unknown> = {}) {
  const msg = readAnsweringMessage({ op, request: 1, ...fields }, 1)
  if (msg) mode.onFrameMessage(frame, msg, op === 'enter' ? { slot: 'chat-7', messages: true } : null, () => {})
}

/** The mode on, two answers handed, and the person's Shift+Enter sends them. */
async function sendTwoAnswers() {
  card('enter', { place: 'Q1a · 1 of 2', keys: [{ key: 'Tab' }] })
  card('hand', { text: '[Q1a] yes. [Q2a] after lunch.', count: 2, rev: mode.state?.lineRev })
  expect(mode.state?.handed?.count).toBe(2)
  await mode.pressSend()
  expect(mode.state).toBeNull()
}

describe('the answering layer’s line when a send ends', () => {
  it('a confirmed send says how many answers were sent', async () => {
    await sendTwoAnswers()
    expect(said.at(-1)).toBe('2 answers sent')
  })

  it('a send whose answer was lost says its delivery is not confirmed, never that the answers were sent', async () => {
    outcome = { kind: 'unconfirmed' }
    await sendTwoAnswers()
    expect(said.at(-1)).toBe('Delivery not confirmed yet.')
    expect(said).not.toContain('2 answers sent')
  })
})

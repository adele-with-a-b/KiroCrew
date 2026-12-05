/** The Needs-you card's tally: which labels a reply holds, and how many of a
 *  row's number its entries draw. */
import { describe, expect, it } from 'vitest'
import { countedLabels, questionLabels, rowEntries } from './needsList'
import type { NeedsMeAsk } from './needsMeCard'

describe('questionLabels', () => {
  it('reads a label opening a line after list, heading or emphasis marks, once per label', () => {
    const text = ['[Q1a] First?', '- [Q1b] Second?', '## [Q1c] Third?', '**[Q1d]** Fourth?', '[Q1a] Again?', 'Not [Q2a] mid-line'].join('\n')
    expect(questionLabels(text).map(l => l.label)).toEqual(['Q1a', 'Q1b', 'Q1c', 'Q1d'])
    expect(questionLabels(text)[0].line).toBe('First?')
  })

  it('skips quote lines and fenced code, and a label that is a link', () => {
    const text = ['> [Q1a] quoted', '```', '[Q1b] code', '```', '~~~~', '[Q1c] code', '~~~~', '[Q1d](https://example.invalid) link', '[Q1e] real'].join('\n')
    expect(questionLabels(text).map(l => l.label)).toEqual(['Q1e'])
  })
})

describe('rowEntries', () => {
  const reply: NeedsMeAsk = { kind: 'reply', text: 'Pick one', options: ['A', 'B'] }
  const approval: NeedsMeAsk = { kind: 'approval', requestId: 'r1', requestMid: 'm1', tool: 'Shell', purpose: '', command: 'ls' }
  const form: NeedsMeAsk = { kind: 'form', asker: '', message: 'Fill it', fields: [] }

  it('counts an options reply only when the gateway counts it', () => {
    expect(rowEntries([reply], [], ['options']).counted).toBe(1)
    expect(rowEntries([reply], [], []).counted).toBe(0)
  })

  it('with labels the reply folds into them: one entry per counted label it holds', () => {
    const lines = [{ label: 'Q1a', line: 'One?' }, { label: 'Q1b', line: 'Two?' }, { label: 'Q9z', line: 'Not counted' }]
    const out = rowEntries([reply], lines, ['label:Q1a', 'label:Q1b', 'label:Q2a'])
    expect(out.asks).toEqual([])
    expect(out.labelled.map(l => l.label)).toEqual(['Q1a', 'Q1b'])
    expect(out.counted).toBe(2)
  })

  it('counts approvals up to the gateway ids; a form is drawn, not counted', () => {
    const out = rowEntries([approval, form], [], ['approval:r1'])
    expect(out.asks).toHaveLength(2)
    expect(out.counted).toBe(1)
  })

  it('on a crew root drops its own reply and labels', () => {
    const out = rowEntries([reply, approval], [{ label: 'Q1a', line: 'One?' }], ['label:Q1a', 'approval:r1'], false)
    expect(out.asks).toEqual([approval])
    expect(out.labelled).toEqual([])
    expect(out.counted).toBe(1)
  })

  it('with no ids (an older gateway) every ask the card draws counts', () => {
    expect(rowEntries([approval, reply], [], undefined).counted).toBe(2)
  })

  it('reads labels from the ids, a store repeat included', () => {
    expect(countedLabels(['approval:x', 'label:Q1a', 'label:Q1a#2', 'options'])).toEqual(['Q1a', 'Q1a#2'])
  })
})

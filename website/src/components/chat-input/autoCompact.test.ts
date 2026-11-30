import { describe, expect, it } from 'vitest'
import { harnessManagedNoteBackend } from './autoCompact'

describe('harnessManagedNoteBackend', () => {
  it('names the harness while the session follows the global', () => {
    expect(harnessManagedNoteBackend({ pct: null, agent_pct: null, harness_managed: 'kas', threshold_compacts: true })).toBe('kas')
  })

  it('hides the note once the slider sets an override a threshold acts on', () => {
    expect(harnessManagedNoteBackend({ pct: 20, agent_pct: null, harness_managed: 'kas', threshold_compacts: true })).toBeNull()
  })

  it('hides the note when the agent declares a default a threshold acts on', () => {
    expect(harnessManagedNoteBackend({ pct: null, agent_pct: 30, harness_managed: 'kas', threshold_compacts: true })).toBeNull()
  })

  it('keeps the note with a threshold set where a threshold does not act', () => {
    expect(harnessManagedNoteBackend({ pct: 20, agent_pct: null, harness_managed: 'claude', threshold_compacts: false })).toBe('claude')
    expect(harnessManagedNoteBackend({ pct: null, agent_pct: 30, harness_managed: 'claude', threshold_compacts: false })).toBe('claude')
  })

  it('answers as before the field existed while no engine has said (null) or the server omits it', () => {
    for (const unknown of [{ threshold_compacts: null }, {}]) {
      expect(harnessManagedNoteBackend({ pct: null, agent_pct: null, harness_managed: 'kas', ...unknown })).toBe('kas')
      expect(harnessManagedNoteBackend({ pct: 20, agent_pct: null, harness_managed: 'kas', ...unknown })).toBeNull()
      expect(harnessManagedNoteBackend({ pct: null, agent_pct: 30, harness_managed: 'kas', ...unknown })).toBeNull()
    }
  })

  it('shows nothing for a backend Crew compacts', () => {
    expect(harnessManagedNoteBackend({ pct: null, agent_pct: null, harness_managed: null })).toBeNull()
    expect(harnessManagedNoteBackend(null)).toBeNull()
  })
})

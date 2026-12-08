// A needs-you note's link for a Bot's thread (`/members?member=<Bot>&msg=&mid=`,
// `_link` in `dashboard/needs_you_notes.py`), opened through the note-link road
// (`landOnAskLink`, the desktop and browser click): the window ends on the Members
// page with that Bot selected, and the thread's pane is asked to land on the
// question. The message keys leave the address once read, and the landing is
// handed over until the pane reports it taken.

import { describe, it, expect, vi } from 'vitest'
import { render, act } from '@testing-library/react'
import { MemoryRouter, useLocation, useNavigate, useSearchParams } from 'react-router-dom'

import type { PaneLanding } from '../components/chatPaneJumps'
import { landOnAskLink } from '../pages/chat-sidebar/needsYouLanding'
import { MEMBER_PARAM } from '../pages/members/membersPageModel'
import { useThreadLinkLanding } from '../pages/members/threadLinkLanding'

const LINK = '/members?member=Juniper%20Bot&msg=2027-01-15T07%3A56%3A00.000Z&mid=m-ask'

interface Seen { path: string; landAt: PaneLanding | undefined; taken: (seq: number) => void }

function Probe({ seen, open }: { seen: Seen[]; open: { current: ((path: string) => void) | null } }) {
  const location = useLocation()
  const [params, setSearchParams] = useSearchParams()
  const navigate = useNavigate()
  open.current = navigate
  const { landAt, taken } = useThreadLinkLanding({ search: location.search, memberParam: MEMBER_PARAM, activeName: params.get(MEMBER_PARAM) ?? '', setSearchParams })
  seen.push({ path: location.pathname + location.search, landAt, taken })
  return null
}

function mount(at = '/chat') {
  const seen: Seen[] = []
  const open: { current: ((path: string) => void) | null } = { current: null }
  render(<MemoryRouter initialEntries={[at]}><Probe seen={seen} open={open} /></MemoryRouter>)
  return { seen, open, last: () => seen[seen.length - 1] }
}

describe("a Bot thread's note link lands in that thread, at the question", () => {
  it('opens the Members page on that Bot and asks its pane for the jump', () => {
    const { open, last } = mount()
    const schedule = vi.fn()
    act(() => { landOnAskLink(LINK, path => open.current!(path), schedule) })
    expect(last().path).toBe('/members?member=Juniper+Bot')
    expect(last().landAt).toEqual({ ts: '2027-01-15T07:56:00.000Z', id: 'm-ask', seq: 1 })
    // The chat page's jump offer is for a `sid` link: this one is the thread's own.
    expect(schedule).not.toHaveBeenCalled()
  })

  it('a cold load of the link (a phone push opening a window) lands the same', () => {
    const { last } = mount(LINK)
    expect(last().path).toBe('/members?member=Juniper+Bot')
    expect(last().landAt).toEqual({ ts: '2027-01-15T07:56:00.000Z', id: 'm-ask', seq: 1 })
  })

  it('the same link opened again is a new landing, and another Bot gets none', () => {
    const { open, last } = mount()
    act(() => { landOnAskLink(LINK, path => open.current!(path), () => {}) })
    act(() => { landOnAskLink(LINK, path => open.current!(path), () => {}) })
    expect(last().landAt?.seq).toBe(2)
    act(() => { open.current!('/members?member=Bo') })
    expect(last().landAt).toBeUndefined()
  })

  it('a landing the pane has taken is handed over no more; a newer link held meanwhile is', () => {
    const { open, last } = mount()
    act(() => { landOnAskLink(LINK, path => open.current!(path), () => {}) })
    expect(last().landAt?.seq).toBe(1)
    act(() => { last().taken(1) })
    expect(last().landAt).toBeUndefined()
    // Another Bot opened and this one again: nothing to land on.
    act(() => { open.current!('/members?member=Bo') })
    act(() => { open.current!('/members?member=Juniper+Bot') })
    expect(last().landAt).toBeUndefined()
    // A late report for a landing already replaced keeps the newer one.
    act(() => { landOnAskLink(LINK, path => open.current!(path), () => {}) })
    act(() => { last().taken(1) })
    expect(last().landAt?.seq).toBe(2)
  })
})

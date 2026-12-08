/**
 * The host keys the app's control on the session (`SessionControlHost`'s
 * `key={session.sessionKey}`): one host handed another chat's session mounts
 * the control afresh, so nothing a control holds for one chat is shown in the
 * next.
 *
 * A pane's chat switch cannot show this. Its `openControlIn` gate unmounts the
 * whole host in the switch's own render, and an app's open request is taken
 * only for the chat already on screen (`ChatPane.appControls.test.tsx`, the
 * switch case). So the session is changed here under one mounted host. The
 * app's bundle is stood in by a made-up control that counts its own mounts and
 * keeps the words typed into it in its own state.
 */
import { describe, it, expect, vi, afterEach } from 'vitest'
import type { ReactNode } from 'react'
import { render, screen, fireEvent, waitFor, cleanup } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'

vi.mock('../app-sdk/shared-modules', () => ({}))
vi.mock('../app-sdk', () => ({
  AppApiProvider: ({ children }: { children: ReactNode }) => <>{children}</>,
}))
/** Each mount of the control, with the session it was first handed. */
const mounts = vi.hoisted(() => [] as string[])
vi.mock('../components/appBundleImport', async () => {
  const { useEffect, useState } = await import('react')
  function MadeUpControl({ session }: { session: { sessionKey: string } }) {
    const [typed, setTyped] = useState('')
    const first = useState(session.sessionKey)[0]
    useEffect(() => { mounts.push(first) }, [first])
    return (
      <div data-testid="sc-control" data-session-key={session.sessionKey}>
        <input aria-label="note" value={typed} onChange={e => setTyped(e.target.value)} />
      </div>
    )
  }
  return { importAppBundle: () => Promise.resolve({ default: MadeUpControl }) }
})

import SessionControlHost from '../components/SessionControlHost'
import type { SessionControlContext } from '../components/SessionControlHost'
import type { ResolvedSessionControl } from '../hooks/useSessionControls'

const control: ResolvedSessionControl = {
  key: 'notes-app:questions',
  appName: 'notes-app',
  appDisplayName: 'Notes',
  appVersion: '0.1.0',
  id: 'questions',
  entryPoint: 'dist/questions.mjs',
  label: 'Questions',
  icon: 'Tag',
  allowedApi: [],
  allowedEvents: [],
  statusPath: 'questions-status',
}
const inChat = (slot: string): SessionControlContext => ({ sessionKey: `dashboard:${slot}`, folderId: 'f1', folderName: 'Garden', cwd: '/home/me/garden' })
const anchor = { left: 100, top: 400, width: 40, height: 28, right: 140, bottom: 428, x: 100, y: 400, toJSON: () => ({}) } as DOMRect

const host = (session: SessionControlContext) => (
  <MemoryRouter>
    <SessionControlHost control={control} session={session} anchorRect={anchor} onClose={() => {}} />
  </MemoryRouter>
)
const note = () => screen.getByRole('textbox', { name: 'note' }) as HTMLInputElement

afterEach(() => { cleanup(); mounts.length = 0 })

describe('one host handed another chat\'s session', () => {
  it('mounts the control afresh for that chat: the words typed for the first are gone', async () => {
    const { rerender } = render(host(inChat('chat-41')))
    await waitFor(() => expect(screen.getByTestId('sc-control')).toBeTruthy())
    fireEvent.change(note(), { target: { value: 'for chat-41 only' } })
    expect(note().value).toBe('for chat-41 only')
    rerender(host(inChat('chat-42')))
    await waitFor(() => expect(screen.getByTestId('sc-control').getAttribute('data-session-key')).toBe('dashboard:chat-42'))
    expect(mounts).toEqual(['dashboard:chat-41', 'dashboard:chat-42'])
    expect(note().value).toBe('')
  })
})

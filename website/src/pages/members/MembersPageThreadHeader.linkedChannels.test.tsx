// The Bot thread header mounts the linked-channel chip on the CONFIRMED slot
// only: its rows write, and a roster or cached key can name a session the
// member-thread endpoint refused (#34978).
import { createRef } from 'react'
import { screen, waitFor, within } from '@testing-library/react'
import { createTestStore, renderWithProviders } from '../../test/helpers'
import { MembersPageThreadHeader } from './MembersPageThreadHeader'
import { sseSlots } from '../../store/dashboardSlice'
import { api } from '../../api/client'
import { i18nT } from '../../i18n/t'
import type { ChatSlot, SessionLink } from '../../types'

vi.mock('../../api/client', async importOriginal => {
  const mod = await importOriginal<typeof import('../../api/client')>()
  return { ...mod, api: { ...mod.api, channelTargets: vi.fn() } }
})

const SLOT = 'member-mate.memory-member-mate-zzq'
const noop = () => {}
const SLACK_LINK: SessionLink = { channel: 'slack', label: 'Slack', target: 'D1', binding: 'b-1', direction: 'out', drives_session: true, live: true }

function mount(confirmedSlot: string, { links = [SLACK_LINK], headerInBar = false, onOpenSearch }: {
  links?: SessionLink[]; headerInBar?: boolean; onOpenSearch?: () => void
} = {}) {
  const store = createTestStore()
  store.dispatch(sseSlots([{
    key: SLOT, messages: 0, running: false,
    links,
  } as ChatSlot]))
  const active = { name: 'mate', display_name: 'Mate', slot_key: SLOT, avatar: '' }
  const props = {
    layout: { rosterPinned: false, switcherSlotRef: createRef(), setRosterPin: noop, panelVisible: false, showOpener: true },
    profileCard: {
      pillFaceRef: createRef(), openProfile: noop, requestCloseProfile: noop, togglePanel: noop,
      schedGuardRef: { current: () => Promise.resolve(true) }, schedAtStakeRef: { current: () => false },
    },
    drawers: { rosterDrawerOpen: false, openRosterDrawer: noop, rosterDrawerAvailable: false },
    rosterView: { isRunning: () => false, orderedMembers: [active], toggleStar: noop, starPending: new Set() },
    thread: { activeSlot: SLOT, confirmedSlot, entranceFaceHidden: false },
    threadView: {
      threadHeaderRef: createRef(), setSwitcherOpenRequest: noop, switcherOpenRequest: 0, topbarSlot: null,
      headerInBar, pillActivity: { kind: 'idle', label: '' },
    },
    rosterSignals: { automationOf: () => null, isLoopOn: () => false, signalsOf: () => ({}) },
    profileFlight: { faceFlight: null },
    navigation: { openMember: noop },
    navigate: noop, location: { state: null }, setSearchParams: noop,
    profile: null, openQuick: noop, createHeld: null, active, onOpenSearch,
  }
  return renderWithProviders(<MembersPageThreadHeader {...(props as never)} />, { store })
}

describe('MembersPageThreadHeader linked-channel chip', () => {
  beforeEach(() => {
    vi.mocked(api.channelTargets).mockResolvedValue([] as never)
  })

  it('shows the chip for a confirmed Slack-linked Bot slot', () => {
    mount(SLOT)
    expect(screen.getByTestId('member-linked-channels')).toBeInTheDocument()
  })

  it('shows no chip while the thread holds only the roster or cached key', () => {
    mount('')
    expect(screen.getByTestId('member-thread-header')).toBeInTheDocument()
    expect(screen.queryByTestId('member-linked-channels')).toBeNull()
  })

  // With no channel set up the trail holds Search and the panel opener, wide
  // and in the phone bar alike, and no button to the channel settings.
  for (const headerInBar of [false, true]) {
    it(`with no channel set up, holds Search and the panel opener and no channel settings button (${headerInBar ? 'phone bar' : 'wide header'})`, async () => {
      const { queryClient } = mount(SLOT, { links: [], headerInBar, onOpenSearch: noop })
      await waitFor(() => expect(queryClient.getQueryState(['channel-targets'])?.status).toBe('success'))
      const trail = screen.getByTestId('member-thread-header-trail')
      expect(within(trail).queryByText('Open Messaging Channels')).toBeNull()
      expect(within(trail).queryByTestId('member-set-up-channel')).toBeNull()
      expect(within(trail).queryByTestId('member-linked-channels')).toBeNull()
      expect(within(trail).getAllByRole('button').map(b => b.getAttribute('data-testid'))).toEqual(['member-header-search', 'member-panel-toggle'])
      expect(within(trail).getByRole('button', { name: i18nT('components.chatHistorySearch.open') })).toBeInTheDocument()
    })
  }
})

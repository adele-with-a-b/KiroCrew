/**
 * CrewRulesPane — the Bot editor's Rules section: the one place the owner types
 * a Bot's permanent rules (GET/PUT /api/members/{slug}/rules).
 *
 * The pane resolves the Bot's slug from the members roster by its exact name,
 * reads the rules, and saves them with its own "Save rules" button (the footer
 * "Save changes" never covers it). Every refusal the route can answer has its
 * own plain words, and the typed text survives every failure.
 *
 * i18nT resolves against the real English catalog, so assertions use the real
 * English strings.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest'
import { render, screen, fireEvent, waitFor } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import { ApiError } from '../api/apiError'

const mockApi = vi.hoisted(() => ({
  members: vi.fn(),
  memberRules: vi.fn(),
  saveMemberRules: vi.fn(),
}))
vi.mock('../api/client', () => ({ api: mockApi }))

import CrewRulesPane from '../components/crew/CrewRulesPane'

const RULES = 'Answer in plain words.\nAsk me before you send anything.'
const ROSTER = [
  { name: 'kirocrew', slug: 'kirocrew' },
  { name: 'Reading Helper', slug: 'reading-helper' },
]

function refusal(status: number, code: string): ApiError {
  return new ApiError(status, code, JSON.stringify({ error: code, code }))
}

beforeEach(() => {
  vi.clearAllMocks()
  mockApi.members.mockResolvedValue({ members: ROSTER })
  mockApi.memberRules.mockResolvedValue({ slug: 'reading-helper', rules: RULES, max_chars: 4000 })
  mockApi.saveMemberRules.mockResolvedValue({ slug: 'reading-helper', ok: true })
})

function renderPane(props?: { onDirtyChange?: (dirty: boolean) => void; disabled?: boolean }) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(
    <QueryClientProvider client={qc}>
      <CrewRulesPane member="Reading Helper" name="Reading Helper" onDirtyChange={props?.onDirtyChange} disabled={props?.disabled} />
    </QueryClientProvider>,
  )
}

const box = () => screen.getByRole('textbox', { name: 'Rules for Reading Helper' })
const saveBtn = () => screen.getByTestId('next-rules-save')

/** Waits for the stored rules to fill the box, so later reads see the loaded pane. */
async function loaded(text = RULES) {
  await waitFor(() => expect(box()).toHaveValue(text))
  await waitFor(() => expect(box()).toBeEnabled())
}

describe('CrewRulesPane — reading', () => {
  it('reads the rules by the slug the roster gives the exact name', async () => {
    renderPane()
    await loaded()
    expect(mockApi.memberRules).toHaveBeenCalledWith('reading-helper', 'Reading Helper')
    expect(screen.getByTestId('next-rules-frame')).toHaveTextContent(
      'Standing instructions Reading Helper follows in every chat and every task it is given. Only you can change them: the bot reads them but cannot edit them. This box saves on its own; the footer “Save changes” does not cover it.',
    )
    expect(screen.getByText('Rules for Reading Helper')).toBeInTheDocument()
    expect(screen.getByTestId('next-rules-count')).toHaveTextContent(`${[...RULES].length} of 4,000 characters`)
    expect(screen.getByTestId('next-rules-note')).toHaveTextContent('To remove every rule, empty the box and save.')
    expect(saveBtn()).toHaveTextContent('Save rules')
    expect(saveBtn()).toBeEnabled()
  })

  it('shows the empty state with its example placeholder', async () => {
    mockApi.memberRules.mockResolvedValue({ slug: 'reading-helper', rules: '', max_chars: 4000 })
    renderPane()
    await loaded('')
    expect(box()).toHaveAttribute('placeholder', 'One instruction per line. For example:\nAnswer in plain words.\nAsk me before you send anything on my behalf.')
    expect(screen.getByTestId('next-rules-note')).toHaveTextContent('No rules yet.')
    expect(screen.getByTestId('next-rules-count')).toHaveTextContent('0 of 4,000 characters')
    // Empty is a legal save (it clears), so the button stays on.
    expect(saveBtn()).toBeEnabled()
  })

  it('names a read failure and keeps the box shut until a read succeeds', async () => {
    mockApi.memberRules.mockRejectedValue(new TypeError('Failed to fetch'))
    renderPane()
    expect(await screen.findByText(/Couldn’t read the rules/)).toBeInTheDocument()
    expect(box()).toBeDisabled()
    expect(saveBtn()).toBeDisabled()
  })

  it('lets the owner repair rules the gateway cannot read', async () => {
    mockApi.memberRules.mockRejectedValue(refusal(500, 'rules_unreadable'))
    renderPane()
    expect(await screen.findByText('The saved rules can’t be read. To repair them, type new rules or empty the box, then save.')).toBeInTheDocument()
    await waitFor(() => expect(box()).toBeEnabled())
    expect(box()).toHaveValue('')
  })
})

describe('CrewRulesPane — saving', () => {
  it('saves the typed text under the slug and exact name, then reads back', async () => {
    const dirty = vi.fn()
    renderPane({ onDirtyChange: dirty })
    await loaded()
    fireEvent.change(box(), { target: { value: 'Answer in French.' } })
    await waitFor(() => expect(dirty).toHaveBeenLastCalledWith(true))
    mockApi.memberRules.mockResolvedValue({ slug: 'reading-helper', rules: 'Answer in French.', max_chars: 4000 })
    fireEvent.click(saveBtn())
    await waitFor(() => expect(mockApi.saveMemberRules).toHaveBeenCalledWith('reading-helper', 'Reading Helper', 'Answer in French.'))
    await waitFor(() => expect(saveBtn()).toHaveTextContent('Saved'))
    await waitFor(() => expect(dirty).toHaveBeenLastCalledWith(false))
    await waitFor(() => expect(mockApi.memberRules).toHaveBeenCalledTimes(2))
    expect(box()).toHaveValue('Answer in French.')
  })

  it('says Saving… and holds the button while the save runs', async () => {
    let finish: (v: unknown) => void = () => {}
    mockApi.saveMemberRules.mockReturnValue(new Promise(r => { finish = r }))
    renderPane()
    await loaded()
    fireEvent.change(box(), { target: { value: 'Be brief.' } })
    fireEvent.click(saveBtn())
    await waitFor(() => expect(saveBtn()).toHaveTextContent('Saving…'))
    expect(saveBtn()).toBeDisabled()
    finish({ slug: 'reading-helper', ok: true })
    await waitFor(() => expect(saveBtn()).toHaveTextContent('Saved'))
  })

  it('clears every rule when the emptied box is saved', async () => {
    renderPane()
    await loaded()
    fireEvent.change(box(), { target: { value: '' } })
    expect(screen.getByTestId('next-rules-note')).toHaveTextContent('To remove every rule, empty the box and save.')
    fireEvent.click(saveBtn())
    await waitFor(() => expect(mockApi.saveMemberRules).toHaveBeenCalledWith('reading-helper', 'Reading Helper', ''))
  })

  it('refuses an over-limit text before sending it, and says by how much', async () => {
    renderPane()
    await loaded()
    fireEvent.change(box(), { target: { value: 'x'.repeat(4012) } })
    expect(screen.getByText('Too long by 12 characters, so it can’t be saved. Shorten it to 4,000 or fewer. Nothing has been cut.')).toBeInTheDocument()
    expect(screen.getByTestId('next-rules-count')).toHaveTextContent('4,012 of 4,000 characters')
    expect(screen.getByTestId('next-rules-count')).toHaveClass('text-danger')
    expect(box()).toHaveClass('border-danger')
    expect(saveBtn()).toBeDisabled()
    fireEvent.click(saveBtn())
    expect(mockApi.saveMemberRules).not.toHaveBeenCalled()
    // Nothing is cut from what was typed.
    expect(box()).toHaveValue('x'.repeat(4012))
  })

  it('uses the one-character form for a text one over', async () => {
    renderPane()
    await loaded()
    fireEvent.change(box(), { target: { value: 'x'.repeat(4001) } })
    expect(screen.getByText('Too long by 1 character, so it can’t be saved. Shorten it to 4,000 or fewer. Nothing has been cut.')).toBeInTheDocument()
  })

  it('counts characters as the gateway does, not UTF-16 units', async () => {
    renderPane()
    await loaded()
    // 4,000 emoji are 8,000 UTF-16 units but 4,000 characters to the gateway.
    fireEvent.change(box(), { target: { value: '🙂'.repeat(4000) } })
    expect(screen.getByTestId('next-rules-count')).toHaveTextContent('4,000 of 4,000 characters')
    expect(saveBtn()).toBeEnabled()
  })
})

describe('CrewRulesPane — refusals keep the text and say why', () => {
  const cases: [string, unknown, string][] = [
    ['no answer', new TypeError('Failed to fetch'), 'Couldn’t save the rules: Kiro Crew didn’t answer. Your text is still here; try “Save rules” again.'],
    ['a write failure', refusal(500, 'rules_write_failed'), 'Couldn’t save the rules: Kiro Crew didn’t answer. Your text is still here; try “Save rules” again.'],
    ['two Bots share the short form', refusal(409, 'rules_slug_ambiguous'), 'Couldn’t save the rules: another bot’s name shortens to the same one as this bot’s, and the two would share one set of rules. Rename one of them, then save again. Your text is still here.'],
    ['not the owner', refusal(403, 'owner_only'), 'Only the owner of this Kiro Crew can change a bot’s rules. Your text is still here.'],
    ['the Bot is gone', refusal(404, 'member_not_found'), 'Couldn’t save the rules: this bot no longer exists. Your text is still here.'],
    ['a character that cannot be stored', refusal(400, 'rules_not_encodable'), 'Couldn’t save the rules: the text holds a character that can’t be stored. Remove it, then save again. Your text is still here.'],
    ['the gateway counts it too long', refusal(400, 'rules_too_long'), 'Couldn’t save the rules: Kiro Crew counts them as over 4,000 characters. Shorten them, then save again. Nothing has been cut.'],
  ]
  for (const [label, err, words] of cases) {
    it(`says so for ${label}`, async () => {
      mockApi.saveMemberRules.mockRejectedValue(err)
      const dirty = vi.fn()
      renderPane({ onDirtyChange: dirty })
      await loaded()
      fireEvent.change(box(), { target: { value: 'Be brief.' } })
      fireEvent.click(saveBtn())
      expect(await screen.findByText(words)).toBeInTheDocument()
      expect(box()).toHaveValue('Be brief.')
      expect(dirty).toHaveBeenLastCalledWith(true)
      expect(saveBtn()).toHaveTextContent('Save rules')
    })
  }

  it('drops the failure words once the text changes again', async () => {
    mockApi.saveMemberRules.mockRejectedValue(new TypeError('Failed to fetch'))
    renderPane()
    await loaded()
    fireEvent.change(box(), { target: { value: 'Be brief.' } })
    fireEvent.click(saveBtn())
    expect(await screen.findByText(/didn’t answer/)).toBeInTheDocument()
    fireEvent.change(box(), { target: { value: 'Be briefer.' } })
    await waitFor(() => expect(screen.queryByText(/didn’t answer/)).toBeNull())
  })
})

describe('CrewRulesPane — the slug', () => {
  it('says the bot is gone when the roster does not list its name', async () => {
    mockApi.members.mockResolvedValue({ members: [{ name: 'kirocrew', slug: 'kirocrew' }] })
    renderPane()
    expect(await screen.findByText(/this bot no longer exists/)).toBeInTheDocument()
    expect(mockApi.memberRules).not.toHaveBeenCalled()
    expect(box()).toBeDisabled()
  })
})

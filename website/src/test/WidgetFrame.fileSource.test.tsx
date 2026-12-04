/**
 * A widget whose page is a file on the host: `<mcwidget title="…" src="/abs/page.html"></mcwidget>`.
 *
 * The reply holds the path only. The frame builds its shell as for any widget,
 * with the file-page slot where the html goes, and asks the gateway to mint the
 * document from the path (`POST /api/sandbox-doc/file`), so the page's text never
 * passes through the dashboard's own state. A refusal is shown in words, and the
 * road back is the one every widget has: an action pre-fills the composer.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import WidgetFrame from '../components/WidgetFrame'
import { ThemeProvider } from '../hooks/useTheme'
import { api, ApiError } from '../api/client'
import { i18nT } from '../i18n/t'
import { FILE_PAGE_SLOT } from '../lib/widgetFileSource'
import { parseBlocks } from '../hooks/useBlockAssembler'

const PAGE = '/tmp/pages/votes.html'

let queryClient: QueryClient
const wrap = (ui: ReactNode) =>
  render(
    <QueryClientProvider client={queryClient}>
      <ThemeProvider>{ui}</ThemeProvider>
    </QueryClientProvider>,
  )

function refusal(code: string, status: number): ApiError {
  return new ApiError(status, 'refused', JSON.stringify({ error: 'refused', code }))
}

beforeEach(() => {
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  localStorage.clear()
  vi.spyOn(api, 'sandboxDocUrl').mockResolvedValue({ url: '/sandbox-doc/inline/tok' })
  vi.spyOn(api, 'sandboxDocFromFile').mockResolvedValue({ url: '/sandbox-doc/file/tok' })
  vi.spyOn(api, 'artifact').mockRejectedValue(new ApiError(404, 'Not found'))
  // @ts-expect-error test shim
  window.ResizeObserver = window.ResizeObserver ?? class { observe() {} unobserve() {} disconnect() {} }
})

afterEach(() => {
  vi.restoreAllMocks()
  queryClient.clear()
})

describe('a reply names its widget page by path', () => {
  it('parses src from the open tag, with an empty body', () => {
    const blocks = parseBlocks(`Vote below.\n\n<mcwidget title="Votes" src="${PAGE}"></mcwidget>\n`, false)
    const widget = blocks.find((b) => b.type === 'widget')
    expect(widget?.src).toBe(PAGE)
    expect(widget?.content).toBe('')
    expect(widget?.language).toBe('Votes')
  })

  it('a widget without src has none', () => {
    const blocks = parseBlocks('<mcwidget title="T"><p>hi</p></mcwidget>', false)
    expect(blocks.find((b) => b.type === 'widget')?.src).toBeUndefined()
  })
})

describe('WidgetFrame with a file page', () => {
  it('mints from the path with the shell holding the slot, never through the inline mint', async () => {
    const { container } = wrap(<WidgetFrame html="" src={PAGE} title="Votes" />)
    await waitFor(() => expect(api.sandboxDocFromFile).toHaveBeenCalled())
    const [shell, path] = vi.mocked(api.sandboxDocFromFile).mock.calls[0]
    expect(path).toBe(PAGE)
    expect(shell.split(FILE_PAGE_SLOT)).toHaveLength(2)
    // The same frame wrapper as an inline widget: its CSP and its action helper.
    expect(shell).toContain('Content-Security-Policy')
    expect(shell).toContain('mc-widget-action')
    expect(api.sandboxDocUrl).not.toHaveBeenCalled()
    const iframe = await waitFor(() => {
      const el = container.querySelector('iframe')
      if (!el) throw new Error('no frame')
      return el
    })
    expect(iframe.getAttribute('sandbox')).toBe('allow-scripts')
    expect(iframe.getAttribute('src')).toBe('/sandbox-doc/file/tok')
  })

  it('offers no save, download or new-tab copy: the dashboard holds no copy of the page', async () => {
    const { queryByRole } = wrap(<WidgetFrame html="" src={PAGE} title="Votes" />)
    await waitFor(() => expect(api.sandboxDocFromFile).toHaveBeenCalled())
    expect(queryByRole('button', { name: i18nT('components.widgetFrame.download_as_html') })).toBeNull()
    expect(queryByRole('button', { name: i18nT('components.widgetFrame.open_in_new_tab') })).toBeNull()
    expect(queryByRole('button', { name: /star|save as artifact|remove artifact/i })).toBeNull()
  })

  it.each([
    ['missing', 404],
    ['not_allowed', 403],
    ['too_large', 413],
    ['not_page', 415],
  ])('a %s refusal is shown in words', async (code, status) => {
    vi.mocked(api.sandboxDocFromFile).mockRejectedValue(refusal(code, status))
    const { findByText } = wrap(<WidgetFrame html="" src={PAGE} title="Votes" />)
    expect(await findByText(i18nT(`components.widgetFrame.file_page.${code}`, { path: PAGE }))).toBeInTheDocument()
  })

  it('a refusal it has no words for falls back to the frame’s own notice', async () => {
    vi.mocked(api.sandboxDocFromFile).mockRejectedValue(refusal('stash_full', 503))
    const { findByText } = wrap(<WidgetFrame html="" src={PAGE} title="Votes" />)
    expect(await findByText(i18nT('components.widgetFrame.could_not_render'))).toBeInTheDocument()
  })

  it('an action from the page pre-fills the composer, as for any widget', async () => {
    const { container } = wrap(<WidgetFrame html="" src={PAGE} title="Votes" />)
    const iframe = await waitFor(() => {
      const el = container.querySelector('iframe')
      if (!el) throw new Error('no frame')
      return el
    })
    const events: CustomEvent[] = []
    const listener = (e: Event) => events.push(e as CustomEvent)
    window.addEventListener('mc-widget-send', listener)
    window.dispatchEvent(new MessageEvent('message', {
      data: { type: 'mc-widget-action', action: 'send_votes', payload: { formData: { 'row-01': 'yes' } } },
      source: iframe.contentWindow,
    }))
    await waitFor(() => expect(events).toHaveLength(1))
    window.removeEventListener('mc-widget-send', listener)
    expect(events[0].detail.text).toBe('[UI] send_votes: {"formData":{"row-01":"yes"}}')
  })
})

/**
 * A widget whose page is a file on the host: `<mcwidget title="…" src="/abs/page.html"></mcwidget>`.
 *
 * The reply holds the path only. The frame reads the page as text through the
 * file viewer's route (`GET /api/file-html`, `api.filePageText`), then builds
 * and mints it exactly as an inline widget's html (`buildSrcdoc`, then
 * `POST /api/sandbox-doc`). A refusal is shown in words, and the road back is
 * the one every widget has: an action pre-fills the composer.
 */
import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest'
import { render, waitFor } from '@testing-library/react'
import type { ReactNode } from 'react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import WidgetFrame from '../components/WidgetFrame'
import { ThemeProvider } from '../hooks/useTheme'
import { api, ApiError } from '../api/client'
import { i18nT } from '../i18n/t'
import { SANDBOX_DOC_MAX_CHARS } from '../lib/widgetFileSource'
import { HEIGHT_REPORTER_BODY } from '../lib/widgetHeightReporter'
import { parseBlocks } from '../hooks/useBlockAssembler'

const PAGE = '/tmp/pages/votes.html'
const PAGE_TEXT = '<form><p>row one quillfen</p><button data-action="send_votes">Send votes</button></form>'

let queryClient: QueryClient
const tree = (ui: ReactNode) => (
  <QueryClientProvider client={queryClient}>
    <ThemeProvider>{ui}</ThemeProvider>
  </QueryClientProvider>
)
const wrap = (ui: ReactNode) => render(tree(ui))

/** What `api.filePageText` rejects with for one of the route's refusals. */
function refusal(status: number, code = ''): ApiError {
  return new ApiError(status, 'refused', JSON.stringify(code ? { error: 'refused', code } : { error: 'refused' }))
}

function mintedDoc(): Document {
  const [srcdoc] = vi.mocked(api.sandboxDocUrl).mock.calls[0]
  return new DOMParser().parseFromString(srcdoc, 'text/html')
}

beforeEach(() => {
  queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } })
  localStorage.clear()
  vi.spyOn(api, 'sandboxDocUrl').mockResolvedValue({ url: '/sandbox-doc/doc/tok' })
  vi.spyOn(api, 'filePageText').mockResolvedValue(PAGE_TEXT)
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
  it('reads the page through the viewer route, then mints it through the inline widget’s own build', async () => {
    const { container } = wrap(<WidgetFrame html="" src={PAGE} title="Votes" />)
    await waitFor(() => expect(api.sandboxDocUrl).toHaveBeenCalledTimes(1))
    expect(vi.mocked(api.filePageText).mock.calls[0][0]).toBe(PAGE)
    const [srcdoc] = vi.mocked(api.sandboxDocUrl).mock.calls[0]
    expect(srcdoc).toContain('row one quillfen')
    // The same frame wrapper as an inline widget: its CSP and its action helper.
    expect(srcdoc).toContain('Content-Security-Policy')
    expect(srcdoc).toContain('mc-widget-action')
    const iframe = await waitFor(() => {
      const el = container.querySelector('iframe')
      if (!el) throw new Error('no frame')
      return el
    })
    expect(iframe.getAttribute('sandbox')).toBe('allow-scripts')
    expect(iframe.getAttribute('src')).toBe('/sandbox-doc/doc/tok')
  })

  it('a page with an unclosed tag cannot swallow the shell’s own scripts', async () => {
    vi.mocked(api.filePageText).mockResolvedValue('<p>pick one</p><textarea name="why">')
    wrap(<WidgetFrame html="" src={PAGE} title="Votes" />)
    await waitFor(() => expect(api.sandboxDocUrl).toHaveBeenCalledTimes(1))
    const doc = mintedDoc()
    expect([...doc.scripts].some((s) => s.textContent === HEIGHT_REPORTER_BODY)).toBe(true)
    const area = doc.querySelector('textarea')
    expect(area).not.toBeNull()
    expect(area!.textContent).toBe('')
  })

  it('offers no save, download or new-tab copy, and probes no artifact', async () => {
    const { queryByRole } = wrap(<WidgetFrame html="" src={PAGE} title="Votes" messageTs="1700000000.1" slug="votes" />)
    await waitFor(() => expect(api.sandboxDocUrl).toHaveBeenCalled())
    expect(queryByRole('button', { name: i18nT('components.widgetFrame.download_as_html') })).toBeNull()
    expect(queryByRole('button', { name: i18nT('components.widgetFrame.open_in_new_tab') })).toBeNull()
    expect(queryByRole('button', { name: /star|save as artifact|remove artifact/i })).toBeNull()
    expect(api.artifact).not.toHaveBeenCalled()
  })

  it.each([
    [404, '', 'missing'],
    [403, '', 'not_allowed'],
    [400, '', 'not_allowed'],
    [400, 'not_html', 'not_page'],
    [413, 'file_too_large', 'too_large'],
    [415, 'binary', 'not_page'],
  ])('the route’s %i %s is shown as %s, and nothing is minted', async (status, code, words) => {
    vi.mocked(api.filePageText).mockRejectedValue(refusal(status, code))
    const { findByText } = wrap(<WidgetFrame html="" src={PAGE} title="Votes" />)
    expect(await findByText(i18nT(`components.widgetFrame.file_page.${words}`, { path: PAGE }))).toBeInTheDocument()
    expect(api.sandboxDocUrl).not.toHaveBeenCalled()
  })

  it('a busy read, or a lapsed session, falls back to the frame’s own notice', async () => {
    vi.mocked(api.filePageText)
      .mockRejectedValueOnce(refusal(503, 'file_busy'))
      .mockRejectedValueOnce(new ApiError(403, 'session expired', '', true))
    const first = wrap(<WidgetFrame html="" src={PAGE} title="Votes" />)
    expect(await first.findByText(i18nT('components.widgetFrame.could_not_render'))).toBeInTheDocument()
    first.unmount()
    const second = wrap(<WidgetFrame html="" src={PAGE} title="Votes" />)
    expect(await second.findByText(i18nT('components.widgetFrame.could_not_render'))).toBeInTheDocument()
  })

  it('Retry reads the file again, and shows the page once it is there', async () => {
    vi.mocked(api.filePageText).mockRejectedValueOnce(refusal(404))
    const { findByText, findByRole } = wrap(<WidgetFrame html="" src={PAGE} title="Votes" />)
    await findByText(i18nT('components.widgetFrame.file_page.missing', { path: PAGE }))
    ;(await findByRole('button', { name: i18nT('components.widgetFrame.retry') })).click()
    await waitFor(() => expect(api.sandboxDocUrl).toHaveBeenCalledTimes(1))
    expect(api.filePageText).toHaveBeenCalledTimes(2)
  })

  it('a path that is not absolute is refused in words, with no request', async () => {
    vi.mocked(api.filePageText).mockRestore()
    const fetchSpy = vi.spyOn(globalThis, 'fetch')
    const { findByText } = wrap(<WidgetFrame html="" src="pages/votes.html" title="Votes" />)
    expect(await findByText(i18nT('components.widgetFrame.file_page.not_allowed', { path: 'pages/votes.html' }))).toBeInTheDocument()
    // Other parts of the page read the gateway too; none reads the file route.
    expect(fetchSpy.mock.calls.filter(([url]) => String(url).includes('/api/file-html'))).toEqual([])
    expect(api.sandboxDocUrl).not.toHaveBeenCalled()
  })

  it('a page too long for one minted document is refused in words before the mint', async () => {
    vi.mocked(api.filePageText).mockResolvedValue('<p>' + 'a'.repeat(SANDBOX_DOC_MAX_CHARS) + '</p>')
    const { findByText } = wrap(<WidgetFrame html="" src={PAGE} title="Votes" />)
    expect(await findByText(i18nT('components.widgetFrame.file_page.too_large', { path: PAGE }))).toBeInTheDocument()
    expect(api.sandboxDocUrl).not.toHaveBeenCalled()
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

describe('an inline widget', () => {
  it('is not minted again when only the chat it sits in is named anew', async () => {
    const { rerender } = wrap(<WidgetFrame html="<p>hi</p>" title="T" slotKey="chat-a" />)
    await waitFor(() => expect(api.sandboxDocUrl).toHaveBeenCalledTimes(1))
    rerender(tree(<WidgetFrame html="<p>hi</p>" title="T" slotKey="chat-b" />))
    await new Promise((r) => setTimeout(r, 30))
    expect(api.sandboxDocUrl).toHaveBeenCalledTimes(1)
    expect(api.filePageText).not.toHaveBeenCalled()
  })
})

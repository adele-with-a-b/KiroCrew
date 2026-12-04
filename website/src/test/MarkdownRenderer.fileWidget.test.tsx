/**
 * A `<mcwidget>` that names its page with `src` goes to the widget frame with that
 * path, even with its empty body: an empty body would otherwise read as a
 * markdown widget and draw nothing.
 */
import { describe, it, expect, vi } from 'vitest'
import { render } from '@testing-library/react'
import { QueryClient, QueryClientProvider } from '@tanstack/react-query'
import type { ReactElement } from 'react'

vi.mock('../hooks/useBranding', () => ({
  useBranding: () => ({ botName: 'Test', avatar: '', directLocal: true }),
}))
vi.mock('../components/WidgetFrame', () => ({
  default: ({ title, src, html }: { title?: string; src?: string; html: string }) => (
    <div data-testid="widget-frame" data-src={src ?? ''} data-html={html}>{title}</div>
  ),
}))
vi.mock('../api/client', () => ({
  ApiError: class ApiError extends Error { status = 0 },
  api: { artifact: vi.fn(), createArtifact: vi.fn(), setArtifactPinned: vi.fn() },
}))

import MarkdownRenderer from '../components/MarkdownRenderer'

function renderWithQuery(ui: ReactElement) {
  const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } })
  return render(<QueryClientProvider client={qc}>{ui}</QueryClientProvider>)
}

describe('a widget with a file page', () => {
  it('renders the frame with the path, not a markdown widget', () => {
    const content = 'Vote below.\n\n<mcwidget title="Votes" src="/tmp/pages/votes.html"></mcwidget>\n'
    const { getByTestId, queryByTestId } = renderWithQuery(<MarkdownRenderer content={content} />)
    const frame = getByTestId('widget-frame')
    expect(frame).toHaveAttribute('data-src', '/tmp/pages/votes.html')
    expect(frame).toHaveAttribute('data-html', '')
    expect(frame.textContent).toBe('Votes')
    expect(queryByTestId('markdown-widget')).toBeNull()
  })
})

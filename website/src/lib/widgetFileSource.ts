/**
 * A widget whose page is a file on the host: `<mcwidget title="…" src="/abs/page.html"></mcwidget>`.
 *
 * The reply holds the path only. The frame reads the page as text through the
 * file viewer's own route (`GET /api/file-html`, `api.filePageText`: the viewer's
 * confinement, credential pass and caps), then builds and mints it exactly as an
 * inline widget's html (`buildSrcdoc`, `POST /api/sandbox-doc`): the same parse
 * and re-serialize, the same sandbox and CSP. The text is held in the frame's
 * own memory only (hooks/useFilePage.ts): nothing here saves, caches or copies it.
 */
import { apiErrorCode } from '../api/apiError'
import { i18nT } from '../i18n/t'

/** Why a file page is not shown, in words of its own. */
export type FilePageRefusal = 'missing' | 'not_allowed' | 'too_large' | 'not_page'

/** The most characters one minted document may hold: `sandbox_doc._MAX_BYTES`
 *  (8 MiB), which the gateway counts in code points. A JS string's length counts
 *  UTF-16 units, never fewer, so a document under this is never refused for size. */
export const SANDBOX_DOC_MAX_CHARS = 8 * 1024 * 1024

const WORDS: Readonly<Record<FilePageRefusal, (path: string) => string>> = {
  missing: (path) => i18nT('components.widgetFrame.file_page.missing', { path }),
  not_allowed: (path) => i18nT('components.widgetFrame.file_page.not_allowed', { path }),
  too_large: (path) => i18nT('components.widgetFrame.file_page.too_large', { path }),
  not_page: (path) => i18nT('components.widgetFrame.file_page.not_page', { path }),
}

/** The refusal a failed `GET /api/file-html` stands for, or `null` when the
 *  failure says nothing about the page (a lapsed session, a busy or failed read,
 *  a dropped connection): the frame then shows its own notice. */
export function filePageRefusal(error: unknown): FilePageRefusal | null {
  if (typeof error !== 'object' || error === null) return null
  const { status, authRequired } = error as { status?: unknown; authRequired?: unknown }
  if (authRequired === true) return null
  switch (status) {
    case 404:
      return 'missing'
    case 403:
      return 'not_allowed'
    case 400:
      return apiErrorCode(error) === 'not_html' ? 'not_page' : 'not_allowed'
    case 413:
      return 'too_large'
    case 415:
      return 'not_page'
    default:
      return null
  }
}

/** The words for *refusal* of the page at *path*. */
export function filePageRefusalText(refusal: FilePageRefusal, path: string): string {
  return WORDS[refusal](path)
}

/** The height-cache key for a file page: keyed on the path, never on the page. */
export function filePageHeightSeed(path: string): string {
  return `mc-file-page:${path}`
}

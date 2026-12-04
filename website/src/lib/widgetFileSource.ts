/**
 * A widget whose page is a file on the host: `<mcwidget title="…" src="/abs/page.html"></mcwidget>`.
 *
 * The reply holds the path only. The frame builds its shell as for any widget
 * (`buildSrcdoc`), with {@link FILE_PAGE_SLOT} where the html goes, and the
 * gateway reads the file into the slot and mints the document
 * (`POST /api/sandbox-doc/file`, `src/kiro_crew/dashboard/handlers/sandbox_doc_file.py`).
 * The page's text never enters the dashboard's own state, so nothing here can
 * save, cache or copy it.
 */
import { apiErrorCode } from '../api/apiError'
import { i18nT } from '../i18n/t'

/** Where the page goes in the shell. The gateway's `FILE_PAGE_SLOT` is the same
 *  string. A comment, so `buildSrcdoc` keeps it as written and it draws nothing. */
export const FILE_PAGE_SLOT = '<!--mc-file-page-->'

/** The refusals the frame words, by the gateway's `code`. Any other failure shows
 *  the frame's own notice. */
const WORDS: ReadonlyMap<string, (path: string) => string> = new Map([
  ['missing', (path: string) => i18nT('components.widgetFrame.file_page.missing', { path })],
  ['not_allowed', (path: string) => i18nT('components.widgetFrame.file_page.not_allowed', { path })],
  ['too_large', (path: string) => i18nT('components.widgetFrame.file_page.too_large', { path })],
  ['not_page', (path: string) => i18nT('components.widgetFrame.file_page.not_page', { path })],
])

/** The words for a failed mint from *path*, or `null` when the failure has none
 *  of its own (the caller then shows its generic notice). */
export function filePageRefusalText(error: unknown, path: string): string | null {
  const words = WORDS.get(apiErrorCode(error))
  return words ? words(path) : null
}

/** The height-cache key for a file page: keyed on the path, never on the page. */
export function filePageHeightSeed(path: string): string {
  return `mc-file-page:${path}`
}

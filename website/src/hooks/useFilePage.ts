import { useCallback, useEffect, useState } from 'react'
import { api } from '../api/client'
import { filePageRefusal, type FilePageRefusal } from '../lib/widgetFileSource'

/** What a file-page widget's read of its page has come to. */
export interface FilePage {
  /** The page's text, once read. Held in this hook's state only: never a query
   *  cache, never storage, so it lives as long as the frame that shows it. */
  html: string | null
  /** The last read failed. */
  failed: boolean
  /** Why, when the gateway's answer says it in words of its own (lib/widgetFileSource.ts). */
  refusal: FilePageRefusal | null
  /** A read is in flight. */
  pending: boolean
  /** Read again: the file may be there now. */
  retry: () => void
}

/** Read the page of a `<mcwidget src="/abs/page.html">` through the file viewer's
 *  route, once the frame is about to show it (`enabled`), naming the chat it is
 *  shown in (`slot`) so the route's remote-chat guard applies. A new path drops the
 *  old page; a failed retry keeps none, so the refusal is never shown beside a stale page. */
export function useFilePage(path: string | undefined, slot: string | undefined, enabled: boolean): FilePage {
  const [html, setHtml] = useState<string | null>(null)
  const [failed, setFailed] = useState(false)
  const [refusal, setRefusal] = useState<FilePageRefusal | null>(null)
  const [pending, setPending] = useState(false)
  const [attempt, setAttempt] = useState(0)

  useEffect(() => {
    setHtml(null)
    setFailed(false)
    setRefusal(null)
  }, [path])

  useEffect(() => {
    if (!path || !enabled) return
    const abort = new AbortController()
    setPending(true)
    api
      .filePageText(path, slot, abort.signal)
      .then((text) => {
        if (abort.signal.aborted) return
        setPending(false)
        if (text === null) {
          // No URL for this path on the viewer's route: not an absolute path.
          setHtml(null)
          setFailed(true)
          setRefusal('not_allowed')
          return
        }
        setHtml(text)
        setFailed(false)
        setRefusal(null)
      })
      .catch((e: unknown) => {
        if (abort.signal.aborted) return
        setPending(false)
        setHtml(null)
        setFailed(true)
        setRefusal(filePageRefusal(e))
      })
    return () => abort.abort()
  }, [path, slot, enabled, attempt])

  const retry = useCallback(() => setAttempt((n) => n + 1), [])
  return { html, failed, refusal, pending, retry }
}

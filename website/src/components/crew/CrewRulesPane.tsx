import { useEffect, useRef, useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Check } from 'lucide-react'
import { api } from '../../api/client'
import { apiErrorCode } from '../../api/apiError'
import { memberRulesQueryKey, membersRosterQuery } from '../../api/membersQuery'
import { Btn, Card, CardTitle } from '../ui'
import ErrorNotice from '../ErrorNotice'
import { useIsMobile } from '../../hooks/useIsMobile'
import { i18nT } from '../../i18n/t'
import { fmtNumber } from '../../i18n/format'

/** The gateway's `MEMBER_RULES_MAX_CHARS`, until the read answers its own `max_chars`. */
const RULES_MAX_CHARS = 4000

/** Characters as the gateway counts them (Python `len`): code points, not UTF-16 units. */
const charCount = (text: string) => [...text].length

/** True for a failure where the gateway gave no answer of its own: a dropped
 *  link, or a 5xx. */
const noAnswer = (e: unknown) => {
  const status = (e as { status?: unknown } | null)?.status
  return typeof status !== 'number' || status >= 500
}

function saveRefusal(e: unknown, max: number): string {
  switch (apiErrorCode(e)) {
    case 'rules_slug_ambiguous': return i18nT('crewEditorNext.rules_save_ambiguous')
    case 'owner_only': return i18nT('crewEditorNext.rules_save_owner_only')
    case 'member_not_found': return i18nT('crewEditorNext.rules_save_not_found')
    case 'rules_not_encodable': return i18nT('crewEditorNext.rules_save_not_encodable')
    case 'rules_too_long': return i18nT('crewEditorNext.rules_save_server_too_long', { max: fmtNumber(max) })
  }
  if (noAnswer(e)) return i18nT('crewEditorNext.rules_save_failed')
  return i18nT('crewEditorNext.rules_save_refused', { reason: e instanceof Error ? e.message : String(e) })
}

function readRefusal(e: unknown): string {
  if (apiErrorCode(e) === 'member_not_found') return i18nT('crewEditorNext.rules_read_not_found')
  if (noAnswer(e)) return i18nT('crewEditorNext.rules_read_failed')
  return i18nT('crewEditorNext.rules_read_refused', { reason: e instanceof Error ? e.message : String(e) })
}

/** A Bot's permanent rules, in the Bot editor's Rules section: the one place the
 *  owner writes them (`GET`/`PUT /api/members/{slug}/rules`). They are
 *  instructions the Bot follows, not a policy anything enforces.
 *
 *  `member` is the exact crew name the route checks; the slug comes from the
 *  members roster, because slugs are lossy. The box saves on its own button, so
 *  its draft is local state like the memory cards': `onDirtyChange` tells the
 *  editor a draft is live, and the editor keeps the pane mounted while it is. */
export default function CrewRulesPane({ member, name, onDirtyChange, disabled }: {
  member: string
  /** What the Bot is shown as: its display name, else its name. */
  name: string
  onDirtyChange?: (dirty: boolean) => void
  disabled?: boolean
}) {
  const queryClient = useQueryClient()
  const narrow = useIsMobile()
  const roster = useQuery(membersRosterQuery)
  const slug = roster.data?.find(row => row.name === member)?.slug ?? ''
  const key = memberRulesQueryKey(slug, member)
  const rules = useQuery({
    queryKey: key,
    queryFn: () => api.memberRules(slug, member),
    enabled: !!slug,
  })

  /** The owner's text since the last load, or null while untouched, so a
   *  background refetch can update an untouched box without racing the typing. */
  const [draft, setDraft] = useState<string | null>(null)
  const dirtySignal = useRef(onDirtyChange)
  dirtySignal.current = onDirtyChange
  useEffect(() => { dirtySignal.current?.(draft !== null) }, [draft])
  useEffect(() => () => dirtySignal.current?.(false), [])
  const [saved, setSaved] = useState(false)
  const savedTimer = useRef<ReturnType<typeof setTimeout> | null>(null)
  useEffect(() => () => { if (savedTimer.current) clearTimeout(savedTimer.current) }, [])

  const save = useMutation({
    mutationFn: (text: string) => api.saveMemberRules(slug, member, text),
    onSuccess: (_result, text) => {
      // Clear the draft only while it is still what was saved: typing goes on
      // during the request, and those keystrokes are not saved yet.
      setDraft(prev => (prev === text ? null : prev))
      queryClient.setQueryData(key, (old: typeof rules.data) => (old ? { ...old, rules: text } : old))
      setSaved(true)
      if (savedTimer.current) clearTimeout(savedTimer.current)
      savedTimer.current = setTimeout(() => setSaved(false), 2000)
      void queryClient.invalidateQueries({ queryKey: key })
    },
  })

  const unreadable = apiErrorCode(rules.error) === 'rules_unreadable'
  // Rules the gateway cannot read can still be replaced: that is the route's
  // documented repair, so the box opens empty with the words saying so.
  const editable = !disabled && (rules.isSuccess || unreadable)
  const stored = rules.data?.rules ?? ''
  const value = draft ?? stored
  const max = rules.data?.max_chars ?? RULES_MAX_CHARS
  const count = charCount(value)
  const over = count - max
  const title = i18nT('crewEditorNext.rules_title', { name })

  const readError = roster.isSuccess && !slug
    ? i18nT('crewEditorNext.rules_read_not_found')
    : roster.error ? readRefusal(roster.error)
    : unreadable ? i18nT('crewEditorNext.rules_unreadable')
    : rules.error ? readRefusal(rules.error)
    : null
  const saveError = over > 0
    ? i18nT('crewEditorNext.rules_too_long', { count: over, n: fmtNumber(over), max: fmtNumber(max) })
    : save.error ? saveRefusal(save.error, max) : null

  return (
    <div className="flex flex-col gap-4" style={{ maxWidth: 720 }}>
      <p className="m-0 text-[12px] text-muted" data-testid="next-rules-frame">
        {i18nT('crewEditorNext.rules_frame', { name })}
      </p>
      <Card>
        <CardTitle>
          {title}{' '}
          <Btn
            disabled={!editable || save.isPending || over > 0}
            onClick={() => save.mutate(value)}
            data-testid="next-rules-save"
          >
            {save.isPending
              ? i18nT('crewEditorNext.rules_saving')
              : saved && draft === null
                ? <><Check className="lucide-inline" /> {i18nT('pages.overview.memoryTab.saved')}</>
                : i18nT('crewEditorNext.rules_save')}
          </Btn>
        </CardTitle>
        {/* No hand-off: the rules draft in this box is unsaved, and the agent hand-off navigates away from the editor. */}
        <ErrorNotice
          className="mb-3"
          impact="partial"
          message={readError}
          askAgent={false}
          testId="next-rules-read-error"
          actions={readError && !unreadable && !(roster.isSuccess && !slug) ? (
            <Btn onClick={() => { void (roster.error ? roster.refetch() : rules.refetch()) }}>
              {i18nT('crewEditorNext.rules_read_again')}
            </Btn>
          ) : undefined}
        />
        <textarea
          aria-label={title}
          disabled={!editable}
          className={`w-full bg-bg-elevated border ${over > 0 ? 'border-danger' : 'border-border'} rounded-md p-3 text-text text-sm font-body outline-hidden resize-y leading-relaxed transition-colors focus-ring`}
          rows={narrow ? 5 : 9}
          value={value}
          onChange={e => {
            setDraft(e.target.value)
            if (save.isError) save.reset()
          }}
          placeholder={i18nT('crewEditorNext.rules_placeholder')}
          data-testid="next-rules-text"
        />
        <div className="mt-2 flex flex-wrap items-start justify-between gap-x-4 gap-y-1">
          <span className="text-[11.5px] leading-relaxed text-muted" data-testid="next-rules-note">
            {value === '' && stored === ''
              ? i18nT('crewEditorNext.rules_note_empty')
              : i18nT('crewEditorNext.rules_note_set')}
          </span>
          <span
            className={`ml-auto text-[11.5px] leading-relaxed tabular-nums ${over > 0 ? 'text-danger font-medium' : 'text-muted'}`}
            data-testid="next-rules-count"
          >
            {i18nT('crewEditorNext.rules_count', { n: fmtNumber(count), max: fmtNumber(max) })}
          </span>
        </div>
        {/* No hand-off: the rules draft in this box is unsaved, and the agent hand-off navigates away from the editor. */}
        <ErrorNotice
          className="mt-2"
          variant="inline"
          message={saveError}
          askAgent={false}
          testId="next-rules-error"
        />
      </Card>
    </div>
  )
}

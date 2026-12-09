/** A made-up /api/models answer whose rows carry the harness's own names, some
 *  of them only the id without its provider prefix, and the label the page
 *  shows for each row. */

const ARN =
  'arn:aws:bedrock:us-west-2:111122223333:default-prompt-router/anthropic-claude-balanced-shadow:1'

/** [id, the name the row arrives with, the label the page shows]. A row that
 *  arrives named by its own id shows that id. */
const ROWS: [string, string, string][] = [
  ['auto', 'Auto', 'auto'],
  ['global.anthropic.claude-opus-4-8[1m]', 'Opus 4.8 (1M context)', 'Opus 4.8 (1M context)'],
  ['global.anthropic.claude-fable-5[1m]', 'Fable 5', 'Fable 5'],
  ['global.anthropic.claude-opus-4-7[1m]', 'claude-opus-4-7[1m]', 'Opus 4.7 (1M context)'],
  ['global.anthropic.claude-sonnet-4-6[1m]', 'claude-sonnet-4-6[1m]', 'Sonnet 4.6 (1M context)'],
  ['global.anthropic.claude-opus-5-5[1m]', 'Opus 5.5 (1M context)', 'Opus 5.5 (1M context)'],
  ['global.anthropic.claude-sonnet-5-5', 'Sonnet 5.5', 'Sonnet 5.5'],
  ['claude-opus-4-6[1m]', 'claude-opus-4-6[1m]', 'claude-opus-4-6[1m]'],
  ['claude-opus-4-6', 'claude-opus-4-6', 'claude-opus-4-6'],
  ['global.anthropic.claude-opus-4-7', 'claude-opus-4-7', 'claude-opus-4-7'],
  [`${ARN}[1m]`, 'Opus 4.8 (1M context)', 'Opus 4.8 (1M context)'],
  [ARN, 'Opus 4.8 (1M context)', 'Opus 4.8 (1M context)'],
  ['global.anthropic.claude-opus-5[1m]', 'Opus 5 (1M context)', 'Opus 5 (1M context)'],
  ['global.anthropic.claude-opus-5', 'Opus 5 (1M context)', 'Opus 5 (1M context)'],
  ['global.anthropic.claude-sonnet-4-6', 'claude-sonnet-4-6', 'claude-sonnet-4-6'],
  ['global.anthropic.claude-sonnet-5', 'claude-sonnet-5', 'claude-sonnet-5'],
  ['global.anthropic.claude-haiku-4-5-20251001-v1:0', 'claude-haiku-4-5', 'claude-haiku-4-5'],
  ['us.anthropic.claude-fable-5-2', 'claude-fable-5-2', 'Fable 5.2'],
  ['us.anthropic.claude-fable-5-2[1m]', 'claude-fable-5-2[1m]', 'Fable 5.2 (1M context)'],
  ['global.anthropic.claude-opus-5-5', 'claude-opus-5-5', 'claude-opus-5-5'],
  ['us.anthropic.claude-opus-5-5', 'us.anthropic.claude-opus-5-5', 'us.anthropic.claude-opus-5-5'],
]

/** The rows as /api/models serves them. */
export const BARE_ID_SERVED_ROWS = ROWS.map(([model_name, display_name]) => ({
  model_name,
  display_name,
  description: '',
}))

/** [id, label] per row, in the served order. */
export const BARE_ID_PAGE_LABELS = ROWS.map(([id, , label]) => [id, label])

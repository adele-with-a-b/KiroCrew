/** A made-up /api/models answer: the rows the gateway serves, in its order and
 *  with its labels, for the made-up harness list of `test_cc_models_endpoint.py`
 *  (`_BARE_ID_ROWS`), and the label the page shows for each row. */

const ARN = 'arn:aws:bedrock:us-east-1:111122223333:default-prompt-router/example-router:1'

/** [id, the label the row is served with, the label the page shows]. A row
 *  served with its own id as its label shows that id, and so does the auto row. */
const ROWS: [string, string, string][] = [
  ['auto', 'Auto', 'auto'],
  ['global.anthropic.claude-opus-4-8[1m]', 'Opus 4.8 (1M context)', 'Opus 4.8 (1M context)'],
  ['global.anthropic.claude-fable-5[1m]', 'Fable 5', 'Fable 5'],
  ['global.anthropic.claude-opus-4-7[1m]', 'Opus 4.7 (1M context)', 'Opus 4.7 (1M context)'],
  ['global.anthropic.claude-sonnet-4-6[1m]', 'Sonnet 4.6 (1M context)', 'Sonnet 4.6 (1M context)'],
  ['global.anthropic.claude-opus-5-5[1m]', 'Opus 5.5 (1M context)', 'Opus 5.5 (1M context)'],
  ['global.anthropic.claude-sonnet-5-5', 'Sonnet 5.5', 'Sonnet 5.5'],
  ['us.anthropic.claude-fable-5-2', 'Fable 5.2', 'Fable 5.2'],
  ['us.anthropic.claude-fable-5-2[1m]', 'Fable 5.2 (1M context)', 'Fable 5.2 (1M context)'],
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

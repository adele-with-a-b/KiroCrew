/**
 * The source repairs `MarkdownBlock` runs over a block's text before it is
 * parsed: fence repair (`fixCodeFences`) and the strip of stray protocol tags
 * a stream can leak (`stripStrayTags`; the facade names the tags), plus two
 * reads of a block's text: whether a widget body is markdown, and the file a
 * bare diff's lead-in line names. Their ORDER stays in `MarkdownBlock`; the
 * facade re-exports `fixCodeFences` unchanged.
 */
import { maskInlineCode } from '../../hooks/useBlockAssembler'

export function fixCodeFences(s: string): string {
  // Escape bare "N." lines so markdown doesn't render them as ordered lists.
  // CommonMark: 0-3 leading spaces = list item, 4+ = indented code block.
  // Tracks backtick and tilde fences with length matching per CommonMark spec.
  let inFence = false
  let fenceMarker = ''
  s = s.replace(/^( {0,3}(```+|~~~+)[\w+#-]*.*|( {0,3}\d+)\.([ \t\r]*))$/gm, (match, _, fence, num, trail) => {
    if (fence) {
      if (!inFence) { inFence = true; fenceMarker = fence }
      else if (
        fence[0] === fenceMarker[0] &&
        fence.length >= fenceMarker.length &&
        /^[ \t\r]*$/.test(match.slice(match.indexOf(fence) + fence.length))
      ) { inFence = false }
      return match
    }
    if (inFence || num === undefined) return match
    return num + '\\.' + trail
  })
  // Ensure blank line before opening fences that are glued to preceding text.
  // The info string may be a tag (FENCE_OPEN's tag rule in useBlockAssembler,
  // after optional whitespace) plus an optional `{...}` attribute block, and
  // nothing more: a ``` run followed by more words is a mid-sentence mention,
  // and moving it onto its own line would open a fence over the prose after it.
  // Indentation alone is not glued text: it is how a list item holds its fence,
  // and moving that fence to column 0 would take it out of the item.
  s = s.replace(/([^\n])(\n?)(```(?:[ \t]*[^`\s]+)?(?:[ \t]+\{[^`\n]*\})?[ \t\r]*\n)/g, (match, pre, nl, fence, at: number, src: string) =>
    nl || /^[ \t]*$/.test(src.slice(src.lastIndexOf('\n', at) + 1, at + 1)) ? match : pre + '\n\n' + fence
  )
  // Split closing fences glued to trailing text: ```358KB → ```\n358KB
  // Preserves valid opening fences (```diff, ``` python, ```c++, ```asp.net)
  // via negative lookahead: optional info-string whitespace may precede a tag
  // that starts with a letter and continues as a backtick-free info string,
  // while a size like ```358KB still splits.
  // An indented fence (inside a list item) splits too, with the split line at
  // the fence's indentation so both stay in the item. An indented line whose
  // rest holds another ``` run is inline code (```npm i``` then ...), left alone.
  s = s.replace(/^([ \t]*)(```)(?!\s*[a-zA-Z][^`]*$)(.+)$/gm, (line, indent: string, fence: string, rest: string) =>
    indent && rest.includes('```') ? line : indent + fence + '\n' + indent + rest
  )
  // Split opening fences glued to uppercase text. The split line keeps the
  // fence's indentation, so a fence inside a list item stays in that item.
  s = s.replace(/(^[ \t]*)?```([A-Z])/gm, (_, indent: string | undefined, c: string) =>
    indent === undefined ? '```\n' + c : indent + '```\n' + indent + c
  )
  return s
}

/** An HTML element tag: `<div`, `<svg`, `</p>`, `<br/>`. Comments and `<` in text do not match. */
const HTML_ELEMENT_RE = /<\/?[a-zA-Z][\w-]*(?:\s[^<>]*)?\/?>/

/** Whether a widget body is markdown rather than HTML: it has text and no element tag. */
export function isMarkdownWidgetBody(body: string): boolean {
  return body.trim().length > 0 && !HTML_ELEMENT_RE.test(body)
}

/**
 * Strip stray protocol tags (`<mcwidget>`, `<tool_use>`) that leak through to
 * a markdown block during streaming transitions, while preserving any tag
 * mentions that appear inside inline-code spans (e.g. when the agent is
 * documenting the syntax).
 *
 * Builds a per-line inline-code mask, runs the strip regex against the masked
 * text to find ranges, then splices those ranges out of the original content.
 * Mask preserves offsets so match indices are valid against the original.
 *
 * `openMarker` is a fast-path substring check to skip work when the tag is
 * not present at all. `stripRe` is the actual matcher; it must be a global
 * regex with sticky-safe semantics (advance lastIndex on zero-length match).
 */
export function stripStrayTags(content: string, openMarker: string, stripRe: RegExp): string {
  if (!content.includes(openMarker)) return content
  const masked = content.split('\n').map(l => maskInlineCode(l)).join('\n')
  if (!masked.includes(openMarker)) return content
  const ranges: Array<[number, number]> = []
  stripRe.lastIndex = 0
  let m: RegExpExecArray | null
  while ((m = stripRe.exec(masked)) !== null) {
    ranges.push([m.index, m.index + m[0].length])
    if (m[0].length === 0) stripRe.lastIndex++
  }
  if (ranges.length === 0) return content
  let out = ''
  let pos = 0
  for (const [start, end] of ranges) {
    out += content.slice(pos, start)
    pos = end
  }
  out += content.slice(pos)
  return out
}

/** Try to extract a file path from chat text immediately preceding a diff
 * block. Tools sometimes emit "Created /path/to/file:" or "Modified ..."
 * before a bare diff with no +++/--- headers; this hint lets DiffBlock's
 * Open file button work in those cases.
 */
export function extractPathHintFromText(text: string | undefined): string | undefined {
  if (!text) return undefined
  // Last non-empty line before the diff is the most likely carrier of
  // "Created /path:" or "Edited /path:" — scan a few lines back rather
  // than the whole block, to keep this cheap and avoid false positives.
  const lines = text.trimEnd().split('\n').slice(-5)
  for (let i = lines.length - 1; i >= 0; i--) {
    const line = lines[i].trim().replace(/[:.,]+$/, '')
    if (!line) continue
    // Patterns we accept:
    //   Created /abs/path
    //   Modified /abs/path
    //   Wrote /abs/path
    //   Updated /abs/path
    //   /abs/path        (bare absolute path)
    //   ~/relative/path  (home-relative)
    //   `/abs/path`      (backtick-wrapped)
    const stripped = line.replace(/^`|`$/g, '')
    const m = /(?:Created|Modified|Wrote|Updated|Edited|Saved|File|Path)?\s*[:\s]?\s*`?(\/[^\s`]+|~\/[^\s`]+)`?/i.exec(stripped)
    if (m && m[1]) return m[1]
  }
  return undefined
}

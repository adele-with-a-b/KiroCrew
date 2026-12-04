/**
 * The source repairs `MarkdownBlock` runs over a block's text before it is
 * parsed: fence repair (`fixCodeFences`) and the stray protocol tags a stream
 * can leak (`<mcwidget>`, `<tool_use>`), plus whether a widget body is
 * markdown. Their ORDER stays in `MarkdownBlock`; the facade re-exports
 * `fixCodeFences` unchanged.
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

const MCWIDGET_STRIP_RE = /<mcwidget[\s\S]*?<\/mcwidget>|<mcwidget[\s\S]*$/g

// Anthropic tool-use protocol markup occasionally leaks into the visible
// text stream (model emits a literal `<tool_use>...</tool_use>` block alongside
// the real ACP tool call). The wrapper element is unknown to the markdown
// renderer, so the JSON body — including its escaped `\n` literals — collapses
// into a single unbroken paragraph, fragmenting the surrounding markdown.
// Mirror MCWIDGET_STRIP_RE: catch complete tag pairs and unclosed openers
// (mid-stream).
const TOOL_USE_STRIP_RE = /<tool_use[\s\S]*?<\/tool_use>|<tool_use[\s\S]*$/g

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
function stripStrayTags(content: string, openMarker: string, stripRe: RegExp): string {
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

export const stripStrayWidgetTags = (content: string) => stripStrayTags(content, '<mcwidget', MCWIDGET_STRIP_RE)
export const stripStrayToolUseTags = (content: string) => stripStrayTags(content, '<tool_use', TOOL_USE_STRIP_RE)

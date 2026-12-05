/**
 * The most one minted widget document may be, in the unit the gateway counts it.
 *
 * `POST /api/sandbox-doc` stashes a document as UTF-8 bytes and refuses one that
 * would take the stash past `sandbox_doc._MAX_BYTES` (8 MiB) of encoded bytes. A
 * string's `.length` counts UTF-16 units, which under-counts any non-ASCII text,
 * so a caller that must refuse before the mint counts with {@link utf8ByteLength}.
 */
export const SANDBOX_DOC_MAX_BYTES = 8 * 1024 * 1024

/** The length of *s* encoded as UTF-8, counted without making the encoded copy.
 *  A lone surrogate counts as the three bytes of its replacement character. */
export function utf8ByteLength(s: string): number {
  let n = 0
  for (let i = 0; i < s.length; i++) {
    const c = s.charCodeAt(i)
    if (c < 0x80) n += 1
    else if (c < 0x800) n += 2
    else if (c >= 0xd800 && c <= 0xdbff && i + 1 < s.length) {
      const d = s.charCodeAt(i + 1)
      if (d >= 0xdc00 && d <= 0xdfff) {
        n += 4
        i++
      } else n += 3
    } else n += 3
  }
  return n
}

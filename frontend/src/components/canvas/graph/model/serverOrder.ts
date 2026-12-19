/**
 * The order the server pages entities in, which the board keeps, so a container's window is always
 * a prefix of the pages it asked for and a page landing never reshuffles what is drawn.
 *
 * The server sorts by name, then urn (FalkorDB's `ORDER BY displayName, urn`, and the provider's
 * `_keyset_sort` over a page), comparing code point by code point, as FalkorDB and Python compare
 * strings — not as JavaScript's `<` does: in UTF-16 units a character past U+FFFF (an emoji, CJK's
 * extensions) sorts before U+E000–U+FFFF. So capitals come before small letters, and digits one by
 * one: "T10" before "t2", "a10" before "a2". An entity the server has no name for comes last, by
 * urn, as its nulls do.
 *
 * Where the two can still differ: an entity whose stored name is empty, which the server sorts
 * first and the board can't tell from one with no name; and one with no stored name that the
 * provider names from another field, which the server sorts last and the board by that name.
 *
 * Held, as the provider's sort is, to `backend/tests/fixtures/server_order_vectors.json`.
 */

/** Two strings compared code point by code point: negative, zero or positive. */
export function compareCodePoints(a: string, b: string): number {
  if (a === b) return 0
  const n = a.length < b.length ? a.length : b.length
  for (let i = 0; i < n; i++) {
    const x = a.charCodeAt(i)
    const y = b.charCodeAt(i)
    if (x !== y) return unit(x) - unit(y)
  }
  return a.length - b.length
}

/** A UTF-16 unit moved so units compare as the code points they encode: surrogates (D800–DFFF, the
 *  halves of a character past U+FFFF) go above E000–FFFF, which move down to make room. */
const unit = (c: number) => (c < 0xd800 ? c : c >= 0xe000 ? c - 0x800 : c + 0x2000)

/** Names in the server's order, with a missing or empty name after every name. An object, as
 *  `Intl.Collator` was, so a test can count the names a change compares. */
export const NAME_ORDER = {
  compare(a: string | undefined, b: string | undefined): number {
    if (!a) return b ? 1 : 0
    if (!b) return -1
    return compareCodePoints(a, b)
  },
}

/** Two entities in the server's order: by name (`NAME_ORDER`), then urn. */
export const serverOrder = (aName: string | undefined, aUrn: string, bName: string | undefined, bUrn: string): number =>
  NAME_ORDER.compare(aName, bName) || compareCodePoints(aUrn, bUrn)

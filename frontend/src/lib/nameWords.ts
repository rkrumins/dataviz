/**
 * A name's words: what the board's word search finds a name by — the twin of
 * `backend/common/name_words.py`, held to the same vectors
 * (`backend/tests/fixtures/name_words_vectors.json`).
 *
 * A name is split at every character that is neither a letter nor a digit, where a lower-case
 * letter meets an upper-case one (`createdAt`), before the last capital of a run that starts a
 * word (`HTTPServer`), and where letters meet digits (`v2`). Words are lower-cased. A combining
 * mark stays with the letter it marks; a letter with no case runs on like a lower-case one.
 */

type Kind = 'U' | 'L' | 'O' | 'D' | 'M'

const UPPER = /[\p{Lu}\p{Lt}]/u
const LOWER = /\p{Ll}/u
const OTHER = /[\p{Lm}\p{Lo}\p{Nl}\p{No}]/u
const DIGIT = /\p{Nd}/u
const MARK = /\p{M}/u

function kindOf(ch: string): Kind | null {
  // ASCII by its code (most names are ASCII; the tests below cost most of a split): its only
  // letters and digits are A-Z, a-z and 0-9, and it has no other kind.
  const c = ch.charCodeAt(0)
  if (c < 128) return c >= 97 && c <= 122 ? 'L' : c >= 65 && c <= 90 ? 'U' : c >= 48 && c <= 57 ? 'D' : null
  if (UPPER.test(ch)) return 'U'
  if (LOWER.test(ch)) return 'L'
  if (OTHER.test(ch)) return 'O'
  if (DIGIT.test(ch)) return 'D'
  if (MARK.test(ch)) return 'M'
  return null
}

/** `text`'s words, lower-cased, in order (repeats kept). */
export function nameWords(text: string | null | undefined): string[] {
  const words: string[] = []
  let cur: string[] = []
  let kinds: Kind[] = []
  const flush = () => {
    if (cur.length) words.push(cur.join('').toLowerCase())
    cur = []
    kinds = []
  }
  for (const ch of text ?? '') {
    const kind = kindOf(ch)
    if (kind === null) {
      flush()
      continue
    }
    if (kind === 'M') {
      if (cur.length) cur.push(ch)
      continue
    }
    if (kinds.length) {
      const prev = kinds[kinds.length - 1]
      if ((prev === 'D') !== (kind === 'D')) {
        flush()
      } else if (kind === 'U' && (prev === 'L' || prev === 'O')) {
        flush()
      } else if (kind === 'L' && prev === 'U' && kinds.length > 1 && kinds[kinds.length - 2] === 'U') {
        // `HTTPServer`: the run's last capital starts the next word.
        let last = cur.pop() as string
        const marks: string[] = []
        while (cur.length && kindOf(last) === 'M') {
          marks.push(last)
          last = cur.pop() as string
        }
        kinds.pop()
        flush()
        cur.push(last, ...marks.reverse())
        kinds.push('U')
      }
    }
    cur.push(ch)
    kinds.push(kind)
  }
  flush()
  return words
}

/** A name's words, each once, in order, a space between them; null for a name with none —
 *  what the projector stores as `gxAlt`. */
export function wordsField(text: string | null | undefined): string | null {
  const words = [...new Set(nameWords(text))]
  return words.length ? words.join(' ') : null
}

/** The words a word search looks for in what was typed: its words, each once, in order. */
export function queryWords(text: string | null | undefined): string[] {
  return [...new Set(nameWords(text))]
}

/** The word search's test: every word of `wanted` starts one of `words` (a name's, as
 *  `nameWords` gives them). Nothing wanted matches nothing. */
export function startsWords(words: readonly string[], wanted: readonly string[]): boolean {
  return wanted.length > 0 && wanted.every((q) => words.some((w) => w.startsWith(q)))
}

/**
 * The word search's test for many names: `startsWords` over each name's words, for the words in
 * `text`. A word of a name is a piece of the name, lower-cased, so a name that doesn't hold every
 * word wanted is left out before it is split — the split costs about ten times the test. Where a
 * word wanted has a sigma, both sides are read with σ: lower-casing a whole name can spell a final
 * sigma (ς) as σ where its word alone ends in ς. `anywhere` asks only that each word is somewhere in
 * the name: how the server answers on a graph whose names aren't kept as words yet.
 */
export function wordsMatcher(
  text: string | null | undefined, anywhere = false,
): (name: string | null | undefined) => boolean {
  const wanted = queryWords(text)
  if (wanted.length === 0) return () => false
  const fold = wanted.some((w) => /[σς]/u.test(w)) ? (s: string) => s.replace(/ς/gu, 'σ') : (s: string) => s
  const pieces = wanted.map(fold)
  return (name) => {
    if (!name) return false
    const lower = fold(name.toLowerCase())
    return pieces.every((p) => lower.includes(p)) && (anywhere || startsWords(nameWords(name), wanted))
  }
}

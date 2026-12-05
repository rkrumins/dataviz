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

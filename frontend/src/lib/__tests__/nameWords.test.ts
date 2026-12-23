/**
 * A name's words, held to the vectors `backend/common/name_words.py` is held to
 * (`backend/tests/fixtures/name_words_vectors.json`): the board's word search splits what is
 * typed exactly as the projector splits the names it stores.
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import { nameWords, queryWords, startsWords, wordsField, wordsMatcher } from '../nameWords'

interface Vector { text: string | null; words: string[]; field: string | null }
interface SearchVector { name: string | null; query: string; hit: boolean; why: string }

const fixture = (name: string) => JSON.parse(readFileSync(
  resolve(__dirname, '../../../../backend/tests/fixtures', name), 'utf8'))
const vectors = fixture('name_words_vectors.json') as Vector[]
/** What a search by words finds — the cases `backend/common/name_words.py`'s `starts_words` is held to. */
const searchVectors = fixture('name_words_search_vectors.json') as SearchVector[]

describe('nameWords', () => {
  it.each(vectors.map((v) => [JSON.stringify(v.text), v] as const))('splits %s as the backend does', (_n, v) => {
    expect(nameWords(v.text)).toEqual(v.words)
    expect(wordsField(v.text)).toBe(v.field)
  })

  it('reads a character outside the basic plane as one, not two halves', () => {
    expect(nameWords('orders\u{1D400}Q')).toEqual(['orders', '\u{1D400}q'])
  })

  it('reads every ASCII character as its Unicode class says', () => {
    for (let c = 0; c < 128; c++) {
      const ch = String.fromCharCode(c)
      const expected = /\p{Ll}/u.test(ch) ? ['x' + ch + 'y']
        : /\p{Lu}/u.test(ch) ? ['x', ch.toLowerCase() + 'y']
          : /\p{Nd}/u.test(ch) ? ['x', ch, 'y']
            : /[\p{L}\p{N}\p{M}]/u.test(ch) ? null
              : ['x', 'y']
      expect(expected, `U+${c.toString(16)} has a class the splitter reads apart`).not.toBeNull()
      expect(nameWords('x' + ch + 'y'), `U+${c.toString(16)}`).toEqual(expected)
    }
  })
})

describe('a search by words', () => {
  it.each(searchVectors.map((v) => [v.why, v] as const))('%s, as the backend finds it', (_why, v) => {
    expect(startsWords(nameWords(v.name), queryWords(v.query))).toBe(v.hit)
  })

  it.each(searchVectors.map((v) => [v.why, v] as const))('%s, as the matcher for many names finds it', (_why, v) => {
    expect(wordsMatcher(v.query)(v.name)).toBe(v.hit)
  })

  it('anywhere: each word somewhere in the name, as the server matches where names are not kept as words', () => {
    expect(wordsMatcher('edger', true)('general_ledger')).toBe(true)
    expect(wordsMatcher('edger', false)('general_ledger')).toBe(false)
    expect(wordsMatcher('ger gen', true)('general_ledger')).toBe(true)
    expect(wordsMatcher('ger zzz', true)('general_ledger')).toBe(false)
    expect(wordsMatcher(' -- ', true)('general_ledger')).toBe(false)
  })

  // Lower-cased whole, the name spells its sigma σ (a letter follows the dot); its word alone ends in ς.
  it('finds a word that ends in a final sigma, however the whole name lower-cases', () => {
    expect('ΟΔΟΣ.Α'.toLowerCase()).not.toContain('οδος')
    expect(wordsMatcher('ΟΔΟΣ')('ΟΔΟΣ.Α')).toBe(true)
    expect(wordsMatcher('οδος')('ΟΔΟΣ.Α')).toBe(true)
  })

  it('looks for each word typed once, in order', () => {
    expect(queryWords('Ledger ledger_ENTRIES')).toEqual(['ledger', 'entries'])
    expect(queryWords('  -- ')).toEqual([])
  })
})

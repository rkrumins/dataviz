/**
 * A name's words, held to the vectors `backend/common/name_words.py` is held to
 * (`backend/tests/fixtures/name_words_vectors.json`): the board's word search splits what is
 * typed exactly as the projector splits the names it stores.
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import { nameWords, wordsField } from '../nameWords'

interface Vector { text: string | null; words: string[]; field: string | null }

const vectors = JSON.parse(readFileSync(
  resolve(__dirname, '../../../../backend/tests/fixtures/name_words_vectors.json'), 'utf8')) as Vector[]

describe('nameWords', () => {
  it.each(vectors.map((v) => [JSON.stringify(v.text), v] as const))('splits %s as the backend does', (_n, v) => {
    expect(nameWords(v.text)).toEqual(v.words)
    expect(wordsField(v.text)).toBe(v.field)
  })

  it('reads a character outside the basic plane as one, not two halves', () => {
    expect(nameWords('orders\u{1D400}Q')).toEqual(['orders', '\u{1D400}q'])
  })
})

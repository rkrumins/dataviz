/**
 * The harness's search server answers a search by words as the live server does on a graph whose
 * names are kept as words: every word typed starts a word of the name, in any order.
 */
import { describe, expect, it } from 'vitest'
import { nameWords } from '@/lib/nameWords'
import { DEFAULT_SHAPE, defaultEstate, nameOf } from '../graphFixtures'
import { estateSearch } from '../graphSearch'

const search = estateSearch(defaultEstate(DEFAULT_SHAPE), 20_000)
const APP = 'd:0/s:0/a:0'

async function found(value: string, match: string): Promise<string[]> {
  const page = await search({
    predicate: { kind: 'text', target: 'name', value, match }, options: { pageSize: 1000 },
  } as never)
  return (page.hits ?? []).map((h) => h.node.urn)
}

describe("the harness's search by words", () => {
  const words = nameWords(nameOf(APP))

  it('finds a name by the starts of its words, in any order', async () => {
    expect(words.length).toBeGreaterThan(1)
    expect(await found(`${words.at(-1)!.slice(0, 3)} ${words[0].slice(0, 3)}`, 'fulltext')).toContain(APP)
  })

  it('a piece from inside a word starts none, though Contains finds it', async () => {
    const inside = words[0].slice(1)
    expect(await found(inside, 'fulltext')).not.toContain(APP)
    expect(await found(inside, 'substring')).toContain(APP)
  })
})

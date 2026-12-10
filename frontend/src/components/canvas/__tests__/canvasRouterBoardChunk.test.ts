/**
 * The new Graph canvas's chunk is loaded with `lazyWithRetry`: a chunk that fails to arrive is
 * asked for again, and one a deploy replaced reloads the page once — with plain `lazy` the failed
 * import is kept, and the view stays broken until a reload nobody knows to make. Its retries and
 * reload are proved in `lib/lazyWithRetry.test.ts`; that the board takes it is pinned here, at the
 * source level, as the router's other guarantees are.
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

const src = readFileSync(resolve(__dirname, '../CanvasRouter.tsx'), 'utf8')

describe("CanvasRouter loads the new Graph canvas's chunk so it survives a failed download", () => {
  it('with lazyWithRetry, and nothing with plain lazy', () => {
    expect(src).toMatch(/const GraphExplorerCanvas = lazyWithRetry\(\(\) => import\('\.\/graph\/GraphExplorerCanvas'\)/)
    expect(src).not.toMatch(/\blazy\(/)
  })
})

/**
 * On a draft the Context View asks how many saved changes each loaded container holds — what its
 * folded rows show — unless the reader switched that off (Display › Count changes inside rows) or
 * hid the draft's saved changes. Off a draft it asks nothing.
 */
import { describe, it, expect, beforeEach } from 'vitest'
import { act } from '@testing-library/react'
import { renderCanvasWithTrace } from '@/test/canvasHarness'
import { cfoEstate } from '@/test/fixtures/traceEstates'
import { useBranchStore } from '@/store/branchStore'
import { useFeaturesStore } from '@/store/features'
import { usePreferencesStore } from '@/store/preferences'

let asked: string[][] = []

async function open(draft: boolean) {
  const h = await renderCanvasWithTrace(cfoEstate(), {
    focus: 'cfo', draft,
    answer: (url, init) => {
      if (url.includes('/diff/inside')) asked.push(JSON.parse(String(init?.body)).urns)
      return undefined
    },
  })
  await act(async () => { useBranchStore.setState({ graphId: 'harness-graph' } as never) })
  await h.settle()
  return h
}

describe('counting the changes inside folded rows', () => {
  beforeEach(() => {
    asked = []
    useFeaturesStore.setState({ values: { ...useFeaturesStore.getState().values, versioningEnabled: true } } as never)
    usePreferencesStore.setState({ showChangesInside: true })
    useBranchStore.setState({ committedDiffHidden: false } as never)
  })

  it('asks about the loaded containers on a draft', async () => {
    await open(true)
    const names = asked.flat()
    expect(names).toEqual(expect.arrayContaining(['INTERMEDIATE_T2', 'REPORTING']))
    expect(names).not.toContain('orders.channel')          // a column holds nothing
  }, 30000)

  it('asks nothing when switched off', async () => {
    usePreferencesStore.setState({ showChangesInside: false })
    await open(true)
    expect(asked).toEqual([])
    usePreferencesStore.setState({ showChangesInside: true })
  }, 30000)

  it('asks nothing while the draft’s saved changes are hidden', async () => {
    useBranchStore.setState({ committedDiffHidden: true } as never)
    await open(true)
    expect(asked).toEqual([])
  }, 30000)

  it('asks nothing on Published', async () => {
    await open(false)
    expect(asked).toEqual([])
  }, 30000)
})

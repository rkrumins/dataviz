/**
 * SelectionBar — says what is held, and what will happen to it.
 *
 * The count alone cannot be corrected, so the entities are named and each
 * one can be taken out. And where the Focus Lens cannot take a
 * multi-selection the bar SAYS so, rather than leaving a dead button and the
 * question it always raises.
 */
import { render, screen, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { afterEach, describe, expect, it, vi } from 'vitest'

import { SelectionBar } from '../SelectionBar'

const labelFor = (id: string) => ({ a: 'orders', b: 'customers', c: 'returns' }[id] ?? id)

function renderBar(nodeIds: string[], over: Partial<Parameters<typeof SelectionBar>[0]> = {}) {
  const props = {
    nodeIds,
    labelFor,
    onRemove: vi.fn(),
    onClear: vi.fn(),
    onTrace: vi.fn(),
    onOpenLens: vi.fn(),
    ...over,
  }
  render(<SelectionBar {...props} />)
  return props
}

describe('SelectionBar', () => {
  it('stays out of the way when nothing is selected', () => {
    renderBar([])
    expect(screen.queryByRole('region', { name: /selected entities/i })).not.toBeInTheDocument()
  })

  it('stays out of the way for ONE entity, which the header and drawer already serve', () => {
    renderBar(['a'])
    expect(screen.queryByRole('region', { name: /selected entities/i })).not.toBeInTheDocument()
  })

  it('offers ONE entity\'s details where a click does not open them — and nothing the header has', async () => {
    const onOpenDetails = vi.fn()
    renderBar(['a'], { onOpenDetails, onLink: vi.fn(), onNarrow: vi.fn() })
    const bar = screen.getByRole('region', { name: /selected entities/i })
    expect(within(bar).getByText('entity')).toBeInTheDocument()
    expect(within(bar).getByText('orders')).toBeInTheDocument()
    expect(within(bar).queryByRole('button', { name: /Trace all/ })).not.toBeInTheDocument()
    expect(within(bar).queryByRole('button', { name: /Focus all/ })).not.toBeInTheDocument()
    expect(within(bar).queryByRole('button', { name: /Link/ })).not.toBeInTheDocument()
    await userEvent.setup().click(within(bar).getByRole('button', { name: /Details/ }))
    expect(onOpenDetails).toHaveBeenCalledTimes(1)
  })

  it('shows for ONE entity where nothing else offers its actions (a trace)', () => {
    renderBar(['a'], { onTrace: undefined, onOpenLens: undefined, onExport: vi.fn(), offerForOne: true })
    const bar = screen.getByRole('region', { name: /selected entities/i })
    expect(within(bar).getByText('orders')).toBeInTheDocument()
    expect(within(bar).getByRole('button', { name: 'Export…' })).toBeInTheDocument()
  })

  it('asks the AI assistant about what is held, only while the assistant is on', async () => {
    const onAsk = vi.fn()
    renderBar(['a', 'b'], { onAsk })
    await userEvent.click(screen.getByRole('button', { name: 'Ask AI' }))
    expect(onAsk).toHaveBeenCalledTimes(1)
  })

  it('offers no Ask AI with the assistant off', () => {
    renderBar(['a', 'b'])
    expect(screen.queryByRole('button', { name: 'Ask AI' })).not.toBeInTheDocument()
  })

  it('offers to export what is held, with everything inside it, only where the canvas can', async () => {
    const onExport = vi.fn()
    const { unmount } = render(<SelectionBar nodeIds={['a', 'b']} labelFor={labelFor} onRemove={vi.fn()}
      onClear={vi.fn()} onExport={onExport} />)
    await userEvent.setup().click(screen.getByRole('button', { name: 'Export…' }))
    expect(onExport).toHaveBeenCalledTimes(1)
    unmount()
    renderBar(['a', 'b'])
    expect(screen.queryByRole('button', { name: 'Export…' })).not.toBeInTheDocument()
  })

  it('offers to compare and edit several in a draft — and to compare them outside one', async () => {
    const user = userEvent.setup()
    const onOpenShared = vi.fn()
    const { unmount } = render(<SelectionBar nodeIds={['a', 'b']} labelFor={labelFor} onRemove={vi.fn()} onClear={vi.fn()}
      onOpenShared={onOpenShared} sharedEditable />)
    await user.click(screen.getByRole('button', { name: 'Compare & edit 2' }))
    expect(onOpenShared).toHaveBeenCalledTimes(1)
    unmount()
    render(<SelectionBar nodeIds={['a', 'b']} labelFor={labelFor} onRemove={vi.fn()} onClear={vi.fn()} onOpenShared={onOpenShared} />)
    expect(screen.queryByRole('button', { name: /edit/i })).not.toBeInTheDocument()
    await user.click(screen.getByRole('button', { name: 'Compare 2' }))
    expect(onOpenShared).toHaveBeenCalledTimes(2)
  })

  it('puts Compare first among what it can do with several, as the main action', () => {
    renderBar(['a', 'b'], { onOpenShared: vi.fn(), onLink: vi.fn(), onNarrow: vi.fn(), onExport: vi.fn() })
    const bar = screen.getByRole('region', { name: /selected entities/i })
    const actions = within(bar).getAllByRole('button')
      .filter((b) => !b.getAttribute('aria-label')?.startsWith('Remove '))
    expect(actions.map((b) => b.textContent)).toEqual(
      ['Compare 2', 'Link…', 'Narrow…', 'Export…', 'Focus all 2', 'Trace all 2', 'Clear'],
    )
    // The bar's primary look, the one Details and Trace all wear.
    expect(actions[0].className).toContain('bg-accent-lineage/15')
  })

  it('says what Compare opens in the app\'s own tooltip, not a native one', async () => {
    renderBar(['a', 'b'], { onOpenShared: vi.fn() })
    const compare = screen.getByRole('button', { name: 'Compare 2' })
    expect(compare).not.toHaveAttribute('title')
    await userEvent.setup().hover(compare)
    expect(await screen.findByRole('tooltip')).toHaveTextContent(/side by side/)
  })

  it('never offers Details for several', () => {
    renderBar(['a', 'b'], { onOpenDetails: vi.fn() })
    expect(screen.queryByRole('button', { name: /^Details/ })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /Trace all 2/ })).toBeInTheDocument()
  })

  it('names what is held, so it can be checked', () => {
    renderBar(['a', 'b'])
    expect(screen.getByText('2')).toBeInTheDocument()
    expect(screen.getByText('orders')).toBeInTheDocument()
    expect(screen.getByText('customers')).toBeInTheDocument()
  })

  it('says how many it did not name', () => {
    renderBar(['a', 'b', 'c', 'd', 'e', 'f'])
    expect(screen.getByText('6')).toBeInTheDocument()
    expect(screen.getByText(/and 2 more/i)).toBeInTheDocument()
  })

  it('takes one entity back out', async () => {
    const user = userEvent.setup()
    const { onRemove } = renderBar(['a', 'b'])

    await user.click(screen.getByRole('button', { name: /remove orders/i }))
    expect(onRemove).toHaveBeenCalledWith('a')
  })

  it('says what Trace will do with all of them', async () => {
    const user = userEvent.setup()
    const { onTrace } = renderBar(['a', 'b', 'c'])

    const trace = screen.getByRole('button', { name: /trace all 3/i })
    await user.click(trace)
    expect(onTrace).toHaveBeenCalled()
  })



  it('opens the Lens on the whole selection', async () => {
    const user = userEvent.setup()
    const { onOpenLens } = renderBar(['a', 'b', 'c'])

    await user.click(screen.getByRole('button', { name: /focus all 3/i }))
    expect(onOpenLens).toHaveBeenCalled()
  })

  it('clears the whole selection', async () => {
    const user = userEvent.setup()
    const { onClear } = renderBar(['a', 'b'])

    await user.click(screen.getByRole('button', { name: /clear/i }))
    expect(onClear).toHaveBeenCalled()
  })

  it('offers Link… only where a link can be written — a draft being edited', () => {
    renderBar(['a', 'b'])
    expect(screen.queryByRole('button', { name: /link/i })).not.toBeInTheDocument()
  })

  it('opens the bulk link panel from Link…', async () => {
    const user = userEvent.setup()
    const onLink = vi.fn()
    renderBar(['a', 'b'], { onLink })
    await user.click(screen.getByRole('button', { name: /link/i }))
    expect(onLink).toHaveBeenCalledTimes(1)
  })

  it('offers Trace and Focus only where they are wired — trace switched off, neither', () => {
    renderBar(['a', 'b'], { onTrace: undefined, onOpenLens: undefined })
    expect(screen.queryByRole('button', { name: /trace all/i })).not.toBeInTheDocument()
    expect(screen.queryByRole('button', { name: /focus all/i })).not.toBeInTheDocument()
    expect(screen.getByRole('button', { name: /clear/i })).toBeInTheDocument()
  })

  it('says what the selection touches, upstream and downstream, in the direction colours', () => {
    renderBar(['a', 'b'], { lineage: { upstream: 3, downstream: 1 } })
    const into = screen.getByText(/^3 in$/)
    const out = screen.getByText(/^1 out$/)
    expect(into.className).toContain('text-lineage-in')
    expect(out.className).toContain('text-lineage-out')
  })

  it('says nothing about lineage the selection does not have', () => {
    renderBar(['a', 'b'], { lineage: { upstream: 0, downstream: 0 } })
    expect(screen.queryByText(/^0 in$/)).not.toBeInTheDocument()
    renderBar(['a', 'b'])
    expect(screen.queryByText(/ in$/)).not.toBeInTheDocument()
  })

  describe('the gesture hint', () => {
    afterEach(() => { vi.restoreAllMocks() })

    it('writes the modifier the Ctrl way off a Mac', () => {
      renderBar(['a', 'b'])
      const bar = screen.getByRole('region', { name: /selected entities/i })
      expect(within(bar).getByText('Ctrl').tagName).toBe('KBD')
      expect(within(bar).getByText('Shift').tagName).toBe('KBD')
      expect(bar.textContent).toContain('click adds one')
      expect(bar.textContent).toContain('click adds a range')
    })

    it('and the ⌘ way on one', () => {
      vi.spyOn(navigator, 'platform', 'get').mockReturnValue('MacIntel')
      renderBar(['a', 'b'])
      const bar = screen.getByRole('region', { name: /selected entities/i })
      expect(within(bar).getByText('⌘').tagName).toBe('KBD')
      expect(within(bar).getByText('⇧').tagName).toBe('KBD')
    })

    it('says the gestures of the canvas it is on, where that canvas has its own', () => {
      renderBar(['a', 'b'], { hint: <>⇧ drag selects a box</> })
      const bar = screen.getByRole('region', { name: /selected entities/i })
      expect(bar.textContent).toContain('drag selects a box')
      expect(bar.textContent).not.toContain('click adds a range')
    })
  })

  describe('where it sits', () => {
    it('in the Context View\'s lane by default: above its trace dock and layer strip, short of its right-hand dock', () => {
      renderBar(['a', 'b'])
      const lane = screen.getByRole('region', { name: /selected entities/i })
      expect(lane.className).toContain('left-4')
      // 20rem + 1.75rem: the right-hand dock's width and gutter (jsdom folds the sum).
      expect(lane.style.right).toBe('calc(21.75rem)')
      expect(lane.style.bottom).toContain('var(--trace-dock-height, 0px)')
      expect(lane.style.bottom).toContain('var(--layer-strip-height, 0px)')
    })

    it('where another canvas places it — none of the Context View\'s chrome to clear', () => {
      renderBar(['a', 'b'], { placementClassName: 'left-16 right-16 bottom-24' })
      const lane = screen.getByRole('region', { name: /selected entities/i })
      expect(lane.className).toContain('left-16 right-16 bottom-24')
      expect(lane.className).toContain('absolute')
      expect(lane.style.right).toBe('')
      expect(lane.style.bottom).toBe('')
    })
  })

  it('narrows the canvas to the selection, when the preview is on', async () => {
    const props = renderBar(['a', 'b'], { onNarrow: vi.fn() })
    await userEvent.click(screen.getByRole('button', { name: /Narrow…/ }))
    expect(props.onNarrow).toHaveBeenCalledOnce()
  })

  it('offers no Narrow while the preview is off', () => {
    renderBar(['a', 'b'])
    expect(screen.queryByRole('button', { name: /Narrow…/ })).not.toBeInTheDocument()
  })
})

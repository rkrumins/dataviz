/**
 * HeaderSearch — the header box and the list under it, against a stubbed
 * session.
 *
 * The box owns no search state of its own: every gesture is a call on the
 * one session the canvas provides, so most specs assert on the CALL
 * rather than on what re-rendered. What the box DOES own is the list —
 * whether it is open, which row is active, and what each key does — and
 * those specs assert on the surface, because there is nowhere else for
 * that state to live.
 */
import { act, render, screen, fireEvent, within } from '@testing-library/react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'

import {
  DEFAULT_QUICK, WORDS_BY_CONTAINS_NOTE, type QuickQuery,
} from '@/components/canvas/search/session/quickPredicate'
import { ViewSearchSessionContext } from '@/components/canvas/search/session/ViewSearchSessionContext'
import type { ViewSearchSession } from '@/components/canvas/search/session/useViewSearchSessionController'
import type { PanelView } from '@/hooks/useAdvancedSearch'
import { stubAdvanced, stubSession } from '@/test/stubSearchSession'
import { usePersonaStore } from '@/store/persona'
import type { AncestorRef, SearchHit } from '@/types/search'

import { HeaderSearch } from '../header/HeaderSearch'

const BOX = /search this view/i
const RECENTS_KEY = 'nexus.viewSearch.recent.view-1'

function boxOf(session: ViewSearchSession) {
  return (
    <ViewSearchSessionContext.Provider value={session}>
      <HeaderSearch />
    </ViewSearchSessionContext.Provider>
  )
}

function renderBox(session: ViewSearchSession) {
  return render(boxOf(session))
}

/** A finished run. Only `result` is read by the status line and the
 *  list; the query half of the view belongs to the panel. */
function resultsView(result: Record<string, unknown>): PanelView {
  return {
    kind: 'results', query: {},
    result, elapsedMs: 12,
  } as unknown as PanelView
}

function anc(displayName: string): AncestorRef {
  return { urn: `urn:${displayName}`, displayName, entityType: 'container' }
}

function hit(displayName: string, ancestorPath: AncestorRef[] = []): SearchHit {
  return {
    node: {
      urn: `urn:${displayName}`, displayName, entityType: 'dataset', properties: {},
    },
    ancestorPath,
    highlights: [],
  } as unknown as SearchHit
}

/** A session standing on an answer to what is in the box. */
function answering(hits: SearchHit[], over: Record<string, unknown> = {}) {
  return stubSession({
    quick: { ...DEFAULT_QUICK, text: 'orders' },
    resultMatchesQuick: true,
    advanced: stubAdvanced({
      view: resultsView({
        candidateCount: hits.length, truncated: false, hits, ...over,
      }),
      runState: { hash: 'h1' } as never,
    }),
  })
}

function box() {
  return screen.getByPlaceholderText(BOX)
}

function openList() {
  fireEvent.focus(box())
}

beforeEach(() => { window.localStorage.clear() })
afterEach(() => { vi.useRealTimers() })


describe('HeaderSearch — the box', () => {
  it('sends what was typed to the session', () => {
    const session = stubSession()
    renderBox(session)

    fireEvent.change(box(), { target: { value: 'orders' } })

    expect(session.setQuick).toHaveBeenCalledWith({ text: 'orders' })
  })

  it('shows the container a scoped search is clamped to, and unclamps it', () => {
    const session = stubSession({
      quick: { ...DEFAULT_QUICK, scope: { insideUrn: 't1', label: 'orders' } },
    })
    renderBox(session)

    expect(screen.getByText('inside orders')).toBeInTheDocument()

    fireEvent.click(screen.getByRole('button', { name: /search the whole view/i }))
    expect(session.clearScope).toHaveBeenCalledTimes(1)
  })

  it('picks a match mode by its builder label', () => {
    const session = stubSession()
    renderBox(session)

    fireEvent.click(screen.getByRole('button', { name: 'Match: Contains' }))
    fireEvent.click(screen.getByRole('button', { name: 'Starts with' }))

    expect(session.setQuick).toHaveBeenCalledWith({ match: 'prefix' })
  })

  // The list is portalled to document.body, so without these a keyboard
  // user reaches it only by tabbing past the entire app — and lands
  // nowhere at all once it closes.
  it('moves focus into the menu when it opens', () => {
    renderBox(stubSession())

    fireEvent.click(screen.getByRole('button', { name: 'Match: Contains' }))

    expect(screen.getByRole('button', { name: 'Contains' })).toHaveFocus()
  })

  it('returns focus to the trigger when an item is chosen', () => {
    renderBox(stubSession())
    const trigger = screen.getByRole('button', { name: 'Match: Contains' })

    fireEvent.click(trigger)
    fireEvent.click(screen.getByRole('button', { name: 'Starts with' }))

    expect(trigger).toHaveFocus()
  })

  it('shows the wider box placeholder', () => {
    renderBox(stubSession())

    expect(screen.getByPlaceholderText('Search this view…')).toBeInTheDocument()
  })

  it('renders Look in and Match as icon triggers labelled with their current value', () => {
    renderBox(stubSession())

    expect(screen.getByRole('button', { name: 'Look in: Everything' })).toBeInTheDocument()
    expect(screen.getByRole('button', { name: 'Match: Contains' })).toBeInTheDocument()
  })

  it('flags a narrowed Match with a dot, and leaves the default Look in bare', () => {
    const session = stubSession({ quick: { ...DEFAULT_QUICK, match: 'prefix' } })
    renderBox(session)

    const matchTrigger = screen.getByRole('button', { name: 'Match: Starts with' })
    expect(matchTrigger.querySelector('[data-testid="narrowed-dot"]')).not.toBeNull()

    const lookInTrigger = screen.getByRole('button', { name: 'Look in: Everything' })
    expect(lookInTrigger.querySelector('[data-testid="narrowed-dot"]')).toBeNull()
  })

  it('states the current value in the popover header', () => {
    renderBox(stubSession())

    fireEvent.click(screen.getByRole('button', { name: 'Match: Contains' }))

    expect(screen.getByText('Match · Contains')).toBeInTheDocument()
  })

  it('opens the builder from Refine', () => {
    const session = stubSession()
    renderBox(session)

    fireEvent.click(screen.getByRole('button', { name: /refine/i }))

    expect(session.refine).toHaveBeenCalledTimes(1)
  })
})


describe('HeaderSearch — a canvas that searches names by words (the Graph board)', () => {
  const BY_WORDS: QuickQuery = { ...DEFAULT_QUICK, lookIn: 'name', match: 'fulltext' }

  function byWords(over: Partial<ViewSearchSession> = {}) {
    return stubSession({ quick: BY_WORDS, defaultQuick: BY_WORDS, ...over })
  }

  /** A run of the box's search by words, answered with these notes. */
  function answeredWith(notes: string[], over: Partial<ViewSearchSession> = {}) {
    return byWords({
      quick: { ...BY_WORDS, text: 'ledg ent' },
      resultMatchesQuick: true,
      advanced: stubAdvanced({
        view: resultsView({
          candidateCount: 3, truncated: false, hits: [], scopeDiagnostics: { notes },
        }),
        runState: { hash: 'h1' } as never,
      }),
      ...over,
    })
  }

  // Its default is narrower than everything by Contains, so the way back to
  // that is in sight for every reader, not only a Technical one.
  it('shows Look in and Match to a Business reader, unmarked at its default', () => {
    usePersonaStore.setState({ mode: 'business' })
    renderBox(byWords())

    const match = screen.getByRole('button', { name: 'Match: Words' })
    const lookIn = screen.getByRole('button', { name: 'Look in: Name' })
    expect(match.querySelector('[data-testid="narrowed-dot"]')).toBeNull()
    expect(lookIn.querySelector('[data-testid="narrowed-dot"]')).toBeNull()
  })

  it('offers Words first, then the four plain modes', () => {
    const session = byWords()
    renderBox(session)

    fireEvent.click(screen.getByRole('button', { name: 'Match: Words' }))
    const menu = screen.getByRole('dialog', { name: 'Match' })
    expect(within(menu).getAllByRole('button').map((b) => b.textContent)).toEqual([
      'Words', 'Contains', 'Starts with', 'Ends with', 'Is exactly',
    ])

    fireEvent.click(within(menu).getByRole('button', { name: 'Contains' }))
    expect(session.setQuick).toHaveBeenCalledWith({ match: 'substring' })
  })

  it('marks a search widened off its default', () => {
    renderBox(byWords({ quick: { ...BY_WORDS, lookIn: 'everything', match: 'substring' } }))

    expect(screen.getByRole('button', { name: 'Match: Contains' })
      .querySelector('[data-testid="narrowed-dot"]')).not.toBeNull()
    expect(screen.getByRole('button', { name: 'Look in: Everything' })
      .querySelector('[data-testid="narrowed-dot"]')).not.toBeNull()
  })

  it('says on Match when the answer matched each word anywhere in a name', () => {
    renderBox(answeredWith([WORDS_BY_CONTAINS_NOTE]))

    const match = screen.getByRole('button', { name: 'Match: Words' })
    expect(match.querySelector('[data-testid="setting-note-dot"]')).not.toBeNull()

    fireEvent.click(match)
    expect(within(screen.getByRole('dialog', { name: 'Match' }))
      .getByText(WORDS_BY_CONTAINS_NOTE)).toBeInTheDocument()
  })

  it.each([
    ['the answer carries no such note', answeredWith([])],
    ['the answer is to another search than the box holds', answeredWith(
      [WORDS_BY_CONTAINS_NOTE], { resultMatchesQuick: false },
    )],
    ['the box no longer searches by words', answeredWith(
      [WORDS_BY_CONTAINS_NOTE], { quick: { ...BY_WORDS, text: 'ledg ent', match: 'prefix' } },
    )],
  ])('says nothing when %s', (_label, session) => {
    renderBox(session)
    expect(screen.queryByTestId('setting-note-dot')).toBeNull()
  })
})


describe('HeaderSearch — a canvas that searches everything by Contains', () => {
  it('shows a Business reader neither menu', () => {
    usePersonaStore.setState({ mode: 'business' })
    renderBox(stubSession())

    expect(screen.queryByRole('button', { name: /^Match:/ })).toBeNull()
    expect(screen.queryByRole('button', { name: /^Look in:/ })).toBeNull()
  })

  it('offers no Words', () => {
    renderBox(stubSession())

    fireEvent.click(screen.getByRole('button', { name: 'Match: Contains' }))
    expect(within(screen.getByRole('dialog', { name: 'Match' }))
      .queryByRole('button', { name: 'Words' })).toBeNull()
  })
})


describe('HeaderSearch — the status line', () => {
  it('reports the whole candidate count, not the page it rendered', () => {
    const session = stubSession({
      advanced: stubAdvanced({
        view: resultsView({ candidateCount: 1284, truncated: false, hits: [] }),
      }),
    })
    renderBox(session)

    expect(screen.getByText(/1,284 matches/)).toBeInTheDocument()
  })

  it('counts one match in one layer without an English mistake', () => {
    const session = stubSession({
      resolveLayer: vi.fn(() => 'gold'),
      advanced: stubAdvanced({
        view: resultsView({
          candidateCount: 1, truncated: false, hits: [{ node: { urn: 'a' } }],
        }),
      }),
    })
    renderBox(session)

    expect(screen.getByText('1 match · 1 layer')).toBeInTheDocument()
  })

  // "More than this" is what the plus means. With an exact total on the
  // wire there is no more than it — the run was capped, the COUNT was not.
  it('drops the plus when the server sent an exact total', () => {
    const session = stubSession({
      advanced: stubAdvanced({
        view: resultsView({ totalCount: 1284, candidateCount: 50000, truncated: true, hits: [] }),
      }),
    })
    renderBox(session)

    expect(screen.getByText(/1,284 matches/)).toBeInTheDocument()
    expect(screen.queryByText(/1,284\+/)).not.toBeInTheDocument()
  })

  it('keeps the plus when a truncated run could not be counted', () => {
    const session = stubSession({
      advanced: stubAdvanced({
        view: resultsView({ candidateCount: 50000, truncated: true, hits: [] }),
      }),
    })
    renderBox(session)

    expect(screen.getByText(/50,000\+ matches/)).toBeInTheDocument()
  })

  it('counts a Connections search in connections, which no layer holds', () => {
    const session = stubSession({
      resolveLayer: vi.fn(() => 'gold'),
      advanced: stubAdvanced({
        view: resultsView({ totalCount: 8, truncated: false, hits: [], edges: [] }),
      }),
    })
    renderBox(session)

    expect(screen.getByText('8 connections')).toBeInTheDocument()
  })

  it('says what a scan still running has found so far, and how far it is', () => {
    const session = stubSession({
      advanced: stubAdvanced({
        view: resultsView({
          status: 'running', candidateCount: 2210, truncated: false, hits: [],
          progress: { scanned: 3, total: 8, matched: 2210 },
        }),
      }),
    })
    renderBox(session)

    expect(screen.getByText('2,210 found so far · scanning 37% · 0 layers')).toBeInTheDocument()
  })
})


describe('HeaderSearch — opening and closing the list', () => {
  it('opens on focus with what was searched in this view before', () => {
    window.localStorage.setItem(RECENTS_KEY, JSON.stringify(['orders', 'customer id']))
    renderBox(stubSession())

    openList()

    expect(screen.getByText('Recent in this view')).toBeInTheDocument()
    expect(screen.getByRole('option', { name: 'orders' })).toBeInTheDocument()
  })

  // `runNow({ text })`, not a bare `runNow()`: the session's `quick` is
  // still the empty box this render was built from, so the unpatched call
  // dispatched nothing at all and the recent only ran because the
  // debounce happened to pick the text up 300 ms later.
  it('a recent puts its text back in the box and runs THAT', () => {
    window.localStorage.setItem(RECENTS_KEY, JSON.stringify(['orders']))
    const session = stubSession()
    renderBox(session)
    openList()

    fireEvent.click(screen.getByRole('option', { name: 'orders' }))

    expect(session.setQuick).toHaveBeenCalledWith({ text: 'orders' })
    expect(session.runNow).toHaveBeenCalledWith({ text: 'orders' })
  })

  // A combobox promises that `aria-controls` names the popup it has
  // open. It pointed at an id that only existed while there were hit
  // rows, so on an empty box it named nothing at all.
  it('points at the list it actually has open', () => {
    window.localStorage.setItem(RECENTS_KEY, JSON.stringify(['orders']))
    renderBox(stubSession())
    openList()

    expect(box().getAttribute('aria-expanded')).toBe('true')
    const controls = box().getAttribute('aria-controls')
    expect(controls).toBeTruthy()
    expect(document.getElementById(controls as string)).toBe(screen.getByRole('listbox'))
  })

  it('claims nothing open when all it has is the guidance line', () => {
    renderBox(stubSession())
    openList()

    expect(screen.getByText(/searches names, descriptions, tags/i)).toBeInTheDocument()
    expect(box().getAttribute('aria-expanded')).toBe('false')
    expect(box().getAttribute('aria-controls')).toBeNull()
  })

  it('walks the recents with the arrows and runs the one it lands on', () => {
    window.localStorage.setItem(RECENTS_KEY, JSON.stringify(['orders', 'customer id']))
    const session = stubSession()
    renderBox(session)
    openList()

    fireEvent.keyDown(box(), { key: 'ArrowDown' })
    expect(box().getAttribute('aria-activedescendant'))
      .toBe(screen.getAllByRole('option')[1].id)

    fireEvent.keyDown(box(), { key: 'Enter' })

    expect(session.setQuick).toHaveBeenCalledWith({ text: 'customer id' })
    expect(session.runNow).toHaveBeenCalledWith({ text: 'customer id' })
  })

  it('a keystroke re-opens a list Escape put away', () => {
    renderBox(stubSession())
    openList()
    fireEvent.keyDown(box(), { key: 'Escape' })
    expect(screen.queryByText('Recent in this view')).not.toBeInTheDocument()

    fireEvent.change(box(), { target: { value: 'o' } })

    expect(screen.getByText(/searches names, descriptions, tags/i)).toBeInTheDocument()
  })

  it('closes on a click outside it', () => {
    renderBox(answering([hit('orders')]))
    openList()
    expect(screen.getByRole('listbox')).toBeInTheDocument()

    fireEvent.mouseDown(document.body)

    expect(screen.queryByRole('listbox')).not.toBeInTheDocument()
  })

  it('closes when Tab takes the user on', () => {
    renderBox(answering([hit('orders')]))
    openList()

    fireEvent.keyDown(box(), { key: 'Tab' })

    expect(screen.queryByRole('listbox')).not.toBeInTheDocument()
  })

  // The Look-in and Match popovers are portalled `role="dialog"` surfaces
  // OUTSIDE the box's DOM. Reading a click in one as "clicked away" put
  // the list away the moment the user went to narrow the search.
  it('stays open while one of the box\'s own popovers is used', () => {
    renderBox(answering([hit('orders')]))
    openList()

    // The Match menu, not Look in: opening Look in fetches the view's
    // property keys, and this spec is about the click, not the fetch.
    const trigger = screen.getByRole('button', { name: 'Match: Contains' })
    fireEvent.mouseDown(trigger)
    fireEvent.click(trigger)
    fireEvent.mouseDown(screen.getByRole('button', { name: 'Starts with' }))

    expect(screen.getByRole('listbox')).toBeInTheDocument()
  })

  // A click into any OTHER portalled `role="dialog"` — the onboarding
  // tour, an admin/versioning drawer — is a click away, not a click in
  // one of the box's own popovers. Only the Look-in/Match popovers may
  // hold the list open.
  it('closes on a click into an unrelated dialog, not just a click outside all of them', () => {
    renderBox(answering([hit('orders')]))
    openList()
    expect(screen.getByRole('listbox')).toBeInTheDocument()

    const tour = document.createElement('div')
    tour.setAttribute('role', 'dialog')
    document.body.appendChild(tour)

    fireEvent.mouseDown(tour)

    expect(screen.queryByRole('listbox')).not.toBeInTheDocument()
    document.body.removeChild(tour)
  })

  it('stays shut while a two-character query has nothing to report yet', () => {
    renderBox(stubSession({ quick: { ...DEFAULT_QUICK, text: 'or' } }))

    openList()

    expect(screen.queryByRole('listbox')).not.toBeInTheDocument()
    expect(screen.queryByText(/searches names, descriptions, tags/i)).not.toBeInTheDocument()
  })
})


describe('HeaderSearch — a standing answer that is no longer the question', () => {
  // The held answer is what keeps the list from blinking out between
  // keystrokes. It must not be allowed to make a CLAIM about the text
  // that is in the box now — "nothing contains zzz" said before anyone
  // asked about "zzz" is simply false.
  it('does not call a zero a zero until the new word has been asked', () => {
    const zeroed = stubSession({
      quick: { ...DEFAULT_QUICK, text: 'zzzq' },
      resultMatchesQuick: true,
      advanced: stubAdvanced({
        view: resultsView({ candidateCount: 0, truncated: false, hits: [] }),
        runState: { hash: 'h1' } as never,
      }),
    })
    const { rerender } = renderBox(zeroed)
    openList()
    expect(screen.getByText('Nothing in this view contains "zzzq"')).toBeInTheDocument()

    // One character deleted. The standing result still answers "zzzq";
    // nothing has been dispatched for "zzz" yet.
    rerender(boxOf(stubSession({
      quick: { ...DEFAULT_QUICK, text: 'zzz' },
      resultMatchesQuick: false,
      advanced: zeroed.advanced,
    })))

    expect(screen.queryByText('Nothing in this view contains "zzz"')).not.toBeInTheDocument()
  })

  // Whether a listbox is on screen and whether the box SAYS one is are
  // two answers to one question. They were worked out in two files, and
  // came apart on exactly the states neither had in mind: both of these
  // draw a card over rows the box was still holding, while the combobox
  // went on naming elements that were not in the document.
  it('claims no list when a failed run replaced the rows it held', () => {
    const answered = answering([hit('orders'), hit('orders_daily')])
    const { rerender } = renderBox(answered)
    openList()
    expect(screen.getByRole('listbox')).toBeInTheDocument()

    const failed = stubSession({
      quick: { ...DEFAULT_QUICK, text: 'orders' },
      advanced: stubAdvanced({
        view: {
          kind: 'error', query: {},
          message: 'Query deadline exceeded', elapsedMs: 9,
        } as unknown as PanelView,
      }),
    })
    rerender(boxOf(failed))

    expect(screen.getByText('Query deadline exceeded')).toBeInTheDocument()
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument()
    expect(box().getAttribute('aria-expanded')).toBe('false')
    expect(box().getAttribute('aria-controls')).toBeNull()
    expect(box().getAttribute('aria-activedescendant')).toBeNull()

    // The arrows have nothing to walk, and ↵ still asks again — a failed
    // search stays retryable.
    fireEvent.keyDown(box(), { key: 'ArrowDown' })
    expect(box().getAttribute('aria-activedescendant')).toBeNull()

    fireEvent.keyDown(box(), { key: 'Enter' })
    expect(failed.runNow).toHaveBeenCalledTimes(1)
    expect(failed.revealHit).not.toHaveBeenCalled()
  })

  it('claims no list when one character replaced the rows it held', () => {
    const answered = answering([hit('orders'), hit('orders_daily')])
    const { rerender } = renderBox(answered)
    openList()

    const oneChar = stubSession({
      quick: { ...DEFAULT_QUICK, text: 'o' },
      resultMatchesQuick: false,
      advanced: answered.advanced,
    })
    rerender(boxOf(oneChar))

    expect(screen.getByText('Keep typing — or press ↵ to search for "o"'))
      .toBeInTheDocument()
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument()
    expect(box().getAttribute('aria-expanded')).toBe('false')
    expect(box().getAttribute('aria-controls')).toBeNull()
    expect(box().getAttribute('aria-activedescendant')).toBeNull()

    fireEvent.keyDown(box(), { key: 'ArrowDown' })
    fireEvent.keyDown(box(), { key: 'Enter' })
    expect(oneChar.runNow).toHaveBeenCalledTimes(1)
    expect(oneChar.revealHit).not.toHaveBeenCalled()
  })

  it('keeps the rows it has, and says they are not the answer yet', () => {
    const answered = answering([hit('orders'), hit('orders_daily')])
    const { rerender } = renderBox(answered)
    openList()

    rerender(boxOf(stubSession({
      quick: { ...DEFAULT_QUICK, text: 'orders_' },
      resultMatchesQuick: false,
      advanced: answered.advanced,
    })))

    expect(screen.getAllByRole('option')).toHaveLength(2)
    expect(screen.getByTestId('dropdown-rows').className).toContain('opacity-60')
  })
})


describe('HeaderSearch — the keyboard', () => {
  it('walks the rows with the arrows, and says which one it is on', () => {
    renderBox(answering([hit('a'), hit('b'), hit('c')]))
    openList()

    const options = () => screen.getAllByRole('option')
    expect(box().getAttribute('aria-activedescendant')).toBe(options()[0].id)

    fireEvent.keyDown(box(), { key: 'ArrowDown' })
    expect(box().getAttribute('aria-activedescendant')).toBe(options()[1].id)
    expect(options()[1].getAttribute('aria-selected')).toBe('true')

    fireEvent.keyDown(box(), { key: 'End' })
    expect(box().getAttribute('aria-activedescendant')).toBe(options()[2].id)

    // Wrapping: the list is ten rows at most, and a user holding ↓ should
    // come back round rather than stick.
    fireEvent.keyDown(box(), { key: 'ArrowDown' })
    expect(box().getAttribute('aria-activedescendant')).toBe(options()[0].id)

    fireEvent.keyDown(box(), { key: 'ArrowUp' })
    expect(box().getAttribute('aria-activedescendant')).toBe(options()[2].id)
  })

  it('Enter reveals the highlighted match on the canvas', () => {
    const session = answering([hit('orders'), hit('orders_daily', [anc('crm')])])
    renderBox(session)
    openList()

    fireEvent.keyDown(box(), { key: 'ArrowDown' })
    fireEvent.keyDown(box(), { key: 'Enter' })

    expect(session.revealHit).toHaveBeenCalledWith('urn:orders_daily', [anc('crm')])
    expect(session.runNow).not.toHaveBeenCalled()
  })

  it('Enter asks again when the last run failed — the only way back', () => {
    const session = stubSession({
      quick: { ...DEFAULT_QUICK, text: 'orders' },
      advanced: stubAdvanced({
        view: {
          kind: 'error', query: {},
          message: 'Query deadline exceeded', elapsedMs: 9,
        } as unknown as PanelView,
      }),
    })
    renderBox(session)
    openList()

    expect(screen.getByText('Query deadline exceeded')).toBeInTheDocument()

    fireEvent.keyDown(box(), { key: 'Enter' })
    expect(session.runNow).toHaveBeenCalledTimes(1)
    expect(session.revealHit).not.toHaveBeenCalled()
  })

  it('⌘Enter escalates to the whole result set', () => {
    const session = answering([hit('orders')])
    renderBox(session)
    openList()

    fireEvent.keyDown(box(), { key: 'Enter', metaKey: true })

    expect(session.openPanel).toHaveBeenCalledTimes(1)
    expect(session.revealHit).not.toHaveBeenCalled()
  })

  it('Escape puts the list away first and clears the query second', () => {
    const session = answering([hit('orders')])
    renderBox(session)
    openList()

    fireEvent.keyDown(box(), { key: 'Escape' })
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument()
    expect(session.clearQuery).not.toHaveBeenCalled()

    fireEvent.keyDown(box(), { key: 'Escape' })
    expect(session.clearQuery).toHaveBeenCalledTimes(1)
  })
})


describe('HeaderSearch — picking', () => {
  it('reveals the hit, closes the list and keeps the query', () => {
    const session = answering([hit('orders_daily', [anc('crm'), anc('public')])])
    renderBox(session)
    openList()

    fireEvent.click(screen.getAllByRole('option')[0])

    expect(session.revealHit).toHaveBeenCalledWith(
      'urn:orders_daily', [anc('crm'), anc('public')],
    )
    expect(screen.queryByRole('listbox')).not.toBeInTheDocument()
    expect(session.clearQuery).not.toHaveBeenCalled()
    expect(session.setQuick).not.toHaveBeenCalled()
  })

  it('remembers what was picked, for the next empty box', () => {
    renderBox(answering([hit('orders_daily')]))
    openList()

    fireEvent.click(screen.getAllByRole('option')[0])

    expect(JSON.parse(window.localStorage.getItem(RECENTS_KEY) ?? '[]'))
      .toEqual(['orders'])
  })

  it('remembers a search that found something, without a pick', () => {
    renderBox(answering([hit('orders_daily')]))

    expect(JSON.parse(window.localStorage.getItem(RECENTS_KEY) ?? '[]'))
      .toEqual(['orders'])
  })

  it('does not remember a search that found nothing', () => {
    renderBox(answering([], { candidateCount: 0 }))

    expect(window.localStorage.getItem(RECENTS_KEY)).toBeNull()
  })

  it('a crumb reveals that ancestor, not the hit', () => {
    const session = answering([
      hit('customer_id', [anc('crm'), anc('public'), anc('customers')]),
    ])
    renderBox(session)
    openList()

    fireEvent.click(screen.getByRole('button', { name: 'public' }))

    expect(session.revealHit).toHaveBeenCalledWith('urn:public', [anc('crm')])
  })
})


describe('HeaderSearch — where the reveal landed', () => {
  it('says which level it is showing when the hit could not be opened', async () => {
    const session = answering([hit('customer_id', [anc('crm'), anc('public')])])
    session.revealHit = vi.fn(async () => ({
      landedOn: 'ancestor' as const, urn: 'urn:public', displayName: 'public',
    }))
    renderBox(session)
    openList()

    await act(async () => {
      fireEvent.click(screen.getAllByRole('option')[0])
    })

    expect(screen.getByText(
      "Showing public — customer_id couldn't be opened",
    )).toBeInTheDocument()
  })

  it('drops the note after four seconds, leaving the count behind', async () => {
    vi.useFakeTimers()
    const session = answering([hit('customer_id', [anc('crm')])])
    session.revealHit = vi.fn(async () => ({
      landedOn: 'ancestor' as const, urn: 'urn:crm', displayName: 'crm',
    }))
    renderBox(session)
    openList()

    await act(async () => {
      fireEvent.click(screen.getAllByRole('option')[0])
    })
    expect(screen.getByText(/couldn't be opened/)).toBeInTheDocument()

    await act(async () => { vi.advanceTimersByTime(4000) })

    expect(screen.queryByText(/couldn't be opened/)).not.toBeInTheDocument()
    expect(screen.getByText(/1 match/)).toBeInTheDocument()
  })

  it('says nothing when the reveal landed on the hit', async () => {
    const session = answering([hit('customer_id', [anc('crm')])])
    renderBox(session)
    openList()

    await act(async () => {
      fireEvent.click(screen.getAllByRole('option')[0])
    })

    expect(screen.queryByText(/couldn't be opened/)).not.toBeInTheDocument()
  })

  it('clears a standing note when the next pick reaches its hit', async () => {
    const session = answering([hit('customer_id', [anc('crm')])])
    session.revealHit = vi.fn()
      .mockResolvedValueOnce({ landedOn: 'ancestor', urn: 'urn:crm', displayName: 'crm' })
      .mockResolvedValueOnce({ landedOn: 'hit', urn: 'urn:customer_id', displayName: 'customer_id' })
    renderBox(session)
    openList()

    await act(async () => { fireEvent.click(screen.getAllByRole('option')[0]) })
    expect(screen.getByText(/couldn't be opened/)).toBeInTheDocument()

    openList()
    await act(async () => { fireEvent.click(screen.getAllByRole('option')[0]) })

    // A note that outlives the miss it describes is a lie about where the
    // canvas is standing.
    expect(screen.queryByText(/couldn't be opened/)).not.toBeInTheDocument()
  })

  it('restarts the four seconds when the same near-miss repeats', async () => {
    vi.useFakeTimers()
    const session = answering([hit('customer_id', [anc('crm')])])
    session.revealHit = vi.fn(async () => ({
      landedOn: 'ancestor' as const, urn: 'urn:crm', displayName: 'crm',
    }))
    renderBox(session)
    openList()

    await act(async () => { fireEvent.click(screen.getAllByRole('option')[0]) })
    await act(async () => { vi.advanceTimersByTime(3000) })
    expect(screen.getByText(/couldn't be opened/)).toBeInTheDocument()

    openList()
    await act(async () => { fireEvent.click(screen.getAllByRole('option')[0]) })
    await act(async () => { vi.advanceTimersByTime(3000) })

    // Identical TEXT, so a note keyed on the string alone never re-armed
    // its timer: the first one expired on schedule and took the second
    // with it, one second after the reader had earned a fresh four.
    expect(screen.getByText(/couldn't be opened/)).toBeInTheDocument()

    await act(async () => { vi.advanceTimersByTime(1100) })
    expect(screen.queryByText(/couldn't be opened/)).not.toBeInTheDocument()
  })

  // Nothing on the spine opened — there is no level to name, and
  // "Showing  — …" is not a sentence.
  it('names no level when the walk opened none', async () => {
    const session = answering([hit('customer_id', [anc('crm')])])
    session.revealHit = vi.fn(async () => ({
      landedOn: 'ancestor' as const, urn: '', displayName: '',
    }))
    renderBox(session)
    openList()

    await act(async () => {
      fireEvent.click(screen.getAllByRole('option')[0])
    })

    expect(screen.getByText("customer_id couldn't be opened")).toBeInTheDocument()
  })
})


describe('HeaderSearch — prefetch', () => {
  it('warms the spine of the row the user has settled on', () => {
    vi.useFakeTimers()
    const session = answering([hit('orders', [anc('crm')]), hit('orders_daily')])
    renderBox(session)
    openList()

    vi.advanceTimersByTime(149)
    expect(session.prefetchHit).not.toHaveBeenCalled()

    vi.advanceTimersByTime(1)
    expect(session.prefetchHit).toHaveBeenCalledWith('urn:orders', [anc('crm')])
  })

  it('does not warm a row the arrows only passed through', () => {
    vi.useFakeTimers()
    const session = answering([hit('orders', [anc('crm')]), hit('orders_daily')])
    renderBox(session)
    openList()

    vi.advanceTimersByTime(100)
    fireEvent.keyDown(box(), { key: 'ArrowDown' })
    vi.advanceTimersByTime(100)
    expect(session.prefetchHit).not.toHaveBeenCalled()

    vi.advanceTimersByTime(50)
    expect(session.prefetchHit).toHaveBeenCalledTimes(1)
    expect(session.prefetchHit).toHaveBeenCalledWith('urn:orders_daily', [])
  })

  // The held rows survive a failed run so they can dim rather than
  // vanish, but nothing is rendered for them while an error card is up
  // (`listboxKind` says 'none'). Warming a row nobody can see is a
  // wasted round trip.
  it('does not warm a held row that an error card is standing in front of', () => {
    vi.useFakeTimers()
    const answered = answering([hit('orders', [anc('crm')]), hit('orders_daily')])
    const { rerender } = renderBox(answered)
    openList()

    const failed = stubSession({
      quick: { ...DEFAULT_QUICK, text: 'orders' },
      advanced: stubAdvanced({
        view: {
          kind: 'error', query: {},
          message: 'Query deadline exceeded', elapsedMs: 9,
        } as unknown as PanelView,
      }),
    })
    rerender(boxOf(failed))

    vi.advanceTimersByTime(200)

    expect(failed.prefetchHit).not.toHaveBeenCalled()
  })
})

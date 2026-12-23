/**
 * The dropdown's arithmetic, away from the surface that renders it.
 *
 * Three questions the list has to answer about a hit — which ten of them
 * to show, WHY each one is in the list, and where it lives — and all
 * three are pure functions of the result page plus the text in the box.
 * The component only draws them.
 */
import { describe, expect, it } from 'vitest'

import { DEFAULT_QUICK } from '@/components/canvas/search/session/quickPredicate'
import type { QuickQuery } from '@/components/canvas/search/session/quickPredicate'
import type { AncestorRef, SearchHit } from '@/types/search'

import {
    TOP_MATCHES, depthNote, formatPath, listboxKind, narrowingHints, nothingFound,
    topMatches, whyLabel, wideningHints,
} from '../dropdownModel'


function hit(displayName: string, highlights: { field: string; snippet: string }[] = []): SearchHit {
    return {
        node: { urn: `urn:${displayName}`, displayName, entityType: 'dataset', properties: {} },
        ancestorPath: [],
        highlights,
    } as unknown as SearchHit
}

function query(text: string): QuickQuery {
    return { ...DEFAULT_QUICK, text }
}

function anc(displayName: string): AncestorRef {
    return { urn: `urn:${displayName}`, displayName, entityType: 'container' }
}


describe('topMatches', () => {
    it('caps the list at ten', () => {
        const hits = Array.from({ length: 25 }, (_, i) => hit(`n${i}`))

        expect(topMatches(hits)).toHaveLength(TOP_MATCHES)
        expect(TOP_MATCHES).toBe(10)
    })

    it('keeps the server\'s order — the ranking is the backend\'s answer, not ours', () => {
        const hits = [hit('zebra'), hit('apple'), hit('mango')]

        expect(topMatches(hits).map((h) => h.node.displayName))
            .toEqual(['zebra', 'apple', 'mango'])
    })

    it('takes a smaller cap, and survives a page the server did not send', () => {
        expect(topMatches([hit('a'), hit('b'), hit('c')], 2)).toHaveLength(2)
        expect(topMatches(null)).toEqual([])
        expect(topMatches(undefined)).toEqual([])
    })
})


describe('whyLabel — the name tiers', () => {
    it('reads the whole name as an exact one, whatever the casing', () => {
        expect(whyLabel(hit('Orders'), query('orders')).label).toBe('Name is exactly')
    })

    it('reads a prefix as a prefix', () => {
        expect(whyLabel(hit('orders_daily'), query('orders')).label).toBe('Name starts with')
    })

    it('reads a separated word as a word', () => {
        expect(whyLabel(hit('daily_orders_v2'), query('orders')).label)
            .toBe('Name contains the word')
    })

    it('falls to the plain containment when the word runs into its neighbours', () => {
        expect(whyLabel(hit('reorders'), query('order')).label).toBe('Name contains')
    })

    it('answers about the name before it looks at any highlight', () => {
        const h = hit('orders_daily', [{ field: 'description', snippet: '…' }])

        expect(whyLabel(h, query('orders')).label).toBe('Name starts with')
    })
})


describe('whyLabel — the other fields', () => {
    it('names the description', () => {
        const h = hit('customers', [{ field: 'description', snippet: '…orders…' }])

        expect(whyLabel(h, query('orders'))).toEqual({
            label: 'In description', field: 'description',
        })
    })

    it('names a tag', () => {
        const h = hit('customers', [{ field: 'tags', snippet: 'orders' }])

        expect(whyLabel(h, query('orders')).label).toBe('Tag')
    })

    it('unwraps a property key', () => {
        const h = hit('customers', [{ field: 'property:owner', snippet: 'orders-team' }])

        expect(whyLabel(h, query('orders'))).toEqual({
            label: 'Property owner', field: 'property:owner',
        })
    })

    it('calls the qualified name the path, the way the rest of the UI does', () => {
        const h = hit('customers', [{ field: 'qualifiedName', snippet: 'db.orders.customers' }])

        expect(whyLabel(h, query('orders')).label).toBe('In path')
    })

    it('says only that it matched when the server sent no highlight at all', () => {
        expect(whyLabel(hit('customers'), query('orders')))
            .toEqual({ label: 'Matched', field: '' })
    })

    it('ignores the surrounding whitespace the box happily accepts', () => {
        expect(whyLabel(hit('orders'), query('  orders  ')).label).toBe('Name is exactly')
    })
})


describe('formatPath', () => {
    it('shows every crumb at three levels — an ellipsis would hide nothing', () => {
        const path = [anc('crm'), anc('public'), anc('customers')]
        const { crumbs, depth } = formatPath(path)

        expect(depth).toBe(3)
        expect(crumbs).toEqual([
            { ancestor: path[0], index: 0 },
            { ancestor: path[1], index: 1 },
            { ancestor: path[2], index: 2 },
        ])
    })

    // The index is the crumb's place in the WHOLE path, not in what
    // survived the elision: revealing a crumb slices the path with it,
    // and a renderer that recovered the number by searching the array
    // would hand back the wrong one for a repeated name.
    it('keeps the first and the last two, and elides the middle at four', () => {
        const path = [anc('crm'), anc('public'), anc('customers'), anc('columns')]
        const { crumbs } = formatPath(path)

        expect(crumbs).toEqual([
            { ancestor: path[0], index: 0 },
            { ellipsis: true },
            { ancestor: path[2], index: 2 },
            { ancestor: path[3], index: 3 },
        ])
    })

    it('takes its own head and tail', () => {
        const path = [anc('a'), anc('b'), anc('c'), anc('d'), anc('e')]

        expect(formatPath(path, { head: 2, tail: 1 })).toMatchObject({
            crumbs: [
                { ancestor: path[0], index: 0 },
                { ancestor: path[1], index: 1 },
                { ellipsis: true },
                { ancestor: path[4], index: 4 },
            ],
        })
    })

    it('spells the whole path out for the title, elided or not', () => {
        const path = [anc('crm'), anc('public'), anc('customers'), anc('columns')]

        expect(formatPath(path).full).toBe('crm › public › customers › columns')
    })

    it('has nothing to say about a top-level hit', () => {
        expect(formatPath([])).toEqual({ crumbs: [], depth: 0, full: '' })
    })
})


describe('depthNote', () => {
    it('stays quiet while the path is short enough to read', () => {
        expect(depthNote(0)).toBeNull()
        expect(depthNote(2)).toBeNull()
    })

    it('says how deep it is from three levels down', () => {
        expect(depthNote(3)).toBe('3 levels deep')
        expect(depthNote(6)).toBe('6 levels deep')
    })
})


describe('narrowingHints', () => {
    it('says nothing about a result set a person can actually read', () => {
        expect(narrowingHints(200, DEFAULT_QUICK)).toEqual([])
        expect(narrowingHints(0, DEFAULT_QUICK)).toEqual([])
        expect(narrowingHints(null, DEFAULT_QUICK)).toEqual([])
    })

    it('offers both ways in from two hundred and one', () => {
        expect(narrowingHints(201, DEFAULT_QUICK)).toEqual([
            { label: 'Names only', patch: { lookIn: 'name' } },
            { label: 'Starts with', patch: { match: 'prefix' } },
        ])
    })

    // A hint that is already on is not a hint — it is a button that does
    // nothing, offered at the exact moment the user is looking for help.
    it('drops the one the user has already taken', () => {
        expect(narrowingHints(5000, { ...DEFAULT_QUICK, lookIn: 'name' })).toEqual([
            { label: 'Starts with', patch: { match: 'prefix' } },
        ])
        expect(narrowingHints(5000, { ...DEFAULT_QUICK, match: 'prefix' })).toEqual([
            { label: 'Names only', patch: { lookIn: 'name' } },
        ])
    })

    it('has nothing left to suggest once both are narrowed', () => {
        expect(narrowingHints(5000, {
            ...DEFAULT_QUICK, lookIn: 'name', match: 'prefix',
        })).toEqual([])
    })
})


// Nothing found: only a search that finds more can help.
describe('wideningHints and nothingFound', () => {
    it('offers nothing past the broadest search, and says what that was', () => {
        expect(wideningHints(DEFAULT_QUICK)).toEqual([])
        expect(nothingFound('ord', DEFAULT_QUICK)).toBe('Nothing in this view contains "ord"')
    })

    it('undoes each narrowing, one click each', () => {
        const quick = { ...DEFAULT_QUICK, match: 'exact' as const, lookIn: { property: 'owner' },
            scope: { insideUrn: 'urn:s', label: 'Sales' } }
        expect(wideningHints(quick)).toEqual([
            { label: 'Contains', patch: { match: 'substring' } },
            { label: 'Look in everything', patch: { lookIn: 'everything' } },
            { label: 'Whole view', patch: { scope: 'view' } },
        ])
        expect(nothingFound('ord', quick)).toBe('No owner value inside Sales is exactly "ord"')
        expect(nothingFound('pii', { ...DEFAULT_QUICK, lookIn: 'tags' })).toBe('No tag in this view contains "pii"')
    })
})


describe('a search by words', () => {
    function byWords(text: string): QuickQuery {
        return { ...DEFAULT_QUICK, text, lookIn: 'name', match: 'fulltext' }
    }

    it('says a hit was found by the words of its name', () => {
        expect(whyLabel(hit('general_ledger_entries'), byWords('ledg ent')))
            .toEqual({ label: 'Words in the name', field: 'displayName' })
    })

    it('still says exactly, and starts with, first', () => {
        expect(whyLabel(hit('ledger'), byWords('ledger')).label).toBe('Name is exactly')
        expect(whyLabel(hit('ledger_entries'), byWords('ledger')).label).toBe('Name starts with')
    })

    it('says what a hit matched by Contains holds, on a graph whose names are not kept as words', () => {
        expect(whyLabel(hit('general_ledger'), byWords('edger')).label).toBe('Name contains')
    })

    it('widens one word to Contains, and to everything', () => {
        expect(wideningHints(byWords('ledg'))).toEqual([
            { label: 'Contains', patch: { match: 'substring' } },
            { label: 'Look in everything', patch: { lookIn: 'everything' } },
        ])
    })

    // Several words are looked for each on its own; Contains looks for the text whole,
    // which finds something else, not more.
    it('offers several words no Contains, and no look elsewhere', () => {
        expect(wideningHints(byWords('ledg ent'))).toEqual([])
        expect(wideningHints({ ...byWords('ledg ent'), scope: { insideUrn: 'urn:s', label: 'Sales' } }))
            .toEqual([{ label: 'Whole view', patch: { scope: 'view' } }])
    })

    it('says what it looked for', () => {
        expect(nothingFound('ledg ent', byWords('ledg ent')))
            .toBe('No name in this view has words starting with "ledg ent"')
    })
})


/** A box with nothing in it and nothing to say. Each spec turns on the
 *  one fact it is about. */
const QUIET = {
    rows: 0, recents: 0, error: false, oneChar: false, stale: false, textEmpty: true,
}

describe('listboxKind', () => {
    it('offers the hits when there are hits', () => {
        expect(listboxKind({ ...QUIET, textEmpty: false, rows: 4 })).toBe('rows')
    })

    it('offers them even when they answer a slightly older word', () => {
        expect(listboxKind({ ...QUIET, textEmpty: false, rows: 4, stale: true }))
            .toBe('rows')
    })

    it('offers the recents to an empty box that has some', () => {
        expect(listboxKind({ ...QUIET, recents: 3 })).toBe('recents')
    })

    it('has no list for an empty box with no history', () => {
        expect(listboxKind(QUIET)).toBe('none')
    })

    // The three that a combobox got wrong by deriving "is there a list?"
    // in one file and "what do I draw?" in another: each of these draws a
    // card, not a list, so the box must not claim one is open.
    it('has no list behind an error card, whatever rows were left over', () => {
        expect(listboxKind({ ...QUIET, textEmpty: false, rows: 8, error: true }))
            .toBe('none')
    })

    it('has no list behind the one-character hint that outranks stale rows', () => {
        expect(listboxKind({
            ...QUIET, textEmpty: false, rows: 8, oneChar: true, stale: true,
        })).toBe('none')
    })

    it('has no list behind the hint when nothing has come back at all', () => {
        expect(listboxKind({ ...QUIET, textEmpty: false, oneChar: true })).toBe('none')
    })

    it('has no list behind a zero — there is nothing to put in it', () => {
        expect(listboxKind({ ...QUIET, textEmpty: false })).toBe('none')
    })

    // An empty box is answering nothing, so its recents outrank anything
    // the last query left behind.
    it('reads the empty box before it reads what is held', () => {
        expect(listboxKind({ ...QUIET, rows: 8, recents: 2 })).toBe('recents')
        expect(listboxKind({ ...QUIET, rows: 8, error: true })).toBe('none')
    })
})

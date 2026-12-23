/**
 * The quick-query model behind the canvas header search box: what a
 * typed word compiles to on the wire, and how the same word filters
 * already-loaded rows locally.
 *
 * Two things are load-bearing here:
 *   * the two-character floor — one letter matches most of a view, and
 *     the debounced lane would pay for a full scan on every keystroke.
 *     Enter opts out of it (``minLength: 1``), which is what makes
 *     "< 2 chars waits for Enter" true rather than "< 2 chars is
 *     unsearchable";
 *   * the scoped shape — an "inside ‹container›" chip has to produce the
 *     SAME predicate the builder produces for that row, because Refine
 *     opens on the committed draft and the panel must show the identical
 *     condition rows the header just ran.
 */
import { readFileSync } from 'node:fs'
import { resolve } from 'node:path'
import { describe, expect, it } from 'vitest'

import {
    DEFAULT_QUICK, WORDS_BY_CONTAINS_NOTE, buildQuickPredicate, matchesQuick, mergeQuick, type QuickQuery,
} from '../quickPredicate'


function quick(partial: Partial<QuickQuery> = {}): QuickQuery {
    return { ...DEFAULT_QUICK, text: 'customer', ...partial }
}


describe('buildQuickPredicate — Look in', () => {
    it('"everything" targets `any` — a bare word matches name, path, description, tags and property values', () => {
        expect(buildQuickPredicate(quick())).toEqual({
            kind: 'text', target: 'any', value: 'customer', match: 'substring',
        })
    })

    it.each([
        ['name', 'name'],
        ['description', 'description'],
        ['tags', 'tags'],
    ] as const)('"%s" narrows the target to `%s`', (lookIn, target) => {
        expect(buildQuickPredicate(quick({ lookIn }))).toEqual({
            kind: 'text', target, value: 'customer', match: 'substring',
        })
    })

    it('a property key targets `property` and carries the key', () => {
        expect(buildQuickPredicate(quick({ lookIn: { property: 'logicalType' } }))).toEqual({
            kind: 'text', target: 'property', propertyKey: 'logicalType',
            value: 'customer', match: 'substring',
        })
    })
})


describe('buildQuickPredicate — Match', () => {
    it.each(['substring', 'prefix', 'suffix', 'exact'] as const)(
        '"%s" passes straight through as the wire match mode',
        (match) => {
            expect(buildQuickPredicate(quick({ match }))).toMatchObject({ match })
        },
    )
})


describe('buildQuickPredicate — length floor', () => {
    it('is null under two characters, so a debounced keystroke dispatches nothing', () => {
        expect(buildQuickPredicate(quick({ text: 'c' }))).toBeNull()
    })

    it('is null for whitespace that trims away to nothing', () => {
        expect(buildQuickPredicate(quick({ text: '   ' }))).toBeNull()
    })

    it('runs at exactly two characters', () => {
        expect(buildQuickPredicate(quick({ text: 'cu' }))).toMatchObject({ value: 'cu' })
    })

    it('trims the value it sends', () => {
        expect(buildQuickPredicate(quick({ text: '  customer  ' }))).toMatchObject({ value: 'customer' })
    })

    it('an explicit floor of 1 (what Enter passes) builds the single-character query', () => {
        expect(buildQuickPredicate(quick({ text: 'c' }), 1)).toEqual({
            kind: 'text', target: 'any', value: 'c', match: 'substring',
        })
    })

    it('is null for empty text even at a floor of 1 — Enter on an empty box runs nothing', () => {
        expect(buildQuickPredicate(quick({ text: '' }), 1)).toBeNull()
    })
})


describe('buildQuickPredicate — scope', () => {
    it('view scope is the bare leaf — the server resolves the view\'s own roots', () => {
        expect(buildQuickPredicate(quick())).toEqual({
            kind: 'text', target: 'any', value: 'customer', match: 'substring',
        })
    })

    it('a container scope ANDs a descendantOf row beside the leaf', () => {
        const predicate = buildQuickPredicate(
            quick({ scope: { insideUrn: 'urn:db:orders', label: 'Orders' } }),
        )
        expect(predicate).toEqual({
            kind: 'group',
            op: 'and',
            children: [
                { kind: 'text', target: 'any', value: 'customer', match: 'substring' },
                // 'any' is the FE-only hint that routes ConditionRow to the
                // any-node picker — a scoped container is usually deeper than
                // the view's top-level roots.
                { kind: 'descendantOf', urns: ['urn:db:orders'], uiScope: 'any' },
            ],
        })
    })

    it('the length floor still applies inside a scope', () => {
        expect(buildQuickPredicate(
            quick({ text: 'c', scope: { insideUrn: 'urn:db:orders', label: 'Orders' } }),
        )).toBeNull()
    })
})


describe('matchesQuick', () => {
    it.each([
        ['substring', 'Customer Orders', 'tomer', true],
        ['substring', 'Customer Orders', 'zzz', false],
        ['prefix', 'Customer Orders', 'cust', true],
        ['prefix', 'Customer Orders', 'orders', false],
        ['suffix', 'Customer Orders', 'orders', true],
        ['suffix', 'Customer Orders', 'customer', false],
        ['exact', 'Customer Orders', 'customer orders', true],
        ['exact', 'Customer Orders', 'customer', false],
    ] as const)('%s: %s vs "%s" → %s', (match, name, text, expected) => {
        expect(matchesQuick(name, quick({ match, text }))).toBe(expected)
    })

    it('is case-insensitive in both directions', () => {
        expect(matchesQuick('CUSTOMER', quick({ text: 'customer', match: 'exact' }))).toBe(true)
        expect(matchesQuick('customer', quick({ text: 'CUSTOMER', match: 'exact' }))).toBe(true)
    })

    it('an empty query matches everything — the row box shows all loaded children', () => {
        expect(matchesQuick('anything at all', quick({ text: '' }))).toBe(true)
        expect(matchesQuick('anything at all', quick({ text: '  ' }))).toBe(true)
    })

    it('matches on one character — the local filter has no length floor', () => {
        expect(matchesQuick('Customer', quick({ text: 'c', match: 'prefix' }))).toBe(true)
    })

    it('abstains when the query looks at a description — a name cannot answer for it', () => {
        // The row would be hidden on its name alone, but the server may
        // well return it as a hit on its description. Passing is the safe
        // error; hiding a real match is not.
        expect(matchesQuick('Orders', quick({ text: 'customer', lookIn: 'description' }))).toBe(true)
    })

    it.each([
        ['tags', 'tags' as const],
        ['a property key', { property: 'logicalType' } as const],
    ])('abstains for %s too', (_label, lookIn) => {
        expect(matchesQuick('Orders', quick({ text: 'customer', lookIn }))).toBe(true)
    })

    it('still filters for the two look-ins a name CAN answer for', () => {
        expect(matchesQuick('Orders', quick({ text: 'customer', lookIn: 'name' }))).toBe(false)
        expect(matchesQuick('Orders', quick({ text: 'customer', lookIn: 'everything' }))).toBe(false)
    })
})


describe('mergeQuick — a search by words looks in names', () => {
    const byWords = quick({ lookIn: 'name', match: 'fulltext' })

    it('choosing Words while looking everywhere looks in names', () => {
        expect(mergeQuick(quick(), { match: 'fulltext' })).toEqual({ ...byWords })
    })

    it.each([
        ['description', 'description' as const],
        ['tags', 'tags' as const],
        ['a property', { property: 'logicalType' } as const],
        ['everything', 'everything' as const],
    ])('looking in %s while matching by Words matches by Contains there', (_label, lookIn) => {
        expect(mergeQuick(byWords, { lookIn })).toEqual({ ...byWords, lookIn, match: 'substring' })
    })

    it('a patch that asks for both keeps where it looks, by Contains', () => {
        expect(mergeQuick(quick(), { lookIn: 'tags', match: 'fulltext' }))
            .toEqual(quick({ lookIn: 'tags', match: 'substring' }))
    })

    it('keeps Words while the text or the scope changes', () => {
        expect(mergeQuick(byWords, { text: 'ledg ent' })).toEqual({ ...byWords, text: 'ledg ent' })
        const scope = { insideUrn: 'urn:db:orders', label: 'Orders' }
        expect(mergeQuick(byWords, { scope })).toEqual({ ...byWords, scope })
    })

    it('leaves every other search as a plain patch would', () => {
        const prev = quick({ lookIn: 'tags', match: 'prefix' })
        expect(mergeQuick(prev, { text: 'orders' })).toEqual({ ...prev, text: 'orders' })
        expect(mergeQuick(prev, { match: 'exact', lookIn: 'name' }))
            .toEqual({ ...prev, match: 'exact', lookIn: 'name' })
    })
})


describe('buildQuickPredicate — Words', () => {
    it('asks for the words of the name, as typed', () => {
        expect(buildQuickPredicate(quick({ lookIn: 'name', match: 'fulltext', text: 'ledg ent' }))).toEqual({
            kind: 'text', target: 'name', value: 'ledg ent', match: 'fulltext',
        })
    })
})


describe('matchesQuick — Words', () => {
    it.each([
        ['general_ledger_entries', 'ledg ent', true],
        ['general_ledger_entries', 'entries general', true],
        ['general_ledger_entries', 'edger', false],
        ['CustomerOrders', 'custOrd', true],
        ['HTTPServer', 'tps', false],
        ['customerID2024', 'id 20', true],
        ['general_ledger_entries', '  -- ', false],
    ] as const)('%s vs "%s" → %s', (name, text, expected) => {
        expect(matchesQuick(name, quick({ lookIn: 'name', match: 'fulltext', text }))).toBe(expected)
    })

    it('an empty box still shows every loaded child', () => {
        expect(matchesQuick('anything at all', quick({ lookIn: 'name', match: 'fulltext', text: ' ' }))).toBe(true)
    })
})


describe('WORDS_BY_CONTAINS_NOTE', () => {
    it('is the note the server puts on a search by words it matched by Contains', () => {
        const notes = JSON.parse(readFileSync(
            resolve(__dirname, '../../../../../../../backend/tests/fixtures/search_notes.json'), 'utf8',
        )) as { wordsByContains: string }
        expect(WORDS_BY_CONTAINS_NOTE).toBe(notes.wordsByContains)
    })
})

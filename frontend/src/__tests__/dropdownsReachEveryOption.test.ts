/**
 * Every dropdown shows all of its options, wherever it opens.
 *
 * A menu drawn `absolute top-full` inside its trigger's wrapper is clipped by every
 * `overflow-hidden` or scrolling box above it. On a view card that cut the "..." menu
 * off at the card's edge, and an `overflow-hidden` box cannot be scrolled, so its last
 * options were out of reach. Radix menus and popovers escape the card, but nothing held
 * them to the window, so a long one ran off the bottom of a short one.
 *
 * So: an in-flow panel opens through `AnchoredPanel` (components/ui/AnchoredPanel.tsx),
 * and Radix content is bounded to the room Radix measures, scrolling inside it.
 *
 * jsdom has no layout, so no render test can see a clipped menu. It is pinned at the
 * source level instead. Hover tooltips are not menus and are left alone.
 */
import { readdirSync, readFileSync } from 'node:fs'
import { join, relative, resolve } from 'node:path'
import { describe, expect, it } from 'vitest'
import { lineAt, stripComments, tagStream } from '@/test/jsxSourceScan'

const SRC = resolve(__dirname, '..')

/** Files where the rule does not fit: how many sites, and why. Keep it short. */
const ALLOWED = new Map<string, [number, string]>([
  ['components/canvas/edges/AggregatedEdge.tsx', [1, 'a hover tooltip on an edge label']],
  ['components/canvas/edges/BundledEdge.tsx', [1, 'a hover tooltip on an edge label']],
  ['features/ontology/components/dialogs/AssignmentManagerDialog.tsx', [1, 'the arrow of a hover tooltip']],
  ['components/dashboard/DashboardHero.tsx', [1, 'scrolls within 28rem, and nothing above it clips it']],
  ['components/canvas/context-view/LineageLens.tsx', [1, 'at most six controls; a scroll box would clip their tips']],
])

/** The sites past each file's allowance. */
function beyondAllowed(sites: string[]): string[] {
  const seen = new Map<string, number>()
  return sites.filter(at => {
    const file = at.slice(0, at.lastIndexOf(':'))
    const n = (seen.get(file) ?? 0) + 1
    seen.set(file, n)
    return n > (ALLOWED.get(file)?.[0] ?? 0)
  })
}

const HOW_TO_FIX =
  'Open a dropdown through <AnchoredPanel> (components/ui/AnchoredPanel.tsx) instead of '
  + '`absolute top-full` / `bottom-full`: drop the positioning classes and say side/align/offset '
  + 'as props. Bound Radix menu and popover content with '
  + '`max-h-[var(--radix-dropdown-menu-content-available-height)]` (or the popover variable) '
  + 'and `overflow-y-auto`.'

const classes = (tag: string) => new Set(tag.match(/[\w:/[\]().%-]+/g) ?? [])

/** Shown on hover only: a tooltip, not a menu. */
const HOVER_ONLY = /(?<![\w-])(pointer-events-none|group-hover[\w/-]*:[\w-]+|peer-hover:[\w-]+)(?![\w-])/

function sourceFiles(dir: string): string[] {
  const out: string[] = []
  for (const entry of readdirSync(dir, { withFileTypes: true })) {
    const path = join(dir, entry.name)
    if (entry.isDirectory()) {
      // harness/ holds separate Vite entries for screenshots, not the app.
      if (!['__tests__', 'node_modules', 'harness'].includes(entry.name)) out.push(...sourceFiles(path))
    } else if (entry.name.endsWith('.tsx') && !/\.(test|spec)\.tsx$/.test(entry.name)) {
      out.push(path)
    }
  }
  return out
}

function edgePinned(): string[] {
  const out: string[] = []
  for (const path of sourceFiles(SRC)) {
    const rel = relative(SRC, path)
    const src = stripComments(readFileSync(path, 'utf8'))
    for (const tag of tagStream(src)) {
      if (tag.closing) continue
      const c = classes(tag.text)
      if (!c.has('absolute') || !(c.has('top-full') || c.has('bottom-full'))) continue
      if (HOVER_ONLY.test(tag.text)) continue
      out.push(`${rel}:${lineAt(src, tag.pos)}`)
    }
  }
  return beyondAllowed(out.sort())
}

function unboundedRadix(): string[] {
  const out: string[] = []
  for (const path of sourceFiles(SRC)) {
    const rel = relative(SRC, path)
    const src = stripComments(readFileSync(path, 'utf8'))
    const namespaces = [...src.matchAll(/import \* as (\w+) from '@radix-ui\/react-(?:dropdown-menu|popover)'/g)].map(m => m[1])
    if (!namespaces.length) continue
    const content = new RegExp(`^<(?:${namespaces.join('|')})\\.(?:Sub)?Content\\b`)
    for (const tag of tagStream(src)) {
      if (tag.closing || !content.test(tag.text)) continue
      if (!/--radix-(?:dropdown-menu|popover)-content-available-height/.test(tag.text)) {
        out.push(`${rel}:${lineAt(src, tag.pos)}`)
      }
    }
  }
  return beyondAllowed(out.sort())
}

describe('every dropdown shows all of its options, wherever it opens', () => {
  it('the sweep actually walks the app', () => {
    expect(sourceFiles(SRC).length).toBeGreaterThan(400)
  })

  it('no dropdown is pinned to the edge of the box it sits in', () => {
    expect(edgePinned(), HOW_TO_FIX).toEqual([])
  })

  it('no Radix menu or popover runs past the window', () => {
    expect(unboundedRadix(), HOW_TO_FIX).toEqual([])
  })
})

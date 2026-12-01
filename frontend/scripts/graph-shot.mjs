/**
 * Drive the new Graph canvas through the real browser and hold it to its promises: the REAL
 * `GraphExplorerCanvas` (graph-harness.html, src/harness/graphHarness.tsx) over a generated
 * enterprise of millions of entities.
 *
 *   node scripts/graph-shot.mjs [fixture[:dark] ...]
 *
 *   top       the top level only
 *   deep      a domain opened seven levels deep — with REAL pointer presses that wander a pixel
 *             (a scripted .click() would hide the bug where a chevron press became a drag)
 *   zoom      after `deep`: a zoom sweep 0.1 → 2 → 0.1 moves nothing and opens/closes nothing
 *   huge      a container of 1,200 tables: a window of 12, a "+N more" tile, Show more
 *   tree      `deep`, in the Tree arrangement
 *   business  `deep` in the Business view
 *
 * Every fixture checks the board's geometry — no two siblings overlap, every child sits inside
 * its frame, no two cards share a spot — and its budgets: the slowest layout, and the longest task
 * while it works. Screenshots land in .harness/. Exits 1 on any failure, so a regression fails
 * where it is introduced. Reuses a harness already serving on 5199 (`npm run harness`), else
 * starts its own.
 */
import { spawn } from 'node:child_process'
import { mkdirSync } from 'node:fs'
import { createRequire } from 'node:module'

const { chromium } = createRequire(import.meta.url)('playwright')
const PORT = 5199
const OUT = '.harness'
const FIXTURES = process.argv.slice(2).length ? process.argv.slice(2)
  : ['top', 'deep', 'zoom', 'huge', 'tree', 'deep:dark', 'business']

/** Budgets: the slowest single layout (ms) and the longest main-thread task (ms) while stepping. */
const BUDGET = { layoutMs: 20, longTaskMs: 200 }
const CHAIN = ['d:0', 'd:0/s:0', 'd:0/s:0/a:0', 'd:0/s:0/a:0/c:0', 'd:0/s:0/a:0/c:0/n:1', 'd:0/s:0/a:0/c:0/n:1/t:3']

mkdirSync(OUT, { recursive: true })

async function serving() {
  try { return (await fetch(`http://localhost:${PORT}/graph-harness.html`)).ok } catch { return false }
}
let vite = null
if (!(await serving())) {
  vite = spawn('npx', ['vite', '--port', String(PORT), '--strictPort'], { stdio: ['ignore', 'pipe', 'pipe'], detached: true })
  await new Promise((resolve, reject) => {
    const timer = setTimeout(() => reject(new Error('Vite did not start in 60s')), 60_000)
    vite.stdout.on('data', (d) => { if (String(d).includes('Local:')) { clearTimeout(timer); resolve() } })
  })
}

const failures = []
const fail = (fixture, message) => { failures.push(`${fixture}: ${message}`); console.error(`  ✗ ${message}`) }
const ok = (message) => console.log(`  ✓ ${message}`)

/** Press, wander a pixel, release — what a hand does. */
async function press(page, locator) {
  const box = await locator.boundingBox()
  if (!box) throw new Error('nothing to press')
  const x = box.x + box.width / 2
  const y = box.y + box.height / 2
  await page.mouse.move(x, y)
  await page.mouse.down()
  await page.mouse.move(x + 1, y + 1)
  await page.mouse.up()
}

async function centreOn(page, id, zoom = 0.9) {
  await page.evaluate(({ id, zoom }) => {
    const n = window.__rf.getInternalNode(id)
    if (n) window.__rf.setCenter(n.internals.positionAbsolute.x + 124, n.internals.positionAbsolute.y + 30, { zoom })
  }, { id, zoom })
  await page.waitForTimeout(150)
}

async function openChain(page, fixture) {
  for (const id of CHAIN) {
    await centreOn(page, id)
    const chevron = page.locator(`.react-flow__node[data-id="${CSS_ESCAPE(id)}"] .gx-chevron`).first()
    await chevron.waitFor({ timeout: 10_000 })
    await press(page, chevron)
    await page.waitForFunction((id) => {
      const el = document.querySelector(`.react-flow__node[data-id="${id}"] .gx-chevron`)
      return el?.getAttribute('aria-expanded') === 'true'
    }, id, { timeout: 10_000 }).then(() => {}, () => fail(fixture, `pressing ${id}'s chevron did not open it`))
    await page.waitForTimeout(450)
  }
}
const CSS_ESCAPE = (s) => s.replace(/"/g, '\\"')

/** The board's geometry, read from React Flow's own internals. */
async function geometry(page) {
  return page.evaluate(() => window.__rf.getNodes().map((n) => {
    const i = window.__rf.getInternalNode(n.id)
    return { id: n.id, parent: n.parentId ?? null, x: i.internals.positionAbsolute.x, y: i.internals.positionAbsolute.y, w: n.width, h: n.height }
  }))
}

function checkGeometry(fixture, nodes, { nested = true } = {}) {
  const byId = new Map(nodes.map((n) => [n.id, n]))
  const overlaps = (a, b) => a.x < b.x + b.w - 0.5 && b.x < a.x + a.w - 0.5 && a.y < b.y + b.h - 0.5 && b.y < a.y + a.h - 0.5
  const siblings = new Map()
  for (const n of nodes) {
    const key = nested ? n.parent ?? '__top__' : '__all__'
    if (!siblings.has(key)) siblings.set(key, [])
    siblings.get(key).push(n)
  }
  let problems = 0
  for (const [, group] of siblings) {
    for (let i = 0; i < group.length; i++) {
      for (let j = i + 1; j < group.length; j++) {
        if (overlaps(group[i], group[j])) { problems++; if (problems < 4) fail(fixture, `${group[i].id} overlaps ${group[j].id}`) }
      }
    }
  }
  for (const n of nodes) {
    if (!n.parent) continue
    const p = byId.get(n.parent)
    if (!p) continue
    if (n.x < p.x || n.y < p.y || n.x + n.w > p.x + p.w + 0.5 || n.y + n.h > p.y + p.h + 0.5) {
      problems++
      if (problems < 6) fail(fixture, `${n.id} spills out of its frame ${n.parent}`)
    }
  }
  const spots = new Map()
  for (const n of nodes) {
    const key = `${Math.round(n.x)},${Math.round(n.y)}`
    if (spots.has(key) && n.parent === spots.get(key).parent) { problems++; if (problems < 8) fail(fixture, `${n.id} and ${spots.get(key).id} share a spot`) }
    spots.set(key, n)
  }
  if (problems === 0) ok(`geometry holds for ${nodes.length} nodes (no overlaps, children inside frames, no shared spots)`)
}

async function watchLongTasks(page) {
  await page.evaluate(() => {
    window.__longest = 0
    new PerformanceObserver((list) => { for (const e of list.getEntries()) window.__longest = Math.max(window.__longest, e.duration) })
      .observe({ type: 'longtask', buffered: false })
  })
}

async function budgets(page, fixture) {
  const { layout, longest } = await page.evaluate(() => ({ layout: window.__gxLayoutMs ?? 0, longest: window.__longest ?? 0 }))
  if (layout > BUDGET.layoutMs) fail(fixture, `last layout took ${layout.toFixed(1)} ms (budget ${BUDGET.layoutMs})`)
  else ok(`last layout ${layout.toFixed(1)} ms`)
  if (longest > BUDGET.longTaskMs) fail(fixture, `a ${longest.toFixed(0)} ms task (budget ${BUDGET.longTaskMs})`)
  else ok(`longest task ${longest.toFixed(0)} ms`)
}

const browser = await chromium.launch()
try {
  for (const spec of FIXTURES) {
    const [name, flag] = spec.split(':')
    console.log(`${spec}`)
    const page = await browser.newPage({ viewport: { width: 1600, height: 1000 }, deviceScaleFactor: 2 })
    const errors = []
    page.on('pageerror', (e) => errors.push(String(e)))
    page.on('console', (m) => { if (m.type() === 'error') errors.push(m.text()) })
    const query = new URLSearchParams({ latency: '20', ...(flag === 'dark' ? { theme: 'dark' } : {}), ...(name === 'business' ? { persona: 'business' } : {}) })
    await page.goto(`http://localhost:${PORT}/graph-harness.html?${query}`)
    await page.waitForSelector('.react-flow__node', { timeout: 30_000 })
    await page.waitForTimeout(600)
    await watchLongTasks(page)

    if (name === 'top') {
      const count = await page.locator('.react-flow__node').count()
      if (count !== 12) fail(spec, `expected the 12 domains, found ${count} nodes`)
      else ok('the top level alone: 12 domains')
      checkGeometry(spec, await geometry(page))
    }

    if (['deep', 'zoom', 'tree', 'business'].includes(name)) {
      await openChain(page, spec)
      ok('opened 6 containers by pointer, down to a table’s columns')
      const rows = await page.locator(`.react-flow__node[data-id="${CHAIN.at(-1)}"] [data-row-id]`).count()
      if (rows < 12) fail(spec, `the table shows ${rows} columns, expected its first 12`)
      else ok(`the table lists its first ${rows} columns as rows`)
      if (name === 'tree') {
        await page.getByRole('radio', { name: 'Tree' }).click()
        await page.waitForTimeout(500)
        const lines = await page.locator('.react-flow__edge').count()
        if (lines === 0) fail(spec, 'no structure lines in the Tree arrangement')
        else ok(`${lines} structure lines`)
      }
      checkGeometry(spec, await geometry(page), { nested: name !== 'tree' })
    }

    if (name === 'zoom') {
      const before = JSON.stringify(await geometry(page))
      const bands = new Set()
      for (const z of [1, 0.6, 0.3, 0.15, 0.1, 0.25, 0.5, 1, 1.5, 2, 1, 0.4, 0.1]) {
        await page.evaluate((z) => window.__rf.zoomTo(z), z)
        await page.waitForTimeout(120)
        bands.add(await page.locator('.gx-board').getAttribute('data-lod'))
      }
      const after = JSON.stringify(await geometry(page))
      if (before !== after) fail(spec, 'zooming moved, opened or closed something')
      else ok('a zoom sweep 0.1 → 2 → 0.1 moved nothing and opened nothing')
      if (bands.size < 3) fail(spec, `zoom crossed only ${[...bands].join(', ')} — expected near, mid and far`)
      else ok(`level of detail followed the zoom: ${[...bands].join(' · ')}`)
      await page.evaluate(() => window.__rf.fitView({ padding: 0.05 }))
      await page.waitForTimeout(300)
    }

    if (name === 'huge') {
      // The first nested container whose id hashes huge: open the path to it.
      const target = await page.evaluate(() => {
        const h = (s) => { let x = 2166136261; for (let i = 0; i < s.length; i++) { x ^= s.charCodeAt(i); x = Math.imul(x, 16777619) } return x >>> 0 }
        for (let s = 0; s < 8; s++) for (let a = 0; a < 6; a++) for (let c = 0; c < 5; c++) for (let n = 0; n < 4; n++) {
          const id = `d:0/s:${s}/a:${a}/c:${c}/n:${n}`
          if (h(id) % 13 === 0) return id
        }
        return null
      })
      if (!target) fail(spec, 'no huge container in the estate')
      else {
        const parts = target.split('/')
        for (let i = 1; i <= parts.length; i++) {
          const id = parts.slice(0, i).join('/')
          await centreOn(page, id)
          await press(page, page.locator(`.react-flow__node[data-id="${id}"] .gx-chevron`).first())
          await page.waitForTimeout(450)
        }
        const kids = await page.evaluate((t) => window.__rf.getNodes().filter((n) => n.parentId === t).length, target)
        const tile = page.locator(`.react-flow__node[data-id="more:${target}"]`)
        if (kids !== 13 || (await tile.count()) !== 1) fail(spec, `expected a window of 12 and a more tile, found ${kids} children`)
        else ok(`a window of 12 tables and "${(await tile.innerText()).replace(/\s+/g, ' ')}"`)
        await centreOn(page, `more:${target}`, 0.9)
        await press(page, tile.locator('button.gx-more'))
        await page.waitForTimeout(700)
        const more = await page.evaluate((t) => window.__rf.getNodes().filter((n) => n.parentId === t).length, target)
        if (more !== 37) fail(spec, `Show more: expected 36 tables and the tile, found ${more} children`)
        else ok('Show more: 36 tables now shown')
        checkGeometry(spec, await geometry(page))
        await page.evaluate((t) => window.__rf.fitView({ nodes: [{ id: t }], padding: 0.05 }), target)
        await page.waitForTimeout(300)
      }
    }

    if (name !== 'zoom' && name !== 'huge' && name !== 'top') {
      // Tree: the whole board; Nested: the opened domain.
      await page.evaluate((tree) => window.__rf.fitView(tree ? { padding: 0.04 } : { nodes: [{ id: 'd:0' }], padding: 0.04 }), name === 'tree')
      await page.waitForTimeout(400)
    }
    // No tooltip or hover state in the picture.
    await page.mouse.move(5, 995)
    await page.waitForTimeout(150)
    await budgets(page, spec)
    if (errors.length) fail(spec, `console errors: ${errors.slice(0, 3).join(' | ')}`)
    await page.screenshot({ path: `${OUT}/graph-${spec.replace(':', '-')}.png` })
    await page.close()
  }
} finally {
  await browser.close()
  if (vite) process.kill(-vite.pid)
}

if (failures.length) {
  console.error(`\n${failures.length} failure(s):\n  ${failures.join('\n  ')}`)
  process.exit(1)
}
console.log('\nAll fixtures held.')

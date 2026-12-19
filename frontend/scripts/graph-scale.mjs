/**
 * The Graph board at scale: the scale estate (src/harness/scaleEstateSpec.json — ~5.3M entities,
 * containers of 100,000 and 10,000, a type that contains itself thirty levels deep, shared folders,
 * a cycle) on the harness's PRODUCTION build (vite.harness.config.ts), driven by real pointer
 * events, measured, and held to the no-overlap gate at every settled step.
 *
 *   npm run harness:graph:scale                 every fixture
 *   npm run harness:graph:scale -- scale-wide   some
 *   ... -- --dev                                against the dev server instead (readable profiles)
 *   ... -- --no-build                           reuse dist-harness/
 *   ... -- --unminified                         build without minifying (readable profiles)
 *   ... -- --css='.gx-line__flow{display:none}' add a stylesheet (try a rule's effect on the timings)
 *   ... -- --steps=200                          scale-churn: this many steps
 *   ... -- --seed=20261210                      scale-churn: the seed of its random steps (printed:
 *                                               a run replays with the seed it printed)
 *   ... -- --profile=200-220                    scale-churn: a CPU profile over those steps, its
 *                                               time by file and by function
 *   ... -- --trace=200-205                      scale-churn: a performance trace over those steps,
 *                                               the browser's time by kind (style, layout, paint…)
 *   ... -- --profile-step="open r:23|fit"       a CPU profile of each step whose label holds one of
 *                                               these texts, in any fixture (`pan`: the pan)
 *   ... -- --trace-step="open r:23|pan"         a performance trace of each such step
 *
 * Fixtures:
 *   scale-first      the first screen: 1,300 top-level entities, the first 200 drawn
 *   scale-wide       a domain, then its 100,000-child folder: Show more to the cap, Focus inside,
 *                    page the top, pan
 *   scale-wide-100k  go to child #50,000 of the 100,000-child folder (Locate)
 *   scale-reveal     go to entities no page has loaded: 20 and 30 levels down, child #50,000, an
 *                    orphan past the top level's first page, a member of a containment cycle — each
 *                    drawn with its path alone, timed to the pulse
 *   scale-search     search the whole estate from the toolbar's box (timed to the board's marks); then
 *                    search inside a chain's first folder for an entity 20–30 levels down and go to it
 *                    from the box's list (timed to the card)
 *   scale-types      the Types tab over 4.2M tables: their count, a page of them, one found by name
 *                    and gone to on the board (timed)
 *   scale-deep30     open a chain thirty levels down, one level at a time
 *   scale-fanout     Open level over 800 top-level entities, then Load everything: to the board's cap
 *   scale-100k       100,000 loaded (every domain's first page, then their folders', through the loader
 *                    Open level uses): a page of 100 at 1,000 and at 100,000 loaded; opens, a Show more
 *                    and closes there; Open level to the board's cap, and an open (short of room) and
 *                    a close on it; Fit the board and a pan
 *   scale-trace      a wide trace: a whole domain of the default estate traced (its 1,200 columns that
 *                    carry lineage, and what they feed) — drawn within the board's cap, holding the
 *                    gate, and Esc gives the board back as it was
 *   scale-churn      300 seeded random actions — open, close, Show more, switch arrangement, Close
 *                    all, go to an entity 1–6 levels below a top-level one (drawn within 8 s), Focus
 *                    inside an open frame, back out through a crumb of the path, and in Islands drag a
 *                    closed card — the gate at every settle; every fifth glide sampled, its crossings
 *                    of a gliding card over a still one recorded (not gated)
 *
 * Per step it records click → next paint (Event Timing), the longest task, the board's probes
 * (store merges, index rebuilds, visible tree, lines, layout, toFlow, rows primed), React Flow
 * nodes, DOM nodes and the heap after a GC — into .harness/scale-results.json, and against
 * scripts/graph-budgets.json (deterministic gates fail the run; timings are recorded, and on CI a
 * run of every fixture also fails past a timing's `ci` ceiling).
 */
import { spawn, spawnSync } from 'node:child_process'
import { existsSync, mkdirSync, readFileSync, writeFileSync } from 'node:fs'
import { createRequire } from 'node:module'

// Playwright where the machine has it; in CI its library alone (`playwright-core`, the workflow).
const requireHere = createRequire(import.meta.url)
const { chromium } = (() => { try { return requireHere('playwright') } catch { return requireHere('playwright-core') } })()
const args = process.argv.slice(2)
const DEV = args.includes('--dev')
const BUILD = !args.includes('--no-build')
const UNMINIFIED = args.includes('--unminified')
const STEPS = Number(args.find((a) => a.startsWith('--steps='))?.slice(8) ?? 0) || null
/** scale-churn's seed: `--seed=N` replays a run (each run prints the seed it used). */
const SEED = Number(args.find((a) => a.startsWith('--seed='))?.slice(7)) || 20261201
const TRACE = (() => {
  const m = /^--trace=(\d+)-(\d+)$/.exec(args.find((a) => a.startsWith('--trace=')) ?? '')
  return m ? { from: Number(m[1]), to: Number(m[2]) } : null
})()
/** Steps to profile, or trace, by what their labels hold (`|` between texts; any fixture); `pan`: the pan. */
const stepsTo = (flag) => args.find((a) => a.startsWith(flag))?.slice(flag.length).split('|').filter(Boolean) ?? []
const PROFILE_STEPS = stepsTo('--profile-step=')
const TRACE_STEPS = stepsTo('--trace-step=')
const PROFILE = (() => {
  const m = /^--profile=(\d+)-(\d+)$/.exec(args.find((a) => a.startsWith('--profile=')) ?? '')
  return m ? { from: Number(m[1]), to: Number(m[2]) } : null
})()
// A stylesheet added to the page (`--css=...`): to try a rule's effect on the timings.
const CSS = args.find((a) => a.startsWith('--css='))?.slice(6) ?? ''
const NAMES = args.filter((a) => !a.startsWith('--'))
const ALL = ['scale-first', 'scale-wide', 'scale-wide-100k', 'scale-reveal', 'scale-search', 'scale-types', 'scale-deep30', 'scale-fanout', 'scale-100k', 'scale-trace', 'scale-churn']
const FIXTURES = NAMES.length ? NAMES : ALL
const PORT = DEV ? 5199 : 5299
const OUT = '.harness'
const LATENCY = 40
/** The most cards the board draws (`DRAW_MAX` in GraphExplorerCanvas.tsx), a trace's included. */
const DRAW_MAX = 4000
const BUDGETS = JSON.parse(readFileSync(new URL('./graph-budgets.json', import.meta.url), 'utf8'))
mkdirSync(OUT, { recursive: true })

// ── The server ─────────────────────────────────────────────────────
async function serving() {
  try { return (await fetch(`http://localhost:${PORT}/graph-harness.html`)).ok } catch { return false }
}
let server = null
if (!(await serving())) {
  if (!DEV && (BUILD || !existsSync('dist-harness/graph-harness.html'))) {
    const built = spawnSync('npx', ['vite', 'build', '-c', 'vite.harness.config.ts', ...(UNMINIFIED ? ['--minify', 'false'] : [])], { stdio: 'inherit' })
    if (built.status !== 0) process.exit(built.status ?? 1)
  }
  const cmd = DEV ? ['vite', '--port', String(PORT), '--strictPort'] : ['vite', 'preview', '-c', 'vite.harness.config.ts']
  server = spawn('npx', cmd, { stdio: ['ignore', 'pipe', 'pipe'], detached: true })
  // Ready when the page answers — not by reading its banner, which CI prints in colour.
  let said = ''
  const hear = (d) => { said = (said + d).slice(-4000) }
  server.stdout.on('data', hear)
  server.stderr.on('data', hear)
  const deadline = Date.now() + 60_000
  while (!(await serving())) {
    if (server.exitCode !== null || Date.now() > deadline) {
      console.error(said)
      throw new Error(server.exitCode !== null ? `the harness server exited with ${server.exitCode}` : 'the harness server did not start in 60s')
    }
    await new Promise((r) => setTimeout(r, 250))
  }
}

const failures = []
const results = {}
const fail = (fixture, message) => { failures.push(`${fixture}: ${message}`); console.error(`  ✗ ${message}`) }
const ok = (message) => console.log(`  ✓ ${message}`)

// ── Driving the board ──────────────────────────────────────────────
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

/** The camera at rest, with no framing of the board due: a settled board can still be framed once
 *  more when its lineage lands, which would move the camera from under a card centred for a press. */
const cameraStill = (page) => page.evaluate(() => window.__gxCameraStill?.())

/** Bring something of a node into view (a wide band's pill can sit off screen), then press it. */
async function pressIn(page, id, selector) {
  await cameraStill(page)
  await page.evaluate(({ id }) => {
    const n = window.__rf.getInternalNode(id)
    if (!n) return
    window.__rf.setCenter(n.internals.positionAbsolute.x + 132, n.internals.positionAbsolute.y + 38, { zoom: 0.8 })
  }, { id })
  await page.waitForTimeout(120)
  const loc = page.locator(`.react-flow__node[data-id="${id.replace(/[\\"]/g, '\\$&')}"] ${selector}`).first()
  const box = await loc.boundingBox()
  if (!box) throw new Error(`no ${selector} in ${id}`)
  const vp = page.viewportSize()
  if (box.x < 380 || box.x > vp.width - 40 || box.y < 70 || box.y > vp.height - 40) {
    await page.evaluate(({ dx, dy }) => {
      const v = window.__rf.getViewport()
      window.__rf.setViewport({ ...v, x: v.x + dx, y: v.y + dy })
    }, { dx: vp.width * 0.6 - box.x, dy: vp.height * 0.5 - box.y })
    await page.waitForTimeout(120)
  }
  await press(page, loc)
}

const settled = (page, ms = 30_000) => page.evaluate((ms) => window.__gxSettled(ms), ms)
const isDrawn = (page, id) => page.evaluate((u) => !!window.__rf.getInternalNode(u), id)

/** Show more of a container (its "+N more" tile) until `id` is drawn. */
async function showMoreUntil(page, fixture, parent, id) {
  for (let i = 1; i <= 9 && !(await isDrawn(page, id)); i++) {
    if (!(await isDrawn(page, `more:${parent}`))) break
    // At its cap the tile offers Focus inside instead: stop there.
    if (await page.locator(`.react-flow__node[data-id="more:${parent}"] button.gx-more[data-capped]`).count()) break
    await step(page, fixture, `show more in ${parent} #${i}`, () => pressIn(page, `more:${parent}`, 'button.gx-more'))
  }
  if (!(await isDrawn(page, id))) throw new Error(`${id} is not drawn in ${parent}'s window`)
}

/** Load the top level a page at a time (its "+N more" tile) until `id` is drawn. */
async function loadTopUntil(page, fixture, id) {
  for (let i = 1; i <= 10 && !(await isDrawn(page, id)); i++) {
    if (!(await isDrawn(page, 'more:__top__'))) break
    await step(page, fixture, `load more at the top #${i}`, () => pressIn(page, 'more:__top__', 'button.gx-more'))
  }
  if (!(await isDrawn(page, id))) throw new Error(`${id} never reached the top of the board`)
}

/** Press, then wait for a notice that press raised (newer than any before it) to match `re`. */
async function pressUntilNotice(page, locator, re) {
  const before = await page.evaluate(() => Math.max(0, ...window.__harness.notices().map((n) => n.id)))
  await press(page, locator)
  await page.waitForFunction(({ before, src }) => window.__harness.notices().some((n) => n.id > before && new RegExp(src).test(n.message)),
    { before, src: re.source }, { timeout: 180_000 }).catch(() => {})
}

/** On a board with little room left: Show more past it is refused with a notice and draws nothing
 *  more; a container opened draws what fits and a tile saying the board is full. */
async function fullBoard(page, fixture) {
  const room = () => page.evaluate(() => window.__gxProbe?.get('budget.room') ?? null)
  const free = await room()
  if (free == null) { fail(fixture, 'the board reports no room left (budget.room)'); return }
  const said = () => page.evaluate(() => window.__harness.notices().map((n) => n.message))
  // A frame's "+N more" a Show more past the room would widen — anywhere on the board: the page
  // holds only the cards in view.
  const tile = await page.evaluate((free) => {
    for (const n of window.__rf.getNodes()) {
      const d = n.data
      if (d?.kind === 'more' && d.ownerId != null && d.shown == null && Math.min(24, d.hidden ?? 24) > free) return n.id
    }
    return null
  }, free)
  if (!tile) { fail(fixture, `no tile on a board with ${free} room left to try Show more on`); return }
  await page.evaluate((id) => {
    const n = window.__rf.getInternalNode(id)
    if (n) window.__rf.setCenter(n.internals.positionAbsolute.x + 132, n.internals.positionAbsolute.y + 38, { zoom: 0.8 })
  }, tile)
  await page.waitForTimeout(300)
  const before = (await said()).filter((m) => m.startsWith('The board is full')).length
  const pressed = await step(page, fixture, 'show more, the board full', () => pressUntilNotice(page, page.locator(`.react-flow__node[data-id="${tile}"] button.gx-more`), /^The board is full/))
  if ((await said()).filter((m) => m.startsWith('The board is full')).length <= before) fail(fixture, `Show more with ${free} room left was not refused`)
  else ok(`Show more with ${free.toLocaleString()} room left refused, ${pressed.nodes.toLocaleString()} cards drawn`)
  // A closed container whose children hold more, with more of them than the room left.
  const closed = await page.evaluate((free) => {
    for (const n of window.__rf.getNodes()) {
      const e = n.data?.kind === 'entity' ? n.data.entity : null
      if (!e || e.expanded || !e.isContainer) continue
      const kids = window.__harness.childrenOf(n.id)
      if (Math.min(12, kids.length) + 1 > free && kids.length > 0 && window.__harness.childrenOf(kids[0]).length > 0) return n.id
    }
    return null
  }, await room())
  if (!closed) { fail(fixture, 'no closed container on the full board to open'); return }
  const row = await step(page, fixture, `open ${closed}, the board full`, () => pressIn(page, closed, '.gx-chevron'))
  // The tile saying so, looked at first: the board mounts only the cards in view, and a wide
  // window's tile can fall past the edge of the screen.
  await page.evaluate((id) => {
    const n = window.__rf.getInternalNode(id)
    if (n) window.__rf.setCenter(n.internals.positionAbsolute.x + (n.measured?.width ?? 0) / 2, n.internals.positionAbsolute.y, { zoom: 0.8 })
  }, `more:${closed}`)
  await page.waitForTimeout(300)
  const full = await page.locator(`.react-flow__node[data-id="more:${closed}"] button.gx-more[data-full]`).count()
  if (!full) fail(fixture, `${closed}, opened with no room for its window, has no tile saying the board is full`)
  else ok(`${closed}, opened on a full board, draws what fits and a tile saying so (${row.nodes.toLocaleString()} cards drawn)`)
  if (row.nodes > BUDGETS.drawnCap) fail(fixture, `${row.nodes} cards drawn (cap ${BUDGETS.drawnCap})`)
  await page.screenshot({ path: `${OUT}/graph-${fixture}-full.png` })
}

/** Fit the board from its zoom pill: the press, to the board at rest. */
const fitTheBoard = (page, fixture) => step(page, fixture, 'fit the board', () => press(page, page.getByRole('button', { name: 'Fit the board' })))

/** The board dragged across as it stands: frame time p95 and the longest, and how much is drawn. */
async function pan(page, fixture) {
  const profiling = PROFILE_STEPS.includes('pan')
  const tracing = TRACE_STEPS.includes('pan')
  if (profiling) await profiler.start(page)
  if (tracing) await tracer.start(page)
  const { p95, max, frames } = await panFrames(page)
  if (profiling) await profiler.stop(`${fixture}, pan`)
  if (tracing) await tracer.stop(`${fixture}, pan`)
  const nodes = await page.evaluate(() => window.__rf.getNodes().length)
  ;(results[fixture] ??= []).push({ label: 'pan', p95, max, frames, nodes })
  console.log(`  · pan frame p95 ${p95} ms, longest ${max} (${frames} frames, ${nodes.toLocaleString()} drawn)`)
}

/** One measured step: what the board did between the press and settling. */
async function step(page, fixture, label, act) {
  await page.evaluate(() => {
    window.__gxProbe?.reset()
    window.__longest = 0
    window.__tasks = []
    window.__events = []
    window.__stepStart = performance.now()
  })
  const profiling = PROFILE_STEPS.some((s) => label.includes(s))
  const tracing = TRACE_STEPS.some((s) => label.includes(s))
  if (profiling) await profiler.start(page)
  if (tracing) await tracer.start(page)
  const started = Date.now()
  await act()
  const calm = await settled(page)
  const wall = Date.now() - started
  if (profiling) await profiler.stop(`${fixture}, ${label}`)
  if (tracing) await tracer.stop(`${fixture}, ${label}`)
  const m = await page.evaluate(() => ({
    // The board's longest task: a task the estate worked an answer out in (the harness's stand-in
    // for a server, on the page's thread) is the estate's, reported apart.
    ...(() => {
      const work = (window.__harness.report.work ?? []).filter(([, end]) => end >= window.__stepStart)
      const estates = (start, end) => work.some(([a, b]) => a < end && b > start)
      let board = 0
      for (const [start, dur] of window.__tasks) if (!estates(start, start + dur)) board = Math.max(board, dur)
      return { longest: Math.round(board), estate: Math.round(Math.max(0, ...work.map(([a, b]) => b - a))) }
    })(),
    longestAll: Math.round(window.__longest),
    paint: Math.round(Math.max(0, ...window.__events)),
    probes: window.__gxProbe?.read(),
    nodes: window.__rf.getNodes().length,
    dom: document.getElementsByTagName('*').length,
    held: window.__harness.held(),
    check: window.__gxCheck(),
    // What the last projection read: the loaded relationships and the roll-up cells.
    rels: window.__gxProbe?.get('lines.input'),
    cells: window.__gxProbe?.get('lines.cells'),
  }))
  const t = (name) => m.probes?.timings?.[name]
  const row = {
    label, wall, settled: calm, paint: m.paint, longest: m.longest, longestAll: m.longestAll, estate: m.estate, nodes: m.nodes, dom: m.dom,
    held: m.held.nodes, edges: m.held.edges,
    merge: t('store.merge') && { n: t('store.merge').n, max: +t('store.merge').max.toFixed(1), total: +t('store.merge').total.toFixed(1) },
    visible: t('board.visible') && +t('board.visible').max.toFixed(1),
    lines: t('board.lines') && +t('board.lines').max.toFixed(1),
    layout: t('board.layout') && +t('board.layout').max.toFixed(1),
    toFlow: t('board.toFlow') && +t('board.toFlow').max.toFixed(1),
    rels: m.rels,
    cells: m.cells,
    // Indexes built whole (`lib/storeIndex.ts`): a landing derives them from what it adds.
    rebuilds: m.probes?.counts?.['index.full'] ?? 0,
    indexes: +((t('index.nodes')?.total ?? 0) + (t('index.containment')?.total ?? 0)).toFixed(1),
    primed: m.probes?.counts?.['prime.rows'] ?? 0,
    // Containers whose room a landing took (the board's budget hands out room before pages land).
    taken: m.probes?.counts?.['budget.taken'] ?? 0,
    overlaps: m.check.count,
  }
  ;(results[fixture] ??= []).push(row)
  console.log(`  · ${label.padEnd(40)} ${String(wall).padStart(6)} ms  paint ${String(row.paint).padStart(4)}  longest ${String(row.longest).padStart(4)}  estate ${String(row.estate).padStart(4)}  nodes ${String(row.nodes).padStart(5)}  held ${String(row.held).padStart(7)}  cells ${String(row.cells ?? 0).padStart(6)}  rebuilds ${row.rebuilds}  overlaps ${row.overlaps}${row.taken ? `  taken ${row.taken}` : ''}${calm ? '' : '  (not settled)'}`)
  if (m.check.count > 0) fail(fixture, `${label}: ${m.check.count} geometry problems — ${JSON.stringify(m.check.problems.slice(0, 3))}`)
  if (row.taken > 0) fail(fixture, `${label}: a page landing took room from ${row.taken} containers`)
  return row
}

async function heapAfterGc(page) {
  const cdp = await page.context().newCDPSession(page)
  await cdp.send('HeapProfiler.collectGarbage')
  const { usedSize } = await cdp.send('Runtime.getHeapUsage')
  await cdp.detach()
  return Math.round(usedSize / 1e6)
}

/**
 * The board dragged across by the mouse, as a reader pans: frame gaps from the press to the
 * release (p95 and the longest). One drag is one camera move to the board — it starts, moves each
 * frame and rests once — where setting the camera 90 times would be 90 moves, each ending in a rest.
 */
async function panFrames(page) {
  // Bare board to press on (a card would be dragged instead), from the bottom right, so the drag
  // up and to the left stays on the page.
  const from = await page.evaluate(() => {
    const b = document.querySelector('[data-testid="graph-board"]').getBoundingClientRect()
    for (let fy = 0.92; fy >= 0.4; fy -= 0.02) for (let fx = 0.92; fx >= 0.4; fx -= 0.02) {
      const x = Math.round(b.x + b.width * fx)
      const y = Math.round(b.y + b.height * fy)
      if (document.elementFromPoint(x, y)?.classList.contains('react-flow__pane')) return { x, y }
    }
    return null
  })
  if (!from) throw new Error('no bare board to drag the camera from')
  const v0 = await page.evaluate(() => {
    const pan = (window.__pan = { gaps: [], on: true })
    let last = null
    const tick = (now) => {
      if (last != null) pan.gaps.push(now - last)
      last = now
      if (pan.on) requestAnimationFrame(tick)
    }
    requestAnimationFrame(tick)
    return window.__rf.getViewport()
  })
  await page.mouse.move(from.x, from.y)
  await page.mouse.down()
  for (let i = 1; i <= 90; i++) await page.mouse.move(from.x - i * 8, from.y - i * 4)
  await page.mouse.up()
  const gaps = await page.evaluate(() => new Promise((done) => {
    requestAnimationFrame(() => requestAnimationFrame(() => { window.__pan.on = false; done(window.__pan.gaps) }))
  }))
  await page.evaluate((v) => window.__rf.setViewport(v), v0)
  gaps.sort((a, b) => a - b)
  const at = (q) => Math.round(gaps[Math.min(gaps.length - 1, Math.floor(gaps.length * q))] * 10) / 10
  return { p95: at(0.95), max: at(1), frames: gaps.length }
}

/** The first folder three levels down that a self-containing chain starts from (in the page). */
function findChain() {
  const e = window.__harness.estate
  for (let r = 0; r < 300; r++) for (const f1 of e.childrenOf(`r:${r}`)) {
    if (e.kindOf(f1) !== 'folder') continue
    for (const f2 of e.childrenOf(f1)) {
      if (e.kindOf(f2) !== 'folder') continue
      for (const f3 of e.childrenOf(f2)) if (e.kindOf(f3) === 'folder') return f3
    }
  }
  return null
}

/** Whether the board is centred on a node, within 60 px (in the page). */
function centredOn(id) {
  const r = document.querySelector(`.react-flow__node[data-id="${CSS.escape(id)}"]`)?.getBoundingClientRect()
  const b = document.querySelector('[data-testid="graph-board"]')?.getBoundingClientRect()
  return !!r && !!b && Math.abs(r.x + r.width / 2 - (b.x + b.width / 2)) < 60 && Math.abs(r.y + r.height / 2 - (b.y + b.height / 2)) < 60
}

/** A folder two folders hold, among the first the second shows when opened (in the page). */
function findShared(firstShown) {
  const e = window.__harness.estate
  for (let r = 0; r < 300; r++) for (const other of e.childrenOf(`r:${r}`)) {
    if (e.kindOf(other) !== 'folder') continue
    for (const folder of e.childrenOf(other).slice(0, firstShown)) {
      const [first, second] = e.parentsOf(folder)
      if (second === other) return { first, other, folder }
    }
  }
  return null
}

/** A CPU profile over some steps: where the main thread's time went, by file and by function. */
const profiler = {
  cdp: null,
  async start(page) {
    this.cdp = await page.context().newCDPSession(page)
    await this.cdp.send('Profiler.enable')
    await this.cdp.send('Profiler.setSamplingInterval', { interval: 250 })
    await this.cdp.send('Profiler.start')
  },
  async stop(label) {
    const { profile } = await this.cdp.send('Profiler.stop')
    await this.cdp.detach()
    const byId = new Map(profile.nodes.map((n) => [n.id, n]))
    const fn = new Map()
    const file = new Map()
    let busy = 0
    for (let i = 0; i < profile.samples.length; i++) {
      const n = byId.get(profile.samples[i])
      const ms = (profile.timeDeltas[i] ?? 0) / 1000
      const name = n.callFrame.functionName || '(anon)'
      if (name === '(idle)') continue
      busy += ms
      const f = (n.callFrame.url || '').split('/').pop()?.split('?')[0] || name
      file.set(f, (file.get(f) ?? 0) + ms)
      const key = `${name} ${f}:${n.callFrame.lineNumber + 1}`
      fn.set(key, (fn.get(key) ?? 0) + ms)
    }
    // Inclusive: each sample counts once for every function on its stack (the board's own code).
    const parent = new Map()
    for (const n of profile.nodes) for (const c of n.children ?? []) parent.set(c, n.id)
    const incl = new Map()
    for (let i = 0; i < profile.samples.length; i++) {
      const ms = (profile.timeDeltas[i] ?? 0) / 1000
      const seen = new Set()
      for (let id = profile.samples[i]; id != null; id = parent.get(id)) {
        const n = byId.get(id)
        const f = (n.callFrame.url || '').split('/').pop()?.split('?')[0] || ''
        if (!f.startsWith('graph-') || !n.callFrame.functionName) continue
        const key = `${n.callFrame.functionName} :${n.callFrame.lineNumber + 1}`
        if (seen.has(key)) continue
        seen.add(key)
        incl.set(key, (incl.get(key) ?? 0) + ms)
      }
    }
    const top = (m, k) => [...m].sort((a, b) => b[1] - a[1]).slice(0, k).map(([key, ms]) => `      ${ms.toFixed(0).padStart(6)} ms  ${key}`).join('\n')
    console.log(`  profile, ${label}: ${busy.toFixed(0)} ms busy\n    by file:\n${top(file, 8)}\n    by function:\n${top(fn, 30)}\n    the board's code, inclusive:\n${top(incl, 40)}`)
  },
}

/** A performance trace over some steps: the main thread's time by the browser's kind of work. */
const tracer = {
  cdp: null,
  events: [],
  async start(page) {
    this.cdp = await page.context().newCDPSession(page)
    this.events = []
    this.cdp.on('Tracing.dataCollected', (e) => { this.events.push(...e.value) })
    await this.cdp.send('Tracing.start', { categories: 'devtools.timeline,disabled-by-default-devtools.timeline', transferMode: 'ReportEvents' })
  },
  async stop(label) {
    const done = new Promise((r) => this.cdp.once('Tracing.tracingComplete', r))
    await this.cdp.send('Tracing.end')
    await done
    await this.cdp.detach()
    // The renderer's main thread: the thread the most RunTask time ran on.
    const busy = new Map()
    for (const e of this.events) if (e.name === 'RunTask' && e.dur) busy.set(`${e.pid}:${e.tid}`, (busy.get(`${e.pid}:${e.tid}`) ?? 0) + e.dur)
    const main = [...busy].sort((a, b) => b[1] - a[1])[0]?.[0]
    const byName = new Map()
    const add = (name, us) => byName.set(name, (byName.get(name) ?? 0) + us / 1000)
    const open = []
    for (const e of this.events.filter((x) => `${x.pid}:${x.tid}` === main).sort((a, b) => a.ts - b.ts)) {
      if (e.ph === 'X' && e.dur) add(e.name, e.dur)
      else if (e.ph === 'B') open.push(e)
      else if (e.ph === 'E') {
        const b = open.pop()
        if (b) add(b.name, e.ts - b.ts)
      }
    }
    const rows = [...byName].sort((a, b) => b[1] - a[1]).slice(0, 18).map(([k, ms]) => `      ${ms.toFixed(0).padStart(6)} ms  ${k}`).join('\n')
    console.log(`  trace, ${label} (main thread, inclusive):\n${rows}`)
    // Each task over 50 ms: what ran in it (the outermost of each kind), and the events it handled.
    const mine = this.events.filter((x) => `${x.pid}:${x.tid}` === main && x.ph === 'X' && x.dur)
    const tasks = mine.filter((e) => e.name === 'RunTask' && e.dur > 50_000).sort((a, b) => a.ts - b.ts)
    const kinds = ['FunctionCall', 'TimerFire', 'FireAnimationFrame', 'UpdateLayoutTree', 'Layout', 'PrePaint', 'Paint', 'Layerize', 'Commit', 'HitTest', 'MinorGC', 'MajorGC']
    const t0 = tasks[0]?.ts ?? 0
    for (const t of tasks) {
      const inner = mine.filter((e) => e !== t && e.ts >= t.ts && e.ts + e.dur <= t.ts + t.dur)
      const parts = []
      for (const k of kinds) {
        const of = inner.filter((e) => e.name === k)
        const outer = of.filter((e) => !of.some((o) => o !== e && o.ts <= e.ts && o.ts + o.dur >= e.ts + e.dur))
        const ms = outer.reduce((sum, e) => sum + e.dur, 0) / 1000
        if (ms >= 2) parts.push(`${k} ${ms.toFixed(0)}`)
      }
      const events = [...new Set(inner.filter((e) => e.name === 'EventDispatch').map((e) => e.args?.data?.type))].join(',')
      console.log(`      +${((t.ts - t0) / 1000).toFixed(0).padStart(5)} ms: ${(t.dur / 1000).toFixed(0).padStart(4)} ms  ${parts.join(' · ')}${events ? `  [${events}]` : ''}`)
    }
  },
}

/** An entity `depth` levels below a top-level entity that holds any, its way down picked by
 *  `rolls` (in the page). */
function pickBelow({ rolls, depth }) {
  const e = window.__harness.estate
  const tops = e.topLevel()
  const from = Math.floor(rolls[0] * tops.length)
  let u = tops[from]
  for (let k = 1; k < tops.length && !e.childrenOf(u).length; k++) u = tops[(from + k) % tops.length]
  for (let d = 1; d <= depth; d++) {
    const kids = e.childrenOf(u)
    if (!kids.length) break
    u = kids[Math.floor(rolls[d] * kids.length)]
  }
  return u
}

/** Drawn: as a card, or as a row of its table's card (in the page). */
const isShown = (u) => !!(window.__rf.getInternalNode(u) || document.querySelector(`[data-row-id="${CSS.escape(u)}"]`))

/** A node's top-left in view, at a zoom that shows its tools (a frame's header is at its top). */
async function toHead(page, id) {
  await cameraStill(page)
  await page.evaluate((id) => {
    const n = window.__rf.getInternalNode(id)
    if (n) window.__rf.setCenter(n.internals.positionAbsolute.x + 132, n.internals.positionAbsolute.y + 38, { zoom: 0.8 })
  }, id)
  await page.waitForTimeout(120)
  const box = await page.locator(`.react-flow__node[data-id="${id.replace(/[\\"]/g, '\\$&')}"]`).first().boundingBox()
  if (!box) throw new Error(`${id} is not on screen`)
  return box
}

/** Focus inside a container from its own tools: a frame's header (a section's shows while pointed
 *  at; a wide island's sits off screen until the board moves), or a summary card's (drawn for the
 *  card under the pointer). */
async function focusInside(page, id) {
  const box = await toHead(page, id)
  await page.mouse.move(box.x + 48, box.y + 16)
  const button = page.locator(`.react-flow__node[data-id="${id.replace(/[\\"]/g, '\\$&')}"] button[aria-label^="Focus inside"]`).first()
  await button.waitFor({ state: 'attached', timeout: 2_000 })
  const b = await button.boundingBox()
  const vp = page.viewportSize()
  if (b && (b.x < 380 || b.x > vp.width - 40 || b.y < 70 || b.y > vp.height - 40)) {
    await page.evaluate(({ dx, dy }) => {
      const v = window.__rf.getViewport()
      window.__rf.setViewport({ ...v, x: v.x + dx, y: v.y + dy })
    }, { dx: vp.width * 0.6 - b.x, dy: vp.height * 0.5 - b.y })
    await page.waitForTimeout(120)
  }
  await press(page, button)
}

/** Drag a card by (dx, dy) on screen, from its glyph, as a hand drags it (Islands pins it there). */
async function dragBy(page, id, dx, dy) {
  const card = await toHead(page, id)
  const glyph = await page.locator(`.react-flow__node[data-id="${id.replace(/[\\"]/g, '\\$&')}"] .gx-icon`).first().boundingBox()
  const x = glyph ? glyph.x + glyph.width / 2 : card.x + 24
  const y = glyph ? glyph.y + glyph.height / 2 : card.y + card.height / 2
  await page.mouse.move(x, y)
  await page.mouse.down()
  for (let i = 1; i <= 12; i++) await page.mouse.move(x + (dx * i) / 12, y + (dy * i) / 12)
  await page.mouse.up()
}

/** The path's crumbs that back out of the focus (the whole graph, each container), and its fold. */
const CRUMBS = 'nav[aria-label="Where the board is"] button'

/** Back out through the `k`-th of the path's crumbs; a fold's menu, through one of the steps it
 *  holds (`then`, a roll). */
async function backOut(page, k, then) {
  const crumb = page.locator(CRUMBS).nth(k)
  if ((await crumb.getAttribute('aria-label')) !== 'More of the path') return press(page, crumb)
  await crumb.click()
  const items = page.getByRole('menuitem')
  await items.first().waitFor({ timeout: 2_000 })
  await items.nth(Math.floor(then * (await items.count()))).click()
}

/** A seeded random number generator, so a churn run can be replayed. */
function rng(seed) {
  let s = seed >>> 0 || 1
  return () => { s = (Math.imul(s, 1664525) + 1013904223) >>> 0; return s / 2 ** 32 }
}

// ── Fixtures ───────────────────────────────────────────────────────
// CI points at its own Chrome (no Playwright download); here, Playwright's.
const browser = await chromium.launch(process.env.CHROMIUM_PATH ? { executablePath: process.env.CHROMIUM_PATH } : {})
try {
  for (const fixture of FIXTURES) {
    console.log(fixture)
    const page = await browser.newPage({ viewport: { width: 1600, height: 1000 } })
    const errors = []
    page.on('pageerror', (e) => errors.push(String(e)))
    if (CSS) await page.addInitScript((css) => document.addEventListener('DOMContentLoaded', () => {
      const style = document.createElement('style')
      style.textContent = css
      document.head.appendChild(style)
    }), CSS)
    await page.addInitScript(() => {
      window.__longest = 0
      window.__events = []
      window.__tasks = []
      new PerformanceObserver((l) => {
        for (const e of l.getEntries()) {
          window.__longest = Math.max(window.__longest, e.duration)
          window.__tasks.push([e.startTime, e.duration])
        }
      }).observe({ type: 'longtask', buffered: false })
      // Click → next paint, for the presses the fixtures make.
      new PerformanceObserver((l) => {
        for (const e of l.getEntries()) if (['pointerup', 'click', 'pointerdown'].includes(e.name)) window.__events.push(e.duration)
      }).observe({ type: 'event', durationThreshold: 16, buffered: false })
    })
    const started = Date.now()
    // A wide trace needs lineage that fans out: the default estate's (the scale estate's runs into
    // hubs too wide to walk).
    const estate = fixture === 'scale-trace' ? '' : 'estate=scale&'
    await page.goto(`http://localhost:${PORT}/graph-harness.html?${estate}latency=${LATENCY}&lines=auto${fixture === 'scale-churn' ? '&motion=on' : ''}`)
    await page.waitForSelector('.react-flow__node', { timeout: 60_000 })
    await settled(page)
    const first = { wall: Date.now() - started, ...(await page.evaluate(() => ({ longest: Math.round(window.__longest), nodes: window.__rf.getNodes().length }))) }
    ;(results[fixture] ??= []).push({ label: 'first screen', ...first })
    console.log(`  · ${'first screen'.padEnd(40)} ${String(first.wall).padStart(6)} ms  longest ${first.longest}  nodes ${first.nodes}`)

    if (fixture === 'scale-first') {
      const check = await page.evaluate(() => window.__gxCheck())
      if (check.count > 0) fail(fixture, `first screen: ${check.count} geometry problems`)
      else ok('first screen holds the gate')
    }

    if (fixture === 'scale-wide') {
      await loadTopUntil(page, fixture, 'r:0')
      await step(page, fixture, 'open r:0 (300 children)', () => pressIn(page, 'r:0', '.gx-chevron'))
      // It sorts past the 200 a window may show: Show more to the cap, then go to it (Locate).
      await showMoreUntil(page, fixture, 'r:0', 'r:0/f:0').catch(() => {})
      // A reveal answers at once and draws when its path has loaded: wait for the card.
      if (!(await isDrawn(page, 'r:0/f:0'))) {
        await step(page, fixture, 'go to r:0/f:0', async () => {
          await page.evaluate(() => window.__harness.reveal('r:0/f:0'))
          await page.waitForFunction(() => !!window.__rf.getInternalNode('r:0/f:0'), null, { timeout: 15_000 }).catch(() => {})
        })
      }
      if (!(await isDrawn(page, 'r:0/f:0'))) throw new Error('r:0/f:0 could not be reached')
      await step(page, fixture, 'open r:0/f:0 (100,000 children)', () => pressIn(page, 'r:0/f:0', '.gx-chevron'))
      for (let i = 1; i <= 8; i++) {
        const more = await page.evaluate(() => !!window.__rf.getInternalNode('more:r:0/f:0'))
        if (!more) break
        const row = await step(page, fixture, `show more #${i}`, () => pressIn(page, 'more:r:0/f:0', 'button.gx-more'))
        if (row.nodes > BUDGETS.drawnCap) fail(fixture, `${row.nodes} cards drawn (cap ${BUDGETS.drawnCap})`)
      }
      await step(page, fixture, 'focus inside r:0/f:0', () => pressIn(page, 'r:0/f:0', `button[aria-label^="Focus inside"]`))
      for (let i = 1; i <= 3; i++) {
        const more = await page.evaluate(() => !!window.__rf.getInternalNode('more:__top__'))
        if (!more) break
        await step(page, fixture, `load more at the top #${i}`, () => pressIn(page, 'more:__top__', 'button.gx-more'))
      }
      await fitTheBoard(page, fixture)
      await page.evaluate(() => window.__rf.fitView({ padding: 0.05 }))
      await page.waitForTimeout(400)
      await pan(page, fixture)
    }

    if (fixture === 'scale-wide-100k') {
      await loadTopUntil(page, fixture, 'r:0')
      const target = await page.evaluate(() => window.__harness.childrenOf('r:0/f:0')[50_000])
      const row = await step(page, fixture, `go to ${target}`, async () => {
        await page.evaluate((u) => window.__harness.reveal(u), target)
        await page.waitForFunction((u) => !!(window.__rf.getInternalNode(u) || document.querySelector(`[data-row-id="${CSS.escape(u)}"]`)), target, { timeout: 15_000 }).catch(() => {})
      })
      const there = await page.evaluate((u) => !!(window.__rf.getInternalNode(u) || document.querySelector(`[data-row-id="${CSS.escape(u)}"]`)), target)
      if (!there) fail(fixture, `child #50,000 not drawn after the reveal (${row.wall} ms)`)
      else ok(`child #50,000 drawn in ${row.wall} ms`)
    }

    if (fixture === 'scale-reveal') {
      const chain = await page.evaluate(findChain)
      const deep = (d) => { let u = chain; while (u.split('/').length - 1 < d) u += '/f:0'; return u }
      const targets = await page.evaluate(() => ({
        wide: window.__harness.childrenOf('r:0/f:0')[50_000],
        cycle: window.__harness.estate.parentsOf('r:2/f:1')[1] ?? 'r:2/f:1',
      }))
      for (const [label, target] of [
        ['20 levels down', deep(20)], ['30 levels down', deep(30)], ['child #50,000', targets.wide],
        ['an orphan past the first page', 'o:900'], ['a member of a cycle', targets.cycle],
      ]) {
        let drawnMs = null
        const row = await step(page, fixture, `go to ${label}`, async () => {
          const t0 = Date.now()
          await page.evaluate((u) => window.__harness.reveal(u), target)
          // Drawn as a card, or as a row of its table's card.
          drawnMs = await page.waitForFunction((u) => !!(document.querySelector(`.react-flow__node[data-id="${CSS.escape(u)}"]`) || document.querySelector(`[data-row-id="${CSS.escape(u)}"]`)), target, { timeout: 15_000 })
            .then(() => Date.now() - t0).catch(() => null)
        })
        row.drawnMs = drawnMs
        if (drawnMs == null) fail(fixture, `${label}: ${target} never drawn`)
        else ok(`${label} (${target.length > 48 ? `…${target.slice(-40)}` : target}) drawn in ${drawnMs} ms, ${row.nodes} cards on the board`)
        // A reveal draws a path, not what lies beside it.
        if (row.nodes > 600) fail(fixture, `${label}: ${row.nodes} cards drawn for one reveal`)
      }
    }

    if (fixture === 'scale-search') {
      const box = page.getByRole('combobox', { name: 'Search this view' })
      // The whole estate: the first answer, as the board marks it.
      const word = await page.evaluate(() => window.__harness.estate.nameOf('r:7/f:3').split(/[\s_-]/)[0])
      const asked = Date.now()
      await box.click()
      await box.fill(word)
      const marked = await page.waitForFunction(() => document.querySelector('[data-testid="graph-board"]')?.getAttribute('data-gx-search') === 'on', null, { timeout: 30_000 })
        .then(() => Date.now() - asked, () => null)
      if (marked == null) fail(fixture, `searching "${word}" never marked the board`)
      else ok(`"${word}": the board marked in ${marked} ms (300 ms of it the box's pause)`)
      ;(results[fixture] ??= []).push({ label: `search "${word}"`, marked })
      // Inside a chain's first folder: an entity 25 levels down, gone to from the box's list.
      const chain = await page.evaluate(findChain)
      // The deepest entity of the chain no other one's name holds (the box matches inside names).
      const deep = await page.evaluate((chain) => {
        const e = window.__harness.estate
        const all = []
        const walk = (u) => { all.push([u, u.split('/').length - 1, e.nameOf(u).toLowerCase()]); for (const k of e.childrenOf(u)) walk(k) }
        walk(chain)
        const alone = all.filter(([, d, n]) => d >= 20 && all.filter(([, , m]) => m.includes(n)).length === 1)
        alone.sort((a, b) => b[1] - a[1])
        return alone[0]?.[0] ?? null
      }, chain)
      if (!deep) fail(fixture, 'no entity 20 levels down with a name of its own')
      await step(page, fixture, 'go to the chain', async () => {
        await page.evaluate((u) => window.__harness.reveal(u), chain)
        await page.waitForFunction((u) => !!window.__rf.getInternalNode(u), chain, { timeout: 15_000 })
      })
      const card = page.locator(`.react-flow__node[data-id="${chain}"]`)
      // The box's list put away (one Esc), then its tools, which show while the pointer rests on it:
      // pressed where they are, the pointer still.
      await box.press('Escape')
      await page.waitForTimeout(200)
      await card.hover()
      await page.locator(`.react-flow__node[data-id="${chain}"] button[aria-label^="Search inside"]`).evaluate((b) => b.click())
      const deepName = await page.evaluate((u) => window.__harness.estate.nameOf(u), deep)
      await box.fill(deepName)
      // The new answer's row (the box keeps the last answer's rows until the next one lands).
      const option = page.getByRole('option', { name: new RegExp(deepName.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')) }).first()
      await option.waitFor({ timeout: 30_000 })
      const row = await step(page, fixture, `go to a match ${deep?.split('/').length - 1} levels down`, async () => {
        const t0 = Date.now()
        await option.click()
        const drawnMs = await page.waitForFunction((u) => !!(document.querySelector(`.react-flow__node[data-id="${CSS.escape(u)}"]`) || document.querySelector(`[data-row-id="${CSS.escape(u)}"]`)), deep, { timeout: 15_000 })
          .then(() => Date.now() - t0, () => null)
        if (drawnMs == null) fail(fixture, `${deep} never drawn`)
        else ok(`a match ${deep.split('/').length - 1} levels down, found inside the chain, drawn in ${drawnMs} ms`)
      })
      if (row.nodes > 600) fail(fixture, `${row.nodes} cards drawn for one hit`)
    }

    if (fixture === 'scale-types') {
      const panel = page.getByRole('complementary', { name: 'Structure' })
      await panel.getByRole('tab', { name: /Types/ }).click()
      const tables = panel.locator('[data-type="table"]')
      await tables.waitFor({ timeout: 15_000 })
      const counted = await page.waitForFunction(() => document.querySelector('[data-type="table"]')?.textContent?.match(/[\d,]{5,}/)?.[0] ?? false, null, { timeout: 30_000 })
        .then((h) => h.jsonValue(), () => null)
      if (!counted) fail(fixture, 'Tables never said how many the graph holds')
      else ok(`Tables: ${counted} in the graph`)
      const opened = Date.now()
      await tables.click()
      const rows = panel.locator('[data-entity]')
      await rows.first().waitFor({ timeout: 30_000 })
      ok(`a page of tables in ${Date.now() - opened} ms`)
      ;(results[fixture] ??= []).push({ label: 'first page of a 4.2M type', ms: Date.now() - opened })
      // One deep in the estate (not a top-level table the board already draws), found by its name.
      const urn = await page.evaluate(() => {
        const e = window.__harness.estate
        for (const top of e.topLevel()) {
          if (e.kindOf(top) !== 'domain') continue
          for (const f of e.childrenOf(top)) {
            if (e.kindOf(f) !== 'folder') continue
            for (const t of e.childrenOf(f)) if (e.kindOf(t) === 'table') return t
          }
        }
        return null
      })
      const found = Date.now()
      await panel.getByRole('searchbox', { name: 'Find in Tables' }).fill(await page.evaluate((u) => window.__harness.estate.nameOf(u), urn))
      await panel.locator(`[data-entity="${urn}"]`).waitFor({ timeout: 30_000 })
        .then(() => ok(`found by name among 4.2M tables in ${Date.now() - found} ms (300 ms of it the box's pause)`), () => fail(fixture, `${urn} never listed`))
      await step(page, fixture, 'go to a table from its type', async () => {
        await panel.locator(`[data-entity="${urn}"]`).click()
        await page.waitForFunction((u) => !!document.querySelector(`.react-flow__node[data-id="${CSS.escape(u)}"]`), urn, { timeout: 15_000 })
          .then(() => ok(`${urn} drawn on the board`), () => fail(fixture, `${urn} was not drawn`))
      })
    }

    if (fixture === 'scale-deep30') {
      const chain = await page.evaluate(findChain)
      if (!chain) fail(fixture, 'no chain in the estate')
      else {
        const path = chain.split('/')
        const steps = path.map((_, i) => path.slice(0, i + 1).join('/'))
        for (let u = `${chain}/f:0`, d = steps.length; d < 30; d++, u = `${u}/f:0`) steps.push(u)
        await loadTopUntil(page, fixture, steps[0])
        for (const [i, id] of steps.entries()) {
          if (i > 0) await showMoreUntil(page, fixture, steps[i - 1], id).catch(() => {})
          const there = await isDrawn(page, id)
          if (!there) { fail(fixture, `${id} is not drawn`); break }
          await step(page, fixture, `open depth ${id.split('/').length - 1}`, () => pressIn(page, id, '.gx-chevron'))
        }
      }
    }

    if (fixture === 'scale-fanout') {
      await loadTopUntil(page, fixture, 'r:3')
      await step(page, fixture, 'open r:3', () => pressIn(page, 'r:3', '.gx-chevron'))
      // Open level opens a checkpoint's worth, nearest the view first, and asks; Load everything
      // goes on until all of it is open or the board is full.
      const said = (re) => page.getByText(re).first().waitFor({ timeout: 120_000 }).catch(() => {})
      await step(page, fixture, 'open level', async () => {
        await press(page, page.getByRole('button', { name: /Open level/ }).first())
        await said(/Paused opening|^Opened |^Everything inside/)
      })
      const everything = page.getByRole('button', { name: 'Load everything' }).first()
      if (await everything.isVisible().catch(() => false)) {
        const row = await step(page, fixture, 'load everything', async () => {
          await press(page, everything)
          await said(/^Opened /)
        })
        if (row.nodes > BUDGETS.drawnCap) fail(fixture, `${row.nodes} cards drawn (cap ${BUDGETS.drawnCap})`)
        else ok(`Load everything stopped at ${row.nodes.toLocaleString()} cards drawn, ${row.held.toLocaleString()} loaded`)
        await fullBoard(page, fixture)
      }
    }

    if (fixture === 'scale-100k') {
      // The board with 100,000 loaded. The estate's domains hold one folder in ten, and the board
      // opens only what it draws (a domain draws 12 of its 300), so opening level after level loads
      // a few hundred a domain. The fixture loads the first pages of every domain, then of their
      // folders, through the loader Open level uses (`__gxLoad`, probe builds), without opening
      // them: what a long session holds once it has closed what it opened. r:3, r:4 and r:5 are
      // left for the presses. PS2: a page of 100 costs the same in the store and its indexes at
      // 100,000 loaded as at 1,000 (≤ 12 ms), and the lineage read is only of the rows it draws.
      const landing = async (label, owner, row) => {
        const cost = { merge: row.merge?.total ?? 0, indexes: row.indexes ?? 0, visible: row.visible, lines: row.lines, layout: row.layout, toFlow: row.toFlow }
        const drawn = await page.evaluate((id) => window.__rf.getNodes()
          .filter((n) => n.parentId === id && !/^(more|alias|skeleton):/.test(n.id)).length, owner)
        results[fixture].push({ label: `a page of 100 at ${label}`, held: row.held, ...cost, rebuilds: row.rebuilds, primed: row.primed, drawn })
        console.log(`    a page of 100 at ${label} (${row.held.toLocaleString()} loaded): merge ${cost.merge} ms, indexes ${cost.indexes} ms (${row.rebuilds} built whole) · visible ${cost.visible}, lines ${cost.lines}, layout ${cost.layout}, toFlow ${cost.toFlow} ms · lineage read for ${row.primed} of its rows, ${drawn} drawn`)
        if (row.rebuilds > 0) fail(fixture, `a page of 100 at ${label} built ${row.rebuilds} index(es) whole — a landing derives them from what it adds`)
        if (row.primed > drawn) fail(fixture, `a page of 100 at ${label} read the lineage of ${row.primed} rows, ${drawn} drawn — only what is drawn is read`)
      }
      // The whole top level: the 300 domains are among its 1,300.
      for (let i = 1; i <= 10 && (await isDrawn(page, 'more:__top__')); i++) {
        await step(page, fixture, `load more at the top #${i}`, () => pressIn(page, 'more:__top__', 'button.gx-more'))
      }
      await landing('1,000', 'r:3', await step(page, fixture, 'open r:3', () => pressIn(page, 'r:3', '.gx-chevron')))
      await step(page, fixture, 'close r:3', () => pressIn(page, 'r:3', '.gx-chevron'))
      const queue = await page.evaluate((spare) => {
        const h = window.__harness
        const domains = Array.from({ length: 300 }, (_, i) => `r:${i}`).filter((d) => !spare.includes(d))
        // A first page is the first 100 in the server's order.
        const folders = domains.flatMap((d) => h.childrenOf(d).slice(0, 100).filter((u) => h.estate.kindOf(u) === 'folder'))
        return [...domains, ...folders]
      }, ['r:3', 'r:4', 'r:5'])
      let held = 0
      // None of it is drawn: none of its lineage is read.
      let primed = 0
      for (let k = 1; held < 100_000 && queue.length > 0; k++) {
        const batch = queue.splice(0, 50)
        const row = await step(page, fixture, `load 50 first pages #${k}`, () => page.evaluate((ids) => window.__gxLoad(ids), batch))
        held = row.held
        primed += row.primed
      }
      if (held < 100_000) throw new Error(`only ${held.toLocaleString()} loaded`)
      ok(`${held.toLocaleString()} loaded, through the board's own loader`)
      if (primed > 0) fail(fixture, `loading ${held.toLocaleString()} the board does not draw read the lineage of ${primed.toLocaleString()} of them — only what is drawn is read`)
      else ok('the lineage of none of it read: none of it is drawn')
      // At 100,000 loaded: a page of 100, as at 1,000; a Show more; a folder opened (its page) and
      // closed.
      await landing('100,000', 'r:4', await step(page, fixture, 'open r:4', () => pressIn(page, 'r:4', '.gx-chevron')))
      if (await isDrawn(page, 'more:r:4')) await step(page, fixture, 'show more in r:4', () => pressIn(page, 'more:r:4', 'button.gx-more'))
      const folder = await page.evaluate(() => window.__harness.childrenOf('r:4')
        .find((u) => window.__harness.estate.kindOf(u) === 'folder' && !!window.__rf.getInternalNode(u)))
      if (folder) {
        await step(page, fixture, `open ${folder}`, () => pressIn(page, folder, '.gx-chevron'))
        await step(page, fixture, `close ${folder}`, () => pressIn(page, folder, '.gx-chevron'))
      }
      await step(page, fixture, 'close r:4', () => pressIn(page, 'r:4', '.gx-chevron'))
      // Open level, nearest the view first, until past 2,500 drawn. A checkpoint counts what loads:
      // with every domain's page loaded, it opens to the board's cap in one go.
      const ended = /^(Paused opening|Opened|Everything inside|Stopped)/
      let row = await step(page, fixture, 'open level', () => pressUntilNotice(page, page.getByRole('button', { name: /Open level/ }).first(), ended))
      const more = page.getByRole('button', { name: /^Load 2,000 more/ }).first()
      for (let k = 1; row.nodes < 2_500 && k <= 10 && (await more.isVisible().catch(() => false)); k++) {
        row = await step(page, fixture, `open level, 2,000 more #${k}`, () => pressUntilNotice(page, more, ended))
      }
      const stop = page.getByRole('button', { name: /^Stop here/ }).first()
      if (await stop.isVisible().catch(() => false)) await stop.click()
      ok(`Open level drew ${row.nodes.toLocaleString()} with ${row.held.toLocaleString()} loaded`)
      // Presses with the board that full: a closed domain (open, a domain draws its "+N more": it
      // holds 300) opened — short of room, what fits and a tile saying the board is full, whose
      // press would focus inside — and closed. (Show more has no room here: refused.)
      const domain = await page.evaluate(() => {
        for (let i = 5; i < 300; i++) if (window.__rf.getInternalNode(`r:${i}`) && !window.__rf.getInternalNode(`more:r:${i}`)) return `r:${i}`
        return null
      })
      if (domain) {
        const free = await page.evaluate(() => window.__gxProbe?.get('budget.room') ?? null)
        await step(page, fixture, `open ${domain}`, () => pressIn(page, domain, '.gx-chevron'))
        const full = await page.evaluate((id) => !!window.__rf.getNode(`more:${id}`)?.data?.full, domain)
        if (free != null && free < 13 && !full) fail(fixture, `${domain}, opened with ${free} room left, has no tile saying the board is full`)
        await step(page, fixture, `close ${domain}`, () => pressIn(page, domain, '.gx-chevron'))
      }
      await fitTheBoard(page, fixture)
      await page.waitForTimeout(400)
      await pan(page, fixture)
    }

    if (fixture === 'scale-trace') {
      const drawn = () => page.evaluate(() => window.__rf.getNodes().map((n) => n.id).sort().join(' '))
      await page.locator('.react-flow__node[data-id="d:0"] .gx-name').first().click()
      const board = await drawn()
      const row = await step(page, fixture, 'trace a domain (T)', async () => {
        await page.keyboard.press('t')
        await page.waitForSelector('[data-trace-role]', { timeout: 30_000 })
        // The walk is narrated until it is done (or pauses at its memory checkpoint).
        await page.waitForFunction(() => !document.querySelector('.nx-trace-stages')
          || [...document.querySelectorAll('button')].some((b) => b.textContent?.trim() === 'Continue'), null, { timeout: 120_000 })
      })
      // How far it reaches, as the dock says it ("N upstream nodes", "N downstream nodes").
      const reach = await page.evaluate(() => ['upstream', 'downstream'].map((side) => document.querySelector(`[aria-label="Trace dock"] [aria-label$=" ${side} nodes"]`)?.getAttribute('aria-label') ?? `no ${side} count`))
      if (row.nodes > DRAW_MAX) fail(fixture, `the trace draws ${row.nodes} cards (cap ${DRAW_MAX})`)
      else ok(`the trace draws ${row.nodes.toLocaleString()} cards (cap ${DRAW_MAX.toLocaleString()}); it reaches ${reach.join(', ')}`)
      await step(page, fixture, 'leave the trace (Esc)', async () => {
        await page.keyboard.press('Escape')
        await page.waitForFunction(() => !document.querySelector('[data-trace-role]'), null, { timeout: 15_000 })
      })
      if ((await drawn()) !== board) fail(fixture, 'leaving the trace did not give the board back as it was')
      else ok('Esc gives the board back as it was')
    }

    if (fixture === 'scale-churn') {
      const random = rng(SEED)
      console.log(`  seed ${SEED} (--seed=${SEED} replays this run)`)
      await loadTopUntil(page, fixture, 'r:5')
      await step(page, fixture, 'open r:5', () => pressIn(page, 'r:5', '.gx-chevron'))
      // A folder two open folders hold is drawn once — in the one whose containment of it landed
      // first — and as an alias in the other, which goes to it. Both stay open for the churn. The
      // estate's 13 such folders sit 16th or later in their second parent: within the 36 its window
      // shows after one Show more.
      const shared = await page.evaluate(findShared, 36)
      if (!shared) fail(fixture, 'no folder held by two folders among the first the second shows')
      else {
        const { first, other, folder } = shared
        const alias = `alias:${other}:${folder}`
        const goTo = (u) => step(page, fixture, `go to ${u}`, async () => {
          await page.evaluate((u) => window.__harness.reveal(u), u)
          await page.waitForFunction((u) => !!window.__rf.getInternalNode(u), u, { timeout: 15_000 }).catch(() => {})
        })
        await goTo(folder)
        await goTo(other)
        await step(page, fixture, `open ${other}`, () => pressIn(page, other, '.gx-chevron'))
        await showMoreUntil(page, fixture, other, alias).catch((e) => fail(fixture, e.message))
        const drawn = await page.evaluate(({ folder, alias }) => ({
          in: window.__rf.getInternalNode(folder)?.parentId ?? null,
          alias: !!window.__rf.getInternalNode(alias),
        }), { folder, alias })
        if (drawn.in !== first || !drawn.alias) fail(fixture, `${folder}: drawn in ${drawn.in}; its alias in ${other} ${drawn.alias ? 'drawn' : 'not drawn'}`)
        else ok(`${folder}, in ${first} and ${other}: drawn once, in ${first}, and an alias in ${other}`)
        // Pressed, the alias centres the board on the folder.
        await step(page, fixture, 'press the alias', async () => {
          await pressIn(page, alias, 'button.gx-alias')
          await page.waitForFunction(centredOn, folder, { timeout: 5_000 }).catch(() => {})
        })
        if (!(await page.evaluate(centredOn, folder))) fail(fixture, `pressing the alias in ${other} did not centre the board on ${folder}`)
        else ok('pressing the alias centres the board on the folder')
      }
      for (let i = 1; i <= (STEPS ?? BUDGETS.churnSteps); i++) {
        const nodes = await page.evaluate(() => window.__rf.getNodes().map((n) => {
          const e = n.data?.kind === 'entity' ? n.data.entity : null
          return { id: n.id, open: e?.expanded ?? false, container: e?.isContainer ?? false, deep: e?.deep ?? false, display: e?.display, arrangement: n.data?.arrangement }
        }))
        const roll = random()
        const containers = nodes.filter((n) => n.container)
        const tiles = nodes.filter((n) => n.id.startsWith('more:'))
        // Open containers whose tools focus inside them (Flow draws none: they give way).
        const frames = nodes.filter((n) => n.open && n.deep && n.display === 'frame')
        const closed = nodes.filter((n) => n.display === 'card' && !n.open)
        const islands = nodes.some((n) => n.arrangement === 'nested')
        let label
        let act
        let after = null
        if (roll < 0.36 && containers.length) {
          const pick = containers[Math.floor(random() * containers.length)]
          label = `${pick.open ? 'close' : 'open'} ${pick.id}`
          act = () => pressIn(page, pick.id, '.gx-chevron')
        } else if (roll < 0.48 && tiles.length) {
          const pick = tiles[Math.floor(random() * tiles.length)]
          label = `show more ${pick.id}`
          act = () => pressIn(page, pick.id, 'button.gx-more')
        } else if (roll < 0.56) {
          const radio = ['Islands', 'Tree', 'Flow'][Math.floor(random() * 3)]
          label = `switch to ${radio}`
          act = () => page.getByRole('radio', { name: radio }).click()
        } else if (roll < 0.6 && await page.getByRole('button', { name: /Close all/ }).first().isEnabled()) {
          label = 'close all'
          act = () => page.getByRole('button', { name: /Close all/ }).first().click()
        } else if (roll < 0.7) {
          // Go to an entity 1–6 levels below a top-level one: drawn within 8 s.
          const depth = 1 + Math.floor(random() * 6)
          const target = await page.evaluate(pickBelow, { rolls: Array.from({ length: 7 }, () => random()), depth })
          label = `go to ${target}`
          let drawnMs = null
          act = async () => {
            const t0 = Date.now()
            await page.evaluate((u) => window.__harness.reveal(u), target)
            drawnMs = await page.waitForFunction(isShown, target, { timeout: 8_000 }).then(() => Date.now() - t0, () => null)
          }
          after = () => { if (drawnMs == null) fail(fixture, `${label}: not drawn within 8 s`) }
        } else if (roll < 0.76 && frames.length) {
          const pick = frames[Math.floor(random() * frames.length)]
          label = `focus inside ${pick.id}`
          act = () => focusInside(page, pick.id)
          // Focused: the path names it, the step the board is at.
          after = async () => {
            const at = await page.locator('nav[aria-label="Where the board is"] [aria-current="location"]').first().getAttribute('title').catch(() => null)
            const name = await page.evaluate((u) => window.__harness.estate.nameOf(u), pick.id)
            if (at !== name) fail(fixture, `${label}: the board is at ${at ?? 'the whole graph'}, not inside it`)
          }
        } else if (roll < 0.82 && await page.locator(CRUMBS).count()) {
          const k = Math.floor(random() * (await page.locator(CRUMBS).count()))
          const then = random()
          label = `back out: ${(await page.locator(CRUMBS).nth(k).getAttribute('title')) ?? 'a folded step'}`
          act = () => backOut(page, k, then)
        } else if (roll < 0.9 && islands && closed.length) {
          const pick = closed[Math.floor(random() * closed.length)]
          const dx = Math.round((random() * 2 - 1) * 160)
          const dy = Math.round((random() * 2 - 1) * 160)
          label = `drag ${pick.id} by ${dx}, ${dy}`
          const at = () => page.evaluate((u) => window.__rf.getInternalNode(u)?.internals.positionAbsolute ?? null, pick.id)
          let before = null
          act = async () => { before = await at(); await dragBy(page, pick.id, dx, dy) }
          // Recorded, not gated: where it lands is the pin, pushed off whatever it would cover.
          after = async () => {
            const now = await at()
            if (before && now) console.log(`    ${pick.id} moved by ${Math.round(now.x - before.x)}, ${Math.round(now.y - before.y)} on the board`)
          }
        } else if (containers.length) {
          const pick = containers[Math.floor(random() * containers.length)]
          label = `open ${pick.id} (again)`
          act = () => pressIn(page, pick.id, '.gx-chevron')
        } else continue
        if (PROFILE && i === PROFILE.from) await profiler.start(page)
        if (TRACE && i === TRACE.from) await tracer.start(page)
        // Every fifth step, sample the glide too: what the gate finds mid-glide, and the crossings
        // of a gliding card over a still one — recorded, not gated (R7.8).
        if (i % 5 === 0) {
          const sample = page.evaluate(() => window.__gxSample(400))
          const row = await step(page, fixture, `${i}. ${label}`, act).catch((e) => fail(fixture, `${label}: ${e.message}`))
          const s = await sample
          if (row) row.glide = s
          if (s.worst > 0 || s.crossings > 0) console.log(`    mid-glide over ${s.frames} frames: up to ${s.worst} problems, ${s.crossings} crossings of a gliding card over a still one (recorded, not gated)`)
        } else {
          await step(page, fixture, `${i}. ${label}`, act).catch((e) => fail(fixture, `${label}: ${e.message}`))
        }
        await after?.()
        if (PROFILE && i === PROFILE.to) await profiler.stop(`steps ${PROFILE.from}–${PROFILE.to}`)
        if (TRACE && i === TRACE.to) await tracer.stop(`steps ${TRACE.from}–${TRACE.to}`)
      }
      // The glides sampled: how many crossed a still card at all. A gate only once runs show none.
      const glides = results[fixture].filter((r) => r.glide)
      const crossed = glides.filter((r) => r.glide.crossings > 0)
      const most = Math.max(0, ...glides.map((r) => r.glide.crossings))
      console.log(`  · mid-glide: ${crossed.length} of ${glides.length} sampled glides crossed a still card (at most ${most} pairs in a frame)`)
    }

    // The page serves the estate too, and keeps what it works out (child lists, splits): the
    // board's own heap is read with those dropped.
    const heap = await heapAfterGc(page)
    await page.evaluate(() => window.__harness.dropCaches())
    const boardHeap = await heapAfterGc(page)
    ;(results[fixture] ??= []).push({ label: 'heap after GC (MB)', heap, board: boardHeap })
    console.log(`  · heap after GC ${heap} MB; the board's alone ${boardHeap} MB (the estate's caches dropped)`)
    if (fixture === 'scale-churn' && BUDGETS.churnHeapMb && (STEPS ?? BUDGETS.churnSteps) === BUDGETS.churnSteps && boardHeap > BUDGETS.churnHeapMb) {
      fail(fixture, `the board holds ${boardHeap} MB after ${BUDGETS.churnSteps} steps (budget ${BUDGETS.churnHeapMb} MB) — something keeps what it no longer shows`)
    }
    if (fixture === 'scale-100k' && boardHeap > BUDGETS.heapAt100kMb) {
      fail(fixture, `the board holds ${boardHeap} MB with 100,000 loaded (budget ${BUDGETS.heapAt100kMb} MB)`)
    }
    if (errors.length) fail(fixture, `page errors: ${errors.slice(0, 3).join(' | ')}`)
    await page.screenshot({ path: `${OUT}/graph-${fixture}.png` })
    await page.close()
  }
} finally {
  await browser.close()
  if (server) process.kill(-server.pid)
}

// ── Against the phase's targets ────────────────────────────────────
// Printed as met or missed, never gated: a shared runner's timings are too noisy. The release bar is
// a local run on the production build. A miss agreed with the maintainer (`missed` in the budgets)
// reads as one while it stays within the worst run agreed, and as MISSED past it.
// On CI, a run of every fixture as the pull request's job runs it (none named, no `--steps`) fails
// past a timing's ceiling (`ci`): set from CI's own runs, it catches a regression there, not a miss.
{
  const rows = Object.values(results).flat()
  const sorted = (xs) => xs.filter((x) => typeof x === 'number').sort((a, b) => a - b)
  const p95 = (xs) => { const s = sorted(xs); return s.length ? s[Math.min(s.length - 1, Math.floor(s.length * 0.95))] : null }
  const max = (xs) => sorted(xs).at(-1) ?? null
  // A press on a card or a tile: open, close, Show more (not Open level's runs).
  const clicks = rows.filter((r) => /^(open|close|show more)/.test(r.label ?? '') && !r.label.startsWith('open level'))
  const page100 = results['scale-100k']?.find((r) => r.label === 'a page of 100 at 100,000')
  const reveal = (d) => results['scale-reveal']?.find((r) => r.label === `go to ${d} levels down`)?.drawnMs ?? null
  const measured = [
    ['firstScreenMs', 'first screen, p95', p95(rows.filter((r) => r.label === 'first screen').map((r) => r.wall))],
    ['clickToPaintMs', 'press → paint (open, close, Show more), p95', p95(clicks.map((r) => r.paint))],
    ['longestTaskPerStepMs', 'longest task per open, close or Show more, p95', p95(clicks.map((r) => r.longest))],
    ['mergePer100RowsMs', 'a page of 100 at 100,000 loaded: the merge and the indexes', page100 ? +(page100.merge + page100.indexes).toFixed(1) : null],
    ['projectLinesMs', 'lines at 100,000 loaded, the slowest', max((results['scale-100k'] ?? []).filter((r) => r.held >= 100_000).map((r) => r.lines))],
    ['panFrameP95Ms', 'pan frame p95, the worst', max(rows.filter((r) => r.label === 'pan').map((r) => r.p95))],
    ['fitAllMs', 'Fit the board (press → paint, or its longest task)', max(rows.filter((r) => r.label === 'fit the board').map((r) => Math.max(r.paint ?? 0, r.longest ?? 0)))],
    ['revealDeepMs', 'go to an entity 20 levels down', reveal(20)],
    ['revealDeep30Ms', 'go to an entity 30 levels down', reveal(30)],
  ]
  const gated = Boolean(process.env.CI) && !NAMES.length && !STEPS
  console.log(`\nAgainst ${BUDGETS.phase}'s targets (reported, not gated${gated ? '; on CI, each timing past its ceiling fails the run' : ''}):`)
  for (const [key, what, value] of measured) {
    const target = BUDGETS.timings[key]?.[BUDGETS.phase]
    if (target == null || (value == null && !rows.length)) continue
    const ceiling = BUDGETS.timings[key]?.ci
    if (gated && value != null && ceiling != null && value > ceiling) {
      failures.push(`timings: ${what}: ${value}, past its CI ceiling of ${ceiling}`)
    }
    const agreed = BUDGETS.missed?.[key]
    const verdict = value == null ? 'not measured'
      : value <= target ? 'met'
      : agreed && value <= agreed.measured[1] ? 'agreed miss'
      : 'MISSED'
    const note = (agreed && value != null && value > target ? `; agreed ${agreed.measured.join('–')} at ${agreed.at}` : '')
      + (gated && ceiling != null ? `; CI ceiling ${ceiling}` : '')
    console.log(`  ${verdict.padEnd(12)} ${what}: ${value ?? '–'} (≤ ${target}${note})`)
  }
}

writeFileSync(`${OUT}/scale-results.json`, `${JSON.stringify({ build: DEV ? 'dev' : 'prod', latency: LATENCY, seed: SEED, at: new Date().toISOString(), results }, null, 1)}\n`)
console.log(`\nResults: ${OUT}/scale-results.json`)
if (failures.length) {
  console.error(`\n${failures.length} failure(s):\n  ${failures.join('\n  ')}`)
  process.exit(1)
}
console.log('Every scale fixture held the gate.')

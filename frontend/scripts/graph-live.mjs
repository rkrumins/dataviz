/**
 * graph-live — the new Graph board against the real stack: the API, FalkorDB with the demo seed
 * (`python backend/scripts/seed_falkordb.py --graph nexus_lineage`) and the app's dev server, as
 * `./dev.sh` runs them (or the native steps in docs/SETUP.md).
 *
 * It sets up what it needs through the API, idempotently: signs in (a forced first password change
 * goes to GRAPH_LIVE_NEW_PASSWORD), registers the FalkorDB provider, a workspace over the seed graph
 * with the system ontology, its aggregation, a Graph view, and switches the preview on. Then it walks
 * the board in Chromium, the way a reader would, and fails on anything wrong — a console error, a
 * failed request, an overlap, a step that does not land.
 *
 *   node scripts/graph-live.mjs [--app=http://localhost:5173] [--graph=nexus_lineage]
 *
 *   GRAPH_LIVE_EMAIL         admin@nexuslineage.local
 *   GRAPH_LIVE_PASSWORD      $ADMIN_PASSWORD, else admin123
 *   GRAPH_LIVE_NEW_PASSWORD  the password to change to when the account must (first sign-in)
 *   CHROMIUM_PATH            a Chrome to drive (else Playwright's own)
 *
 * Over plain http the API's cookies come back only when it runs with AUTH_COOKIE_SECURE=false.
 * Screenshots go to .harness/graph-live-*.png; the exit code is 1 when a check fails.
 */
import { mkdirSync } from 'node:fs'
import { createRequire } from 'node:module'

const requireHere = createRequire(import.meta.url)
const { chromium } = (() => { try { return requireHere('playwright') } catch { return requireHere('playwright-core') } })()

const arg = (name, fallback) => process.argv.find((a) => a.startsWith(`--${name}=`))?.slice(name.length + 3) ?? fallback
const APP = arg('app', 'http://localhost:5173')
const GRAPH = arg('graph', 'nexus_lineage')
const EMAIL = process.env.GRAPH_LIVE_EMAIL ?? 'admin@nexuslineage.local'
const PASSWORD = process.env.GRAPH_LIVE_PASSWORD ?? process.env.ADMIN_PASSWORD ?? 'admin123'
const NEW_PASSWORD = process.env.GRAPH_LIVE_NEW_PASSWORD
const NAME = 'Graph live walk'
/** A name the demo seed has four levels down (a column). */
const QUERY = arg('query', 'company_name')
const OUT = '.harness'

const failures = []
const fail = (message) => { failures.push(message); console.error(`  ✗ ${message}`) }
const ok = (message) => console.log(`  ✓ ${message}`)
const step = (title) => console.log(`\n${title}`)

// ── The API, through the app's own proxy (so the cookies are the page's) ─────────────────────────

async function csrf(context) {
  return (await context.cookies(APP)).find((c) => c.name === 'nx_csrf')?.value ?? ''
}

/** A JSON call; throws with the server's answer on anything but the statuses expected. */
async function call(context, method, path, { data, expect = [200, 201, 202] } = {}) {
  const headers = method === 'GET' ? {} : { 'X-CSRF-Token': await csrf(context) }
  const res = await context.request.fetch(`${APP}/api/v1${path}`, { method, headers, data })
  if (!expect.includes(res.status())) throw new Error(`${method} ${path} → ${res.status()} ${(await res.text()).slice(0, 300)}`)
  const text = await res.text()
  return { status: res.status(), body: text ? JSON.parse(text) : null }
}

async function signIn(context) {
  const login = (password) => context.request.post(`${APP}/api/v1/auth/login`, { data: { email: EMAIL, password } })
  let res = await login(PASSWORD)
  if (res.status() === 401 && NEW_PASSWORD) res = await login(NEW_PASSWORD)
  if (res.status() !== 200) throw new Error(`signing in as ${EMAIL} → ${res.status()} ${(await res.text()).slice(0, 200)}`)
  if (!(await res.json()).passwordChangeRequired) return
  if (!NEW_PASSWORD) throw new Error(`${EMAIL} must change its password first: set GRAPH_LIVE_NEW_PASSWORD`)
  await call(context, 'POST', '/users/me/password', { data: { currentPassword: PASSWORD, newPassword: NEW_PASSWORD } })
  // The change ends every session: sign in again with the new one.
  const again = await login(NEW_PASSWORD)
  if (again.status() !== 200 || (await again.json()).passwordChangeRequired) throw new Error('signing in after the password change failed')
}

/** The provider, workspace, data source, aggregation, view and switch the walk needs — found or made. */
async function setUp(context) {
  const providers = (await call(context, 'GET', '/admin/providers')).body
  let provider = providers.find((p) => p.providerType === 'falkordb')
  if (!provider) {
    provider = (await call(context, 'POST', '/admin/providers', { data: { name: 'Local FalkorDB', providerType: 'falkordb', host: 'localhost', port: 6379 } })).body
  }
  const ontology = (await call(context, 'GET', '/admin/ontologies')).body.find((o) => o.isSystem)
  if (!ontology) throw new Error('no system ontology: the API seeds one at startup')

  const workspaces = (await call(context, 'GET', '/admin/workspaces')).body
  let workspace = workspaces.find((w) => w.name === NAME)
  if (!workspace) {
    workspace = (await call(context, 'POST', '/admin/workspaces', {
      data: { name: NAME, dataSources: [{ providerId: provider.id, graphName: GRAPH, ontologyId: ontology.id, label: 'Nexus Lineage' }] },
    })).body
  }
  const source = workspace.dataSources[0]

  // Aggregation: the roll-up lines between closed containers come from it. Ready and not drifted: a
  // graph loaded again after its aggregation (a FalkorDB that keeps nothing across restarts) reads
  // ready, with its roll-ups gone.
  const ready = async () => {
    const body = (await call(context, 'GET', `/admin/data-sources/${source.id}/readiness`, { expect: [200, 404] })).body
    return body?.isReady === true && !body.driftDetected
  }
  let aggregated = await ready()
  if (!aggregated) {
    await call(context, 'POST', `/admin/data-sources/${source.id}/aggregation-jobs?triggerSource=onboarding`, {
      data: { projectionMode: 'in_source', batchSize: 1000, maxRetries: 3 }, expect: [200, 201, 202, 409],
    })
    const deadline = Date.now() + 180_000
    while (!(aggregated = await ready()) && Date.now() < deadline) await new Promise((r) => setTimeout(r, 2000))
  }

  const views = (await call(context, 'GET', `/views/?workspaceId=${workspace.id}&viewType=graph&limit=200`)).body
  let view = (views.items ?? views).find((v) => v.name === NAME)
  if (!view) {
    // Made as the view wizard makes one: every type the data source's schema has, ticked.
    const schema = (await call(context, 'GET', `/${workspace.id}/graph/metadata/schema?dataSourceId=${source.id}`)).body?.data
    if (!schema?.entityTypes?.length) throw new Error('the data source has no schema yet: is an ontology assigned?')
    view = (await call(context, 'POST', '/views/', {
      data: {
        name: NAME, workspaceId: workspace.id, dataSourceId: source.id, viewType: 'graph', visibility: 'private',
        config: {
          icon: 'Layout',
          content: {
            visibleEntityTypes: schema.entityTypes.map((t) => t.id),
            visibleRelationshipTypes: (schema.relationshipTypes ?? []).map((t) => t.id),
            defaultDepth: 5, maxDepth: 10,
          },
          layout: { type: 'graph', graphLayout: { algorithm: 'dagre', direction: 'LR', nodeSpacing: 60, levelSpacing: 120 }, lod: { enabled: false, levels: [] } },
          filters: { entityTypeFilters: [], fieldFilters: [], searchableFields: [], quickFilters: [] },
          entityOverrides: {},
        },
      },
    })).body
  }

  const features = (await call(context, 'GET', '/admin/features')).body
  if (features.values.graphExplorerEnabled !== true) {
    await call(context, 'PATCH', '/admin/features', { data: { ...features.values, graphExplorerEnabled: true, version: features.version } })
  }
  return { workspace, source, view, aggregated }
}

// ── The walk ─────────────────────────────────────────────────────────────────────────────────────

/** Every console error, page error and failed API request while the page is open; refusals (4xx)
 *  are listed apart, to read — some are the app asking what isn't there. */
function watchProblems(page) {
  const problems = []
  const refusals = []
  page.on('console', (m) => {
    // The browser's own echo of a failed load: the response is listed below already.
    if (m.type() !== 'error' || /^Failed to load resource: the server responded with a status of \d+/.test(m.text())) return
    problems.push(`console: ${m.text().slice(0, 300)}`)
  })
  page.on('pageerror', (e) => problems.push(`page error: ${e.message.slice(0, 300)}`))
  page.on('response', (r) => {
    if (!r.url().includes('/api/') || r.status() < 400) return
    const what = `${r.status()} ${r.request().method()} ${r.url().replace(APP, '')}`
    ;(r.status() >= 500 ? problems : refusals).push(what)
  })
  return { problems, refusals }
}

/** The board has settled — nothing loading, no glide, lineage landed — and its geometry holds. */
async function settledAndSound(page, what) {
  const settled = await page.evaluate(() => window.__gxSettled?.(20_000))
  if (settled === false) fail(`${what}: the board did not settle`)
  const check = await page.evaluate(() => window.__gxCheck?.() ?? null)
  if (!check) fail(`${what}: no __gxCheck — the app must be a dev build`)
  else if (check.count) fail(`${what}: ${check.count} geometry problems — ${check.problems.slice(0, 3).map((p) => `${p.kind} ${p.ids.join(' & ')}`).join('; ')}`)
  else ok(`${what}: settled, geometry holds`)
}

/** Until the page stops moving: banners that arrive late (version control, health) push the board
 *  down after it has drawn, and a press aimed before that lands on the wrong spot. */
async function steady(page) {
  await page.waitForLoadState('networkidle', { timeout: 10_000 }).catch(() => {})
  await page.waitForFunction(() => {
    const r = document.querySelector('[data-testid="graph-board"]')?.getBoundingClientRect()
    if (!r) return false
    const now = `${r.x},${r.y},${r.width},${r.height}`
    const w = window
    if (w.__liveRect !== now) { w.__liveRect = now; w.__liveSince = performance.now(); return false }
    return performance.now() - w.__liveSince > 500
  }, null, { timeout: 10_000, polling: 100 }).catch(() => {})
}

/** One step of the walk: a failure is recorded with a screenshot, and the walk goes on. */
async function attempt(page, title, fn) {
  step(title)
  try {
    await fn()
  } catch (e) {
    fail(`${title}: ${(e instanceof Error ? e.message : String(e)).split('\n')[0]}`)
    await page.screenshot({ path: `${OUT}/graph-live-failed-${title.toLowerCase().replace(/[^a-z]+/g, '-')}.png` }).catch(() => {})
  }
}

/** Press, wander a pixel, release — what a hand does (a click without the wander can pass where a
 *  hand's press would start a drag). */
async function press(page, locator) {
  await steady(page)
  const box = await locator.boundingBox()
  if (!box) throw new Error('nothing to press')
  const x = box.x + box.width / 2
  const y = box.y + box.height / 2
  await page.mouse.move(x, y)
  await page.mouse.down()
  await page.mouse.move(x + 1, y + 1)
  await page.mouse.up()
}

/** The zoom pill's Fit: everything drawn on screen (after a go-to, the camera can be anywhere). */
async function fit(page) {
  await page.getByRole('button', { name: 'Fit the board' }).click()
  await page.waitForTimeout(400)
  await steady(page)
}

const node = (page, id) => page.locator(`.react-flow__node[data-id="${id.replace(/[\\"]/g, '\\$&')}"]`)
const drawnIds = (page) => page.evaluate(() => [...document.querySelectorAll('.react-flow__node')].map((n) => n.getAttribute('data-id')))

/** Of `ids`, the first card on screen that holds others and is closed. */
async function firstClosed(page, ids) {
  return page.evaluate((ids) => {
    const board = document.querySelector('[data-testid="graph-board"]').getBoundingClientRect()
    for (const id of ids) {
      const el = document.querySelector(`.react-flow__node[data-id="${CSS.escape(id)}"]`)
      const chevron = el?.querySelector('.gx-chevron[aria-expanded="false"]')
      if (!chevron) continue
      const b = chevron.getBoundingClientRect()
      if (b.left > board.left + 20 && b.right < board.right - 20 && b.top > board.top + 60 && b.bottom < board.bottom - 20) return id
    }
    return null
  }, ids)
}

/** Where React Flow drew a node, in board coordinates (its wrapper's translate): the same at any zoom. */
const flowAt = (page, id) => page.evaluate((id) => {
  const m = /translate\(([-\d.]+)px,\s*([-\d.]+)px\)/.exec(document.querySelector(`.react-flow__node[data-id="${CSS.escape(id)}"]`)?.style.transform ?? '')
  return m ? { x: Number(m[1]), y: Number(m[2]) } : null
}, id)

async function walk(page, { view }) {
  let roots = []
  /** The search's hit (a column): the trace's starting point. */
  let hit = null
  await attempt(page, 'First screen', async () => {
    await page.goto(`${APP}/views/${view.id}`)
    await page.waitForSelector('[data-testid="graph-board"]', { timeout: 30_000 })
    await page.waitForSelector('.react-flow__node', { timeout: 30_000 })
    await steady(page)
    // The first-run tip about the simpler Business view sits over the toolbar until it is closed.
    const gotIt = page.getByRole('button', { name: 'Got it' })
    if (await gotIt.isVisible().catch(() => false)) { await gotIt.click(); ok('closed the first-run persona tip') }
    await settledAndSound(page, 'top level')
    roots = await drawnIds(page)
    roots.length > 0 ? ok(`${roots.length} top-level cards`) : fail('no cards on the first screen')
    await page.screenshot({ path: `${OUT}/graph-live-first.png` })
  })

  await attempt(page, 'Open three levels, each inside the last', async () => {
    let seen = new Set(roots)
    let target = await firstClosed(page, roots)
    for (let level = 1; level <= 3; level++) {
      if (!target) throw new Error(`level ${level}: nothing on screen to open`)
      await press(page, node(page, target).locator('.gx-chevron').first())
      await page.waitForFunction((id) => document.querySelector(`.react-flow__node[data-id="${CSS.escape(id)}"] .gx-chevron`)?.getAttribute('aria-expanded') === 'true', target, { timeout: 10_000 })
        .catch(() => { throw new Error(`level ${level}: pressing ${target}'s chevron did not open it`) })
      await settledAndSound(page, `level ${level} (${target})`)
      const now = await drawnIds(page)
      const fresh = now.filter((id) => !seen.has(id))
      if (!fresh.length) throw new Error(`level ${level}: opening ${target} drew nothing`)
      ok(`level ${level}: ${fresh.length} cards drawn inside it`)
      seen = new Set(now)
      target = await firstClosed(page, fresh)
    }
    const lines = await page.locator('.gx-line').count()
    lines ? ok(`${lines} lines drawn`) : fail('no lines drawn: lineage did not reach the board')
    await page.screenshot({ path: `${OUT}/graph-live-open.png` })
  })

  await attempt(page, 'Islands, Flow and Tree', async () => {
    for (const name of ['Flow', 'Tree', 'Islands']) {
      await page.getByRole('radio', { name }).click()
      await page.waitForTimeout(600)
      await settledAndSound(page, name)
      await page.screenshot({ path: `${OUT}/graph-live-${name.toLowerCase()}.png` })
    }
  })

  await attempt(page, 'Search the whole graph, go to a hit', async () => {
    const box = page.getByRole('combobox', { name: 'Search this view' })
    const answered = page.waitForResponse((r) => r.url().includes('/search/advanced') && r.request().method() === 'POST', { timeout: 20_000 }).catch(() => null)
    await box.click()
    await box.fill(QUERY)
    const res = await answered
    if (!res) throw new Error(`typing "${QUERY}" sent no search`)
    if (res.status() !== 200) throw new Error(`the search answered ${res.status()}: ${(await res.text()).slice(0, 240)}`)
    const option = page.getByRole('option', { name: QUERY }).first()
    await option.waitFor({ timeout: 20_000 }).catch(() => { throw new Error(`no top match for "${QUERY}"`) })
    await option.click()
    await page.waitForSelector('.react-flow__node .gx-match', { timeout: 20_000 })
      .catch(() => { throw new Error(`going to the hit for "${QUERY}" drew nothing marked`) })
    ok(`the hit for "${QUERY}" is drawn and marked`)
    hit = await page.evaluate(() => {
      const el = document.querySelector('.react-flow__node .gx-match')
      return el?.closest('[data-row-id]')?.getAttribute('data-row-id') ?? el?.closest('.react-flow__node')?.getAttribute('data-id') ?? null
    })
    await settledAndSound(page, 'after going to the hit')
    await page.screenshot({ path: `${OUT}/graph-live-search.png` })
    await page.getByRole('button', { name: 'Clear search' }).click()
    await page.waitForFunction(() => !document.querySelector('.react-flow__node .gx-match'), null, { timeout: 5_000 })
      .then(() => ok('cleared the search'), () => fail('clearing the search left matches marked'))
  })

  await attempt(page, 'Trace a column, then leave', async () => {
    if (!hit) throw new Error('the search found nothing to trace')
    await steady(page)
    const board = (await drawnIds(page)).sort().join(' ')
    const target = page.locator(`[data-row-id="${hit.replace(/[\\"]/g, '\\$&')}"]`).first()
    await ((await target.count()) ? target : node(page, hit)).click()
    const answered = page.waitForResponse((r) => r.url().includes('/trace/closure'), { timeout: 20_000 }).catch(() => null)
    await page.keyboard.press('t')
    const res = await answered
    if (!res) throw new Error('pressing T asked for no trace')
    if (res.status() !== 200) throw new Error(`the trace answered ${res.status()}: ${(await res.text()).slice(0, 240)}`)
    await page.waitForSelector('[data-trace-role="focus"]', { timeout: 20_000 })
      .catch(() => { throw new Error('the trace drew nothing as its focus') })
    // The walk is narrated until it is done.
    await page.waitForFunction(() => !document.querySelector('.nx-trace-stages'), null, { timeout: 60_000 })
      .catch(() => fail('the trace’s walk never finished'))
    // Where it reached: the hop columns either side of the focus ("1 up", "2 down"…). A closed card
    // there may hold its partner rather than be one (its part: `host`).
    const reached = await page.evaluate(() => ({
      columns: [...document.querySelectorAll('[data-flow-column][data-hop]')].map((e) => /^\d+ (?:up|down)/.exec(e.textContent.trim())?.[0]).filter(Boolean),
      roles: [...document.querySelectorAll('[data-trace-role]')].reduce((count, el) => ({ ...count, [el.dataset.traceRole]: (count[el.dataset.traceRole] ?? 0) + 1 }), {}),
    }))
    reached.columns.length
      ? ok(`traced ${hit}: ${reached.columns.join(', ')} (${Object.entries(reached.roles).map(([role, n]) => `${n} ${role}`).join(', ')})`)
      : fail(`the trace of ${hit} drew nothing upstream or downstream`)
    ;(await page.getByRole('region', { name: 'Trace dock' }).isVisible().catch(() => false))
      ? ok('the trace’s dock sits at the board’s foot') : fail('no trace dock')
    await settledAndSound(page, 'in the trace')
    await page.screenshot({ path: `${OUT}/graph-live-trace.png` })
    await page.keyboard.press('Escape')
    await page.waitForFunction(() => !document.querySelector('[data-trace-role]'), null, { timeout: 10_000 })
      .catch(() => { throw new Error('Esc did not leave the trace') })
    await page.waitForTimeout(600)
    ;(await drawnIds(page)).sort().join(' ') === board
      ? ok('Esc gives the board back as it was') : fail('leaving the trace did not give the board back as it was')
    await settledAndSound(page, 'after the trace')
  })

  await attempt(page, 'Types', async () => {
    await page.getByRole('tab', { name: 'Types' }).click()
    const types = page.getByRole('list', { name: 'Entity types' }).getByRole('listitem')
    await types.first().waitFor({ timeout: 15_000 })
    const counted = await page.waitForFunction(() => [...document.querySelectorAll('[aria-label="Entity types"] [role="listitem"]')]
      .some((el) => /\d/.test(el.textContent ?? '')), null, { timeout: 15_000 }).then(() => true, () => false)
    counted ? ok(`${await types.count()} types, counted by the server`) : fail('the Types tab shows no counts')
    const field = page.locator('[aria-label="Entity types"] [role="listitem"][data-type="schemaField"]')
    if (!(await field.count())) throw new Error('no schemaField type listed')
    await field.click()
    const entity = page.locator('[data-type-open] [role="listitem"]').first()
    await entity.waitFor({ timeout: 15_000 })
    const name = (await entity.getAttribute('title'))?.replace(/^Go to | on the board$/g, '')
    await entity.click()
    await page.waitForTimeout(800)
    await settledAndSound(page, `went to ${name} from Types`)
    await page.getByRole('tab', { name: 'Structure' }).click()
  })

  await attempt(page, 'Focus inside, and back', async () => {
    await fit(page)
    // An open container whose header is on screen and not under anything: its context menu.
    const at = await page.evaluate(() => {
      const board = document.querySelector('[data-testid="graph-board"]').getBoundingClientRect()
      for (const n of document.querySelectorAll('.react-flow__node')) {
        if (!n.querySelector('.gx-chevron[aria-expanded="true"]')) continue
        const b = n.getBoundingClientRect()
        const x = b.left + 24
        const y = b.top + 12
        if (x < board.left || x > board.right || y < board.top + 60 || y > board.bottom) continue
        if (!n.contains(document.elementFromPoint(x, y))) continue
        return { id: n.getAttribute('data-id'), x, y }
      }
      return null
    })
    if (!at) throw new Error('nothing open with its header on screen')
    await page.mouse.click(at.x, at.y, { button: 'right' })
    await page.getByRole('button', { name: 'Focus inside', exact: true }).click()
    const open = at.id
    // The board glides to the container first, then becomes what it holds: the path says so.
    const path = page.locator('nav[aria-label="Where the board is"]')
    const back = path.locator('button[title="Back out to the whole graph"]')
    await back.waitFor({ timeout: 10_000 }).catch(() => { throw new Error(`Focus inside ${open} did not change the board`) })
    await settledAndSound(page, `focused inside ${open}`)
    const here = (await path.locator('[aria-current="location"]').textContent())?.trim()
    ok(`the path ends at ${here}`)
    await page.screenshot({ path: `${OUT}/graph-live-focus.png` })
    await back.click()
    await back.waitFor({ state: 'detached', timeout: 10_000 }).catch(() => { throw new Error('backing out left the board inside') })
    await settledAndSound(page, 'back to the whole board')
  })

  await attempt(page, 'Drag a card, reload: it stays', async () => {
    await fit(page)
    const card = await firstClosed(page, await drawnIds(page))
    if (!card) throw new Error('no closed card on screen to drag')
    const box = await node(page, card).boundingBox()
    await page.mouse.move(box.x + 40, box.y + 20)
    await page.mouse.down()
    await page.mouse.move(box.x + 140, box.y + 120, { steps: 8 })
    await page.mouse.up()
    await settledAndSound(page, `dragged ${card}`)
    const moved = await flowAt(page, card)
    await page.waitForTimeout(1500)   // the per-person save is debounced
    const camera = () => page.evaluate(() => document.querySelector('.react-flow__viewport')?.style.transform ?? null)
    const savedCamera = await page.evaluate(() => {
      const key = Object.keys(localStorage).find((k) => k.startsWith('nx:graph-arrangement:v1:') && !k.endsWith(':index'))
      return key ? JSON.stringify(JSON.parse(localStorage.getItem(key) ?? '{}').viewport ?? null) : 'nothing saved'
    })
    const before = await camera()
    await page.reload()
    await page.waitForSelector('.react-flow__node', { timeout: 30_000 })
    await steady(page)
    await settledAndSound(page, 'after reload')
    const after = await flowAt(page, card)
    if (!moved || !after) {
      throw new Error(`${card} is not drawn after the reload (camera ${before} before, ${await camera()} after; saved ${savedCamera})`)
    }
    Math.abs(after.x - moved.x) < 1 && Math.abs(after.y - moved.y) < 1
      ? ok(`${card} came back where it was dragged`)
      : fail(`${card} was dragged to ${Math.round(moved.x)},${Math.round(moved.y)} but reloaded at ${Math.round(after.x)},${Math.round(after.y)}`)
  })

  await attempt(page, 'The view default: save, then clear', async () => {
    const saved = page.waitForResponse((r) => r.url().includes(`/views/${view.id}/arrangement`) && r.request().method() === 'PUT', { timeout: 15_000 }).catch(() => null)
    await page.getByRole('button', { name: 'Arrange' }).click()
    await page.getByRole('menuitem', { name: /Save as the view’s default/ }).click()
    const savedStatus = (await saved)?.status()
    savedStatus === 200 ? ok('saved as the view’s default') : fail(`saving the view’s default answered ${savedStatus ?? 'nothing'}`)
    const cleared = page.waitForResponse((r) => r.url().includes(`/views/${view.id}/arrangement`) && r.request().method() === 'PUT', { timeout: 15_000 }).catch(() => null)
    await page.getByRole('button', { name: 'Arrange' }).click()
    await page.getByRole('menuitem', { name: /Clear the view’s default/ }).click()
    const clearedStatus = (await cleared)?.status()
    clearedStatus === 200 ? ok('cleared the view’s default') : fail(`clearing the view’s default answered ${clearedStatus ?? 'nothing'}`)
  })

  await attempt(page, 'Business and Technical', async () => {
    for (const persona of ['Business', 'Technical']) {
      await page.getByRole('radio', { name: persona }).click()
      await page.waitForTimeout(500)
      await settledAndSound(page, persona)
      await page.screenshot({ path: `${OUT}/graph-live-${persona.toLowerCase()}.png` })
    }
  })
}

// ── Main ─────────────────────────────────────────────────────────────────────────────────────────

mkdirSync(OUT, { recursive: true })
const browser = await chromium.launch(process.env.CHROMIUM_PATH ? { executablePath: process.env.CHROMIUM_PATH } : {})
try {
  const context = await browser.newContext({ viewport: { width: 1600, height: 1000 } })
  step('Set up through the API')
  await signIn(context)
  const setup = await setUp(context)
  ok(`signed in; view ${setup.view.id} on ${GRAPH}; preview on; aggregation ${setup.aggregated ? 'ready' : 'NOT ready'}`)
  if (!setup.aggregated) fail('aggregation did not finish: roll-up lines between closed containers will be missing')
  const page = await context.newPage()
  const { problems, refusals } = watchProblems(page)
  await walk(page, setup)
  step('Console and requests')
  problems.length ? problems.slice(0, 10).forEach((p) => fail(p)) : ok('no console errors, no failed requests')
  for (const r of [...new Set(refusals)].slice(0, 20)) console.log(`  · refused: ${r}`)
} catch (e) {
  fail(e instanceof Error ? e.stack ?? e.message : String(e))
} finally {
  await browser.close()
}
console.log(failures.length ? `\n${failures.length} failed` : '\nall passed')
process.exit(failures.length ? 1 : 0)

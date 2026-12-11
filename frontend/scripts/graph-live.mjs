/**
 * graph-live — the new Graph board against the real stack: the API, FalkorDB with the demo seed
 * (`python backend/scripts/seed_falkordb.py --graph nexus_lineage`) and the app's dev server, as
 * `./dev.sh` runs them (or the native steps in docs/SETUP.md).
 *
 * It sets up what it needs through the API, idempotently: signs in (a forced first password change
 * goes to GRAPH_LIVE_NEW_PASSWORD), registers the FalkorDB provider, a workspace over the seed graph
 * with the system ontology, its aggregation, version control on its data source, a Graph view with a
 * display rule, and switches the preview on. Then it walks the board in Chromium, the way a reader
 * would — the rule's look, a column filter, Show only, the keys, and last an edit in a draft, saved,
 * reloaded and discarded — and fails on anything wrong: a console error, a failed request, an
 * overlap, a step that does not land.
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
/** The display rule setUp puts on the view: the datasets just inside SILVER, tinted, with its chip. */
const RULE = {
  id: 'graph-live-silver', name: 'Silver datasets', color: '#d97706', enabled: true, style: { chip: true, fill: true },
  predicate: {
    kind: 'group', op: 'and', children: [
      { kind: 'entityType', op: 'in', values: ['dataset'] },
      { kind: 'descendantOf', refs: [{ path: ['**', 'SILVER'] }], maxDepth: 1 },
    ],
  },
}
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
  const workspaces = (await call(context, 'GET', '/admin/workspaces')).body
  let workspace = workspaces.find((w) => w.name === NAME)
  if (!workspace) {
    const ontology = (await call(context, 'GET', '/admin/ontologies')).body.find((o) => o.isSystem)
    if (!ontology) throw new Error('no system ontology: the API seeds one at startup')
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
  // Its display rule, put in place (or back as it was) by its id.
  await call(context, 'PUT', `/views/${view.id}/library/rules/${RULE.id}`, { data: RULE })

  // The preview, and editing: a draft needs version control (both global, on by default).
  const features = (await call(context, 'GET', '/admin/features')).body
  const wanted = { graphExplorerEnabled: true, versioningEnabled: true, editModeEnabled: true }
  if (Object.entries(wanted).some(([k, v]) => features.values[k] !== v)) {
    await call(context, 'PATCH', '/admin/features', { data: { ...features.values, ...wanted, version: features.version } })
  }

  // Version control on the data source: the copy into the versioned store runs on the versioning
  // worker. Without it the board has no graph to open a draft on, and Edit stays off.
  const versioning = `/${workspace.id}/graph/bootstrap`
  const started = (await call(context, 'POST', `${versioning}?dataSourceId=${source.id}`, { expect: [200, 202] })).body
  let versioned = started.alreadyEnabled === true
  for (const deadline = Date.now() + 300_000; !versioned && Date.now() < deadline;) {
    const job = (await call(context, 'GET', `${versioning}/status?dataSourceId=${source.id}`)).body
    if (job.status === 'completed') versioned = true
    else if (job.status === 'failed') throw new Error(`enabling version control failed: ${JSON.stringify(job.failure ?? job.error)}`)
    else if (job.status === 'needs_decision' && job.awaiting === 'duplicates') {
      // The seed holds an identifier twice: keep one copy of each, as the enablement offers.
      await call(context, 'POST', `${versioning}/decision?dataSourceId=${source.id}`, { data: { action: 'collapse', fingerprint: job.duplicates.fingerprint } })
    } else if (job.status === 'needs_decision') throw new Error(`enabling version control waits on a decision about its ${job.awaiting}`)
    else await new Promise((r) => setTimeout(r, 2000))
  }
  if (!versioned) throw new Error('enabling version control did not finish in 5 minutes')
  return { workspace, source, view, aggregated }
}

/** The board's reads through the API: the top level, then every container's children page by page,
 *  each entity with its child count, in the order the server pages them. */
async function boardReads(context, { workspace, source }) {
  const out = { top: [], kids: {} }
  const count = (n) => n.childCount ?? '?'
  for (let cursor = null; ;) {
    const q = `dataSourceId=${source.id}&limit=1000&includeChildCount=true${cursor ? `&cursor=${encodeURIComponent(cursor)}` : ''}`
    const { body } = await call(context, 'GET', `/${workspace.id}/graph/nodes/top-level?${q}`)
    out.top.push(...body.nodes.map((n) => `${n.urn}|${count(n)}`))
    if (!body.hasMore) break
    cursor = body.nextCursor
  }
  let frontier = out.top.map((s) => s.split('|')).filter(([, c]) => c !== '0').map(([urn]) => ({ urn, offset: 0 }))
  while (frontier.length) {
    const next = []
    for (let i = 0; i < frontier.length; i += 50) {
      const parents = frontier.slice(i, i + 50)
      const { body } = await call(context, 'POST', `/${workspace.id}/graph/nodes/children-batch?dataSourceId=${source.id}`,
        { data: { parents, limit: 200, includeLineageEdges: false } })
      for (const p of parents) {
        const page = body.results[p.urn] ?? { children: [], hasMore: false }
        const list = (out.kids[p.urn] ??= [])
        for (const n of page.children) {
          list.push(`${n.urn}|${count(n)}`)
          if (count(n) !== 0 && !(n.urn in out.kids)) next.push({ urn: n.urn, offset: 0 })
        }
        if (page.hasMore) next.push({ urn: p.urn, offset: page.nextOffset ?? p.offset + page.children.length })
      }
    }
    frontier = next
  }
  return out
}

/** The walk's graph moved onto a key the platform owns, where the projector keeps the stored helpers
 *  the board reads (R6): its reads must answer as they did on the key it came from. One way — a later
 *  run finds the graph adopted (409) and compares the helpers' answers with themselves. */
async function adoptOntoPlatformKey(context, setup) {
  const { workspace, source } = setup
  const resolved = (await call(context, 'GET', `/${workspace.id}/versioning/resolve?dataSourceId=${source.id}`)).body
  const graphId = resolved.graphId ?? resolved.graph_id
  const watermark = async () => (await call(context, 'GET', `/${workspace.id}/versioning/graphs/${graphId}/watermark`)).body
  const before = await watermark()
  const read = await boardReads(context, setup)
  const adopted = await call(context, 'POST', `/admin/versioning/graphs/${graphId}/adopt`, { expect: [200, 202, 409] })
  const already = adopted.status === 409
  if (already && (adopted.body?.detail?.type ?? adopted.body?.type) !== 'already_adopted') {
    throw new Error(`adoption refused: ${JSON.stringify(adopted.body).slice(0, 300)}`)
  }
  let after
  for (const deadline = Date.now() + 600_000; ;) {
    after = await watermark()
    if (after.fresh && after.status === 'idle' && after.helpers?.ready) break
    if (Date.now() > deadline) throw new Error(`no helpers 10 minutes after adopting: ${JSON.stringify(after).slice(0, 400)}`)
    await new Promise((r) => setTimeout(r, 2000))
  }
  ok(already ? `already on a platform key (${after.projectionKey}), helpers ready`
    : `moved from ${before.projectionKey} (helpers ${before.helpers?.ready ? 'ready' : 'none'}) to ${after.projectionKey}, helpers ready`)
  const again = await boardReads(context, setup)
  const differ = Object.keys({ ...read.kids, ...again.kids })
    .filter((urn) => (read.kids[urn] ?? []).join() !== (again.kids[urn] ?? []).join())
  if (read.top.join() !== again.top.join()) fail(`the top level differs after adopting: ${read.top.length} entities before, ${again.top.length} after`)
  if (differ.length) fail(`${differ.length} containers' children differ after adopting, first ${differ[0]}`)
  if (read.top.join() === again.top.join() && !differ.length) {
    ok(`the same top level (${again.top.length}) and children of ${Object.keys(again.kids).length} containers, in order, with their counts`)
  }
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

/** The id of the card — or open container — drawn under this name. */
const idNamed = (page, name) => page.evaluate((name) => [...document.querySelectorAll('.react-flow__node')]
  .find((n) => n.querySelector('.gx-name')?.textContent?.trim() === name)?.getAttribute('data-id') ?? null, name)

/** The cards drawn inside an open container: Islands draws them within its box. */
const cardsInside = (page, id) => page.evaluate((id) => {
  const frame = document.querySelector(`.react-flow__node[data-id="${CSS.escape(id)}"]`)?.getBoundingClientRect()
  if (!frame) return []
  return [...document.querySelectorAll('.react-flow__node')].filter((n) => {
    const b = n.getBoundingClientRect()
    return n.getAttribute('data-id') !== id && n.querySelector('.gx-card')
      && b.left >= frame.left && b.right <= frame.right && b.top >= frame.top && b.bottom <= frame.bottom
  }).map((n) => n.getAttribute('data-id'))
}, id)

/** The tool row's Review & Save, in a draft (a drawer's own comes after it on the page). */
const reviewSave = (page) => page.getByRole('button', { name: /^Review & Save/ }).first()

/** A card's change mark, `added|modified|removed:staged|committed`, or null. */
const markOf = (page, id) => node(page, id).locator('[data-gx-change]').first().getAttribute('data-gx-change', { timeout: 2000 }).catch(() => null)

/** Open the container drawn under this name, by its chevron. */
async function openNamed(page, name) {
  const id = await idNamed(page, name)
  if (!id) throw new Error(`no ${name} drawn`)
  if (await node(page, id).locator('.gx-chevron[aria-expanded="true"]').count() === 0) {
    // Far out, chevrons step back: zoom in about the card, with the wheel, until its own shows.
    const chevron = node(page, id).locator('.gx-chevron').first()
    for (let i = 0; i < 12 && !(await chevron.isVisible()); i++) {
      const box = await node(page, id).boundingBox()
      if (!box) throw new Error(`${name} is not on screen`)
      await page.mouse.move(box.x + Math.min(box.width / 2, 60), box.y + Math.min(box.height / 2, 20))
      await page.mouse.wheel(0, -120)
      await page.waitForTimeout(150)
    }
    await press(page, chevron)
    await page.waitForFunction((id) => document.querySelector(`.react-flow__node[data-id="${CSS.escape(id)}"] .gx-chevron`)?.getAttribute('aria-expanded') === 'true', id, { timeout: 10_000 })
      .catch(() => { throw new Error(`pressing ${name}'s chevron did not open it`) })
  }
  await settledAndSound(page, `opened ${name}`)
  await fit(page)
  return id
}

/** Until a card's change mark reads `mark`. */
async function expectMark(page, id, mark, what) {
  const seen = await page.waitForFunction(({ id, mark }) => document.querySelector(`.react-flow__node[data-id="${CSS.escape(id)}"] [data-gx-change]`)?.getAttribute('data-gx-change') === mark,
    { id, mark }, { timeout: 15_000 }).then(() => true, () => false)
  if (!seen) throw new Error(`${what}: ${id} is marked ${(await markOf(page, id)) ?? 'not at all'}, not ${mark}`)
  ok(`${what}: marked ${mark}`)
}

/** The middle of a card's head (its name), on screen. */
async function headOf(page, id) {
  const b = await node(page, id).boundingBox()
  if (!b) throw new Error(`${id} is not on screen`)
  return { x: b.x + b.width / 2, y: b.y + Math.min(b.height, 60) / 2 }
}

/** A spot on a container's own header, on the board, clear of the board's edge (where a held
 *  grip pans) and of anything drawn over it, as near `near` as it can be: a drop there lands on
 *  the container itself. */
const headerSpot = (page, id, near) => page.evaluate(({ id, near }) => {
  const el = document.querySelector(`.react-flow__node[data-id="${CSS.escape(id)}"]`)
  const box = el?.getBoundingClientRect()
  const board = document.querySelector('[data-testid="graph-board"]')?.getBoundingClientRect()
  if (!box || !board) return null
  const xs = []
  for (let x = box.left + 40; x <= box.right - 40; x += 16) xs.push(x)
  xs.sort((a, b) => Math.abs(a - near.x) - Math.abs(b - near.x))
  for (const y of [box.top + 18, box.top + 28]) {
    if (y < board.top + 60 || y > board.bottom - 60) continue
    for (const x of xs) {
      if (x < board.left + 60 || x > board.right - 60) continue
      if (document.elementFromPoint(x, y)?.closest('.react-flow__node') === el) return { x, y }
    }
  }
  return null
}, { id, near })

/** Drag the board by an empty spot of it, as a hand pans it. */
async function panBy(page, dx, dy) {
  const spot = await page.evaluate(() => {
    const board = document.querySelector('[data-testid="graph-board"]').getBoundingClientRect()
    for (let y = board.top + 60; y < board.bottom - 60; y += 24) {
      for (let x = board.left + 60; x < board.right - 60; x += 24) {
        const el = document.elementFromPoint(x, y)
        if (el?.closest('.react-flow__pane') && !el.closest('.react-flow__node, .gx-lines')) return { x, y }
      }
    }
    return null
  })
  if (!spot) throw new Error('no empty spot on the board to pan it by')
  await page.mouse.move(spot.x, spot.y)
  await page.mouse.down()
  await page.mouse.move(spot.x + dx, spot.y + dy, { steps: 12 })
  await page.mouse.up()
  await page.waitForTimeout(300)
}

/** Zoom in with the wheel about the point between two spots, as a hand would, until a card's tools
 *  show (they step back at mid zoom) — and both spots are still well on the board. The point
 *  between them is brought to the board's middle first: the wheel zooms about the pointer, so
 *  zooming in near the board's edge would carry one of them off it. */
async function zoomBetween(page, a, b) {
  const board = page.locator('[data-testid="graph-board"]')
  const [p0, q0] = [await a(), await b()]
  const middle = await board.boundingBox()
  const dx = middle.x + middle.width / 2 - (p0.x + q0.x) / 2
  const dy = middle.y + middle.height / 2 - (p0.y + q0.y) / 2
  if (Math.abs(dx) > 40 || Math.abs(dy) > 40) await panBy(page, dx, dy)
  for (let i = 0; i < 16 && (await board.getAttribute('data-lod')) !== 'near'; i++) {
    const [p, q] = [await a(), await b()]
    await page.mouse.move((p.x + q.x) / 2, (p.y + q.y) / 2)
    await page.mouse.wheel(0, -120)
    await page.waitForTimeout(120)
  }
  await page.waitForTimeout(300)
  await steady(page)
  if ((await board.getAttribute('data-lod')) !== 'near') throw new Error('the wheel did not bring the board near enough for its tools')
  const box = await board.boundingBox()
  for (const p of [await a(), await b()]) {
    if (p.x < box.x + 60 || p.x > box.x + box.width - 60 || p.y < box.y + 60 || p.y > box.y + box.height - 60) {
      throw new Error(`zoomed in, a spot the drag needs is off the board (${Math.round(p.x)}, ${Math.round(p.y)})`)
    }
  }
}

/** Point at a card, so its tools show, and find one of them. */
async function toolOf(page, id, selector) {
  const tool = node(page, id).locator(selector).first()
  // Far out, a card's tools step back: zoom in about it, with the wheel, until they show.
  for (let i = 0; i < 12; i++) {
    const box = await node(page, id).boundingBox()
    if (!box) throw new Error(`${id} is not on screen`)
    await page.mouse.move(box.x + box.width / 2, box.y + Math.min(box.height, 60) / 2)
    if (await tool.waitFor({ timeout: i === 0 ? 2000 : 500 }).then(() => true, () => false)) return tool
    await page.mouse.wheel(0, -120)
    await page.waitForTimeout(150)
  }
  throw new Error(`pointing at ${id} showed no ${selector}`)
}

/** Press a tool, carry it over a spot, and let go there — a hand's drag, in steps. */
async function dragTo(page, tool, at, held) {
  const box = await tool.boundingBox()
  await page.mouse.move(box.x + box.width / 2, box.y + box.height / 2)
  await page.mouse.down()
  await page.mouse.move(at.x, at.y, { steps: 16 })
  await page.waitForTimeout(250)
  await held?.()
  await page.mouse.up()
}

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
    // The board's menu reads as a menu: its items are menu items.
    await page.getByRole('menuitem', { name: 'Focus inside', exact: true }).click()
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
    // A pin is kept against the card's container (`container>card`). The container itself may be drawn
    // elsewhere after a reload — what a reveal kept on the board is kept for the session only — so the
    // card is checked where it sits within it.
    const holder = await page.evaluate((card) => {
      const key = Object.keys(localStorage).find((k) => k.startsWith('nx:graph-arrangement:v1:') && !k.endsWith(':index'))
      const pins = key ? JSON.parse(localStorage.getItem(key) ?? '{}').pins?.nested ?? {} : {}
      const pin = Object.keys(pins).find((k) => k.endsWith(`>${card}`))
      return pin ? pin.slice(0, pin.length - card.length - 1) : null
    }, card)
    if (!holder) throw new Error(`dragging ${card} saved no pin`)
    const holderWas = await flowAt(page, holder)
    const before = await camera()
    await page.reload()
    await page.waitForSelector('.react-flow__node', { timeout: 30_000 })
    await steady(page)
    await settledAndSound(page, 'after reload')
    const after = await flowAt(page, card)
    const holderIs = await flowAt(page, holder)
    if (!moved || !after || !holderWas || !holderIs) {
      throw new Error(`${card} or its container is not drawn after the reload (camera ${before} before, ${await camera()} after; saved ${savedCamera})`)
    }
    const at = (p) => `${Math.round(p.x)},${Math.round(p.y)}`
    const [was, is] = [{ x: moved.x - holderWas.x, y: moved.y - holderWas.y }, { x: after.x - holderIs.x, y: after.y - holderIs.y }]
    Math.abs(is.x - was.x) < 1 && Math.abs(is.y - was.y) < 1
      ? ok(`${card} came back where it was dragged in its container`)
      : fail(`${card} was dragged to ${at(was)} in ${holder} but reloaded at ${at(is)} (the container drawn at ${at(holderWas)}, then ${at(holderIs)})`)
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

  // ── The rest of the chrome: a display rule's look, a column filter, Show only, the keys ──
  const chrome = { silver: null, datasets: [] }
  /** The camera, as React Flow's viewport is drawn. */
  const viewportNow = () => page.evaluate(() => {
    const m = /translate\(([-\d.]+)px,\s*([-\d.]+)px\)\s*scale\(([-\d.]+)\)/.exec(document.querySelector('.react-flow__viewport')?.style.transform ?? '')
    return m ? { x: Number(m[1]), y: Number(m[2]), zoom: Number(m[3]) } : null
  })
  const closeAll = async () => {
    const button = page.getByRole('button', { name: 'Close all', exact: true })
    if (await button.isEnabled()) {
      await button.click()
      await settledAndSound(page, 'closed all')
      await fit(page)
    }
  }

  await attempt(page, 'A display rule paints SILVER’s datasets', async () => {
    // From the top level: what earlier steps opened would leave these few cards far out.
    await closeAll()
    await openNamed(page, 'Snowflake')
    chrome.silver = await openNamed(page, 'SILVER')
    const gold = await openNamed(page, 'GOLD')
    chrome.datasets = (await cardsInside(page, chrome.silver)).filter((id) => !id.startsWith('more:'))
    if (!chrome.datasets.length) throw new Error('no dataset drawn inside SILVER')
    /** Each card's look: tinted by a rule, and whether it carries the rule's chip. */
    const looks = (ids) => page.evaluate(({ ids, name }) => ids.map((id) => {
      const card = document.querySelector(`.react-flow__node[data-id="${CSS.escape(id)}"] [data-entity-id="${CSS.escape(id)}"]`)
      return {
        id, fill: !!card?.hasAttribute('data-gx-rule-fill'),
        chip: [...(card?.querySelectorAll('[title], [aria-label]') ?? [])].some((el) => [el.getAttribute('title'), el.getAttribute('aria-label')].includes(name)),
      }
    }), { ids, name: RULE.name })
    // The rule's matches are asked of the server: each of SILVER's datasets is tinted and carries
    // its chip, and nothing else is.
    const painted = await page.waitForFunction((ids) => ids.every((id) => document.querySelector(`.react-flow__node[data-id="${CSS.escape(id)}"] [data-entity-id="${CSS.escape(id)}"][data-gx-rule-fill]`)),
      chrome.datasets, { timeout: 20_000 }).then(() => true, () => false)
    const silverLooks = await looks(chrome.datasets)
    const bare = silverLooks.filter((l) => !l.fill || !l.chip).map((l) => l.id)
    if (!painted || bare.length) throw new Error(`“${RULE.name}” left ${bare.length} of SILVER’s ${chrome.datasets.length} datasets without its tint or chip: ${bare.slice(0, 3).join(', ')}`)
    ok(`“${RULE.name}” tints SILVER’s ${chrome.datasets.length} datasets, its chip on each`)
    const others = await looks([chrome.silver, ...(await cardsInside(page, gold)).filter((id) => !id.startsWith('more:'))])
    const stray = others.filter((l) => l.fill || l.chip).map((l) => l.id)
    stray.length ? fail(`“${RULE.name}” also paints ${stray.slice(0, 3).join(', ')}: SILVER itself, or GOLD’s datasets`) : ok('SILVER itself and GOLD’s datasets wear none of it')
    await page.screenshot({ path: `${OUT}/graph-live-rules.png` })
  })

  await attempt(page, 'Filter a dataset’s columns', async () => {
    const [dataset] = chrome.datasets
    if (!dataset) throw new Error('no dataset of SILVER to open')
    const name = (await node(page, dataset).locator('.gx-name').first().textContent())?.trim()
    await openNamed(page, name)
    const rowNames = () => page.evaluate((id) => [...document.querySelectorAll(`.react-flow__node[data-id="${CSS.escape(id)}"] [data-row-id] .gx-row-name`)]
      .map((el) => el.textContent.trim()), dataset)
    const all = await rowNames()
    if (all.length < 2) throw new Error(`${name} lists ${all.length} column(s): too few to narrow`)
    // The longest of its names: the one the fewest others hold.
    const text = [...all].sort((a, b) => b.length - a.length)[0]
    await (await toolOf(page, dataset, 'button[aria-label^="Filter columns of"]')).click()
    const box = page.getByRole('textbox', { name: /^Column filter for/ })
    await box.fill(text)
    const listed = await page.waitForFunction(({ id, text }) => {
      const names = [...document.querySelectorAll(`.react-flow__node[data-id="${CSS.escape(id)}"] [data-row-id] .gx-row-name`)].map((el) => el.textContent.trim().toLowerCase())
      return names.length > 0 && names.every((n) => n.includes(text)) && names.length
    }, { id: dataset, text: text.toLowerCase() }, { timeout: 10_000 }).then((handle) => handle.jsonValue(), () => 0)
    if (!listed) throw new Error(`typing “${text}” did not narrow ${name}’s columns to those that hold it`)
    const count = ((await node(page, dataset).locator('.gx-match-count').first().textContent({ timeout: 3000 }).catch(() => '')) ?? '').trim()
    const [, matched, of] = /([\d,]+)\+? of ([\d,]+)/.exec(count) ?? []
    matched && Number(matched.replace(/,/g, '')) === listed && Number(of.replace(/,/g, '')) > listed
      ? ok(`“${text}” leaves ${listed} of ${name}’s columns; its footer reads “${count}”`)
      : fail(`filtered by “${text}”, ${name} lists ${listed} and its footer reads “${count}”`)
    await page.screenshot({ path: `${OUT}/graph-live-filter.png` })
    // Esc clears it: every column back.
    await box.press('Escape')
    await page.waitForFunction(({ id, n }) => document.querySelectorAll(`.react-flow__node[data-id="${CSS.escape(id)}"] [data-row-id]`).length === n, { id: dataset, n: all.length }, { timeout: 5000 })
      .then(() => ok('Esc clears it: every column is back'), async () => fail(`after Esc ${name} lists ${(await rowNames()).length} columns, not ${all.length}`))
    await settledAndSound(page, `${name}, filtered and cleared`)
  })

  await attempt(page, 'Show only what a search matches, then Highlight', async () => {
    await closeAll()
    // Nothing selected (a selection stays drawn whatever the search): Esc closes the drawer, then
    // lets go of the selection.
    await page.evaluate(() => document.activeElement?.blur())
    await page.keyboard.press('Escape')
    await page.keyboard.press('Escape')
    const before = (await drawnIds(page)).sort().join(' ')
    const box = page.getByRole('combobox', { name: 'Search this view' })
    await box.click()
    await box.fill(QUERY)
    await page.waitForFunction(() => document.querySelector('[data-testid="graph-board"]')?.getAttribute('data-gx-search') === 'on', null, { timeout: 20_000 })
      .catch(() => { throw new Error(`searching “${QUERY}” never marked the board`) })
    // The token's card: Show only.
    await page.getByRole('button', { name: /^Highlighting/ }).click()
    await page.getByRole('radio', { name: 'Show only' }).click()
    await page.getByRole('button', { name: /^Showing only/ }).click()
    await page.waitForFunction((before) => [...document.querySelectorAll('.react-flow__node')].map((n) => n.getAttribute('data-id')).sort().join(' ') !== before, before, { timeout: 10_000 })
      .catch(() => { throw new Error('Show only left the board as it was') })
    await settledAndSound(page, 'showing only matches')
    await fit(page)
    // Drawn: only what holds a match, each saying so; a tile tells what was left out.
    const drawn = await page.evaluate(() => [...document.querySelectorAll('.react-flow__node')].map((n) => ({
      id: n.getAttribute('data-id'), told: !!n.querySelector('.gx-match-badge, .gx-match'), tile: n.querySelector('.gx-more')?.innerText.replace(/\s*\n+\s*/g, ' · ') ?? null,
    })))
    const stray = drawn.filter((n) => !n.id.startsWith('more:') && !n.told).map((n) => n.id)
    const tile = drawn.find((n) => n.id === 'more:__top__')?.tile ?? ''
    if (stray.length) fail(`showing only matches, drawn though they show none: ${stray.slice(0, 3).join(', ')}`)
    else if (!tile.includes('left out')) fail(`showing only matches, the top’s tile reads “${tile}”`)
    else ok(`the top keeps ${drawn.filter((n) => !n.id.startsWith('more:')).length} that hold matches; its tile says “${tile}”`)
    await page.screenshot({ path: `${OUT}/graph-live-isolate.png` })
    // Highlight gives the board back. Fit first: the camera still frames the few Show only drew, and
    // the board draws only what is on screen.
    await page.getByRole('button', { name: /^Showing only/ }).click()
    await page.getByRole('radio', { name: 'Highlight' }).click()
    await page.getByRole('button', { name: /^Highlighting/ }).click()
    await settledAndSound(page, 'back to Highlight')
    await fit(page)
    await page.waitForFunction((before) => [...document.querySelectorAll('.react-flow__node')].map((n) => n.getAttribute('data-id')).sort().join(' ') === before, before, { timeout: 10_000 })
      .then(() => ok('Highlight gives the top level back as it was'), async () => {
        const now = await drawnIds(page)
        const was = before.split(' ')
        fail(`Highlight did not give the top level back: ${was.filter((id) => !now.includes(id)).join(', ') || 'nothing'} missing, ${now.filter((id) => !was.includes(id)).join(', ') || 'nothing'} more`)
      })
    await page.getByRole('button', { name: 'Clear search' }).click()
    await settledAndSound(page, 'the search cleared')
  })

  await attempt(page, 'Keys: ⌘0 fits the board, ? lists the keys', async () => {
    await fit(page)
    const fitted = await viewportNow()
    // Keys go to the board, not to the button last pressed.
    await page.evaluate(() => document.activeElement?.blur())
    const b = await page.locator('[data-testid="graph-board"]').boundingBox()
    await page.mouse.move(b.x + b.width * 0.3, b.y + b.height * 0.4)
    for (let i = 0; i < 4; i++) { await page.mouse.wheel(0, -120); await page.waitForTimeout(80) }
    await page.waitForTimeout(300)
    const near = (a, v) => !!a && !!v && Math.abs(a.zoom - v.zoom) < 0.001 && Math.abs(a.x - v.x) < 1 && Math.abs(a.y - v.y) < 1
    if (near(await viewportNow(), fitted)) throw new Error('the wheel did not move the camera')
    await page.keyboard.press('Control+0')
    await page.waitForFunction((v) => {
      const m = /translate\(([-\d.]+)px,\s*([-\d.]+)px\)\s*scale\(([-\d.]+)\)/.exec(document.querySelector('.react-flow__viewport')?.style.transform ?? '')
      return !!m && Math.abs(Number(m[3]) - v.zoom) < 0.001 && Math.abs(Number(m[1]) - v.x) < 1 && Math.abs(Number(m[2]) - v.y) < 1
    }, fitted, { timeout: 5000 })
      .then(() => ok('⌘0 frames the board as Fit does'), async () => fail(`⌘0 left the camera at ${JSON.stringify(await viewportNow())}, not ${JSON.stringify(fitted)}`))
    await page.keyboard.press('?')
    const list = page.getByRole('dialog', { name: 'Keyboard shortcuts' })
    await list.waitFor({ timeout: 5000 }).catch(() => { throw new Error('? listed no keys') })
    const lacking = []
    for (const key of ['Fit the board', 'Trace what is selected']) if (!(await list.getByText(key, { exact: true }).count())) lacking.push(key)
    lacking.length ? fail(`the keys’ list lacks ${lacking.join(', ')}`) : ok('? lists the board’s keys')
    // The list fades in: screenshot it once it has.
    await page.waitForTimeout(300)
    await page.screenshot({ path: `${OUT}/graph-live-shortcuts.png` })
    await page.keyboard.press('Escape')
    await list.waitFor({ state: 'hidden', timeout: 5000 }).then(() => ok('Esc closes the list'), () => fail('Esc did not close the keys’ list'))
  })

  // ── The keyboard, as a reader who can't use a pointer goes: Tab onto the board, the arrows by
  // structure, → to open and step in, ← to step out and close, Shift+F10 for a card's menu, and T
  // from the structure panel. ──
  await attempt(page, 'The keyboard: Tab in, the arrows, Shift+F10, T from the structure panel', async () => {
    await closeAll()
    // Every top-level card on screen: a card off it takes focus only once it is drawn.
    await fit(page)
    const focusedCard = () => page.evaluate(() => {
      const el = document.activeElement?.closest('.react-flow__node')
      if (!el) return null
      const name = (el.getAttribute('aria-labelledby') ?? '').split(' ').map((id) => document.getElementById(id)?.textContent ?? '').join(' ').trim()
      return {
        id: el.getAttribute('data-id'),
        name,
        role: el.getAttribute('aria-roledescription'),
        ring: el.matches(':focus-visible') && getComputedStyle(el, '::after').outlineStyle === 'solid',
        closed: el.querySelector('.gx-chevron')?.getAttribute('aria-expanded') === 'false',
      }
    })
    /** Until focus is on the card `want`, or on any card but `from` (a move can wait for a card
     *  to be drawn). */
    const focusMoves = (where, what) => page.waitForFunction(({ want, from }) => {
      const id = document.activeElement?.closest('.react-flow__node')?.getAttribute('data-id')
      return !!id && (want ? id === want : id !== from)
    }, where, { timeout: 5000 }).catch(() => { throw new Error(what) })
    /** Whether the focused card is selected, given a moment (the selection follows the key up). */
    const selectedNow = () => page.waitForFunction(() => {
      const el = document.activeElement?.closest('.react-flow__node')
      return !!el && (!!el.querySelector('.gx-selected') || el.classList.contains('gx-selected'))
    }, null, { timeout: 3000 }).then(() => true, () => false)
    const status = page.locator('[data-gx-status]')
    const said = (pattern, what) => page.waitForFunction(
      (source) => new RegExp(source).test(document.querySelector('[data-gx-status]')?.textContent ?? ''),
      pattern.source, { timeout: 10_000 },
    ).catch(async () => { throw new Error(`${what}: the board said "${await status.textContent()}"`) })

    // Tab from the top of the page until focus reaches the board: it is one tab stop.
    await page.evaluate(() => (document.activeElement instanceof HTMLElement ? document.activeElement.blur() : undefined))
    let at = null
    for (let i = 0; i < 150 && !at; i++) {
      await page.keyboard.press('Tab')
      at = await focusedCard()
    }
    if (!at) throw new Error('Tab never reached a card on the board')
    if (!at.name) throw new Error(`the card Tab reached (${at.id}) has no name`)
    ok(`Tab reaches the board on ${at.role ?? 'a card'} "${at.name}"`)
    at.ring ? ok('the focused card shows its focus ring') : fail(`no focus ring on ${at.name}`)

    // ↓ steps on in reading order, and selects where it lands.
    await page.keyboard.press('ArrowDown')
    await focusMoves({ from: at.id }, '↓ moved focus nowhere')
    const next = await focusedCard()
    ;(await selectedNow()) ? ok(`↓ steps to "${next.name}" and selects it`) : fail(`↓ reached "${next.name}" without selecting it`)
    // A closed container to open: the one ↓ reached, or the first.
    if (!next.closed) {
      await page.keyboard.press('ArrowUp')
      await focusMoves({ want: at.id }, `↑ did not go back to "${at.name}"`)
    }
    const box = await focusedCard()
    if (!box?.closed) throw new Error(`neither "${at.name}" nor "${next.name}" holds anything to open`)

    // → opens it, keeping focus there; → again steps inside; ← back out; ← again closes it.
    await page.keyboard.press('ArrowRight')
    await said(/opened/, `→ on "${box.name}"`)
    await settledAndSound(page, `${box.name} opened from the keyboard`)
    ;(await focusedCard())?.id === box.id ? ok(`→ opens "${box.name}" and keeps focus on it; the board says "${await status.textContent()}"`)
      : fail(`opening "${box.name}" took focus off it`)
    await page.keyboard.press('ArrowRight')
    await focusMoves({ from: box.id }, `→ on the open "${box.name}" did not step inside it`)
    const inside = await focusedCard()
    ok(`→ steps inside, to "${inside.name}"`)
    await page.keyboard.press('ArrowLeft')
    await focusMoves({ want: box.id }, `← from "${inside.name}" did not go back to "${box.name}"`)
    ok(`← steps back out to "${box.name}"`)
    await page.keyboard.press('ArrowLeft')
    await said(/closed/, `← on the open "${box.name}"`)
    await settledAndSound(page, `${box.name} closed from the keyboard`)
    ok(`← closes it; the board says "${await status.textContent()}"`)

    // Shift+F10 opens the card's menu with focus on its first item; Esc gives focus back.
    await page.keyboard.press('Shift+F10')
    const menu = page.locator('[data-canvas-context-menu] [role="menu"]')
    await menu.waitFor({ timeout: 5000 }).catch(() => { throw new Error('Shift+F10 opened no menu') })
    await page.waitForFunction(() => !!document.activeElement?.closest('[data-canvas-context-menu]') && /^menuitem/.test(document.activeElement.getAttribute('role') ?? ''), null, { timeout: 5000 })
      .then(async () => ok(`Shift+F10 opens "${box.name}"'s menu, focus on "${(await page.evaluate(() => document.activeElement?.textContent ?? '')).trim()}"`),
        () => fail('Shift+F10 opened the menu without focus in it'))
    await page.keyboard.press('Escape')
    await menu.waitFor({ state: 'hidden', timeout: 5000 }).catch(() => { throw new Error('Esc did not close the menu') })
    ;(await focusedCard())?.id === box.id ? ok('Esc closes the menu and gives focus back to the card') : fail('closing the menu left focus off the card')

    // T from the structure panel traces the row it is on.
    const tree = page.getByRole('tree', { name: 'Everything loaded' })
    // A step that failed on the Types tab can leave it showing.
    if (!(await tree.isVisible().catch(() => false))) await page.getByRole('tab', { name: 'Structure' }).click().catch(() => {})
    if (!(await tree.isVisible().catch(() => false))) throw new Error('no structure panel to work from')
    await tree.focus()
    await page.keyboard.press('Home')
    const row = await page.evaluate(() => {
      const t = document.querySelector('[role="tree"][aria-label="Everything loaded"]')
      const id = t?.getAttribute('aria-activedescendant')
      return id ? (document.getElementById(id)?.getAttribute('title') ?? '').split(' — ')[0] : null
    })
    if (!row) throw new Error('Home in the structure panel reached no row')
    const answered = page.waitForResponse((r) => r.url().includes('/trace/closure'), { timeout: 20_000 }).catch(() => null)
    await page.keyboard.press('t')
    if (!(await answered)) throw new Error(`T on "${row}" in the structure panel asked for no trace`)
    await page.waitForSelector('[data-trace-role="focus"]', { timeout: 20_000 }).catch(() => { throw new Error(`T on "${row}" drew no trace`) })
    await said(/^Tracing /, 'T from the structure panel')
    ok(`T in the structure panel traces "${row}"; the board says "${await status.textContent()}"`)
    await page.waitForFunction(() => !document.querySelector('.nx-trace-stages'), null, { timeout: 60_000 }).catch(() => {})
    await page.keyboard.press('Escape')
    await page.waitForFunction(() => !document.querySelector('[data-trace-role]'), null, { timeout: 10_000 })
      .catch(() => { throw new Error('Esc did not leave the trace') })
    await said(/Left the trace/, 'Esc in the trace')
    ok('Esc leaves the trace, and the board says so')
    await settledAndSound(page, 'after the keyboard')
  })

  // ── Open level, the board's own: a level at a time, over the server's batch of first pages. The
  // seed's 586 entities are fewer than a checkpoint's 2,000, so it never pauses here (the harness's
  // `pause` screenshot does). ──
  await attempt(page, 'Open level, twice', async () => {
    await closeAll()
    const button = page.getByRole('button', { name: /Open level/ }).first()
    let before = new Set(await drawnIds(page))
    for (const level of [1, 2]) {
      await press(page, button)
      await page.getByText(new RegExp(`^Opened level ${level} |^Everything inside`)).first().waitFor({ timeout: 60_000 })
        .catch(() => { throw new Error(`Open level ${level}: the run never said it was done`) })
      await settledAndSound(page, `Open level ${level}`)
      await fit(page)
      const now = await drawnIds(page)
      const fresh = now.filter((id) => !before.has(id))
      if (!fresh.length) throw new Error(`Open level ${level} drew nothing new`)
      ok(`Open level ${level}: ${fresh.length} more cards drawn (${now.length} in all)`)
      before = new Set(now)
    }
    await page.screenshot({ path: `${OUT}/graph-live-open-level.png` })
    await closeAll()
  })

  // ── An edit in a draft: made, saved, reloaded, discarded ──
  // In the seed's Snowflake platform: SILVER and GOLD hold datasets; TRANSFORMS links two of them.
  const draft = { silver: null, gold: null, renamed: null, original: null, added: null, partner: null }
  const NEW_NAME = 'walk_renamed_dataset'
  const ADDED = 'walk_new_dataset'

  await attempt(page, 'Edit: open a draft', async () => {
    await fit(page)
    const edit = page.locator('[data-toolbar-item="edit"]')
    await edit.waitFor({ timeout: 15_000 })
    if (await edit.isDisabled()) throw new Error('Edit is off: version control is not on for the data source')
    const made = page.waitForResponse((r) => /\/versioning\/graphs\/[^/]+\/branches$/.test(new URL(r.url()).pathname) && r.request().method() === 'POST', { timeout: 20_000 }).catch(() => null)
    // The draft's graph is read afresh: the board empties, then draws the draft's top level.
    const read = page.waitForResponse((r) => {
      const url = new URL(r.url())
      return url.pathname.endsWith('/nodes/top-level') && url.searchParams.has('branchId')
    }, { timeout: 30_000 }).catch(() => null)
    await edit.click()
    const dialog = page.getByRole('dialog').filter({ has: page.getByRole('heading', { name: 'Start editing' }) })
    await dialog.waitFor({ timeout: 10_000 })
    await dialog.getByRole('button', { name: 'Create & edit' }).click()
    const res = await made
    if (![200, 201].includes(res?.status())) throw new Error(`Create & edit answered ${res?.status() ?? 'nothing'}`)
    await reviewSave(page).waitFor({ timeout: 15_000 })
    ok('a new draft is open: the tool row offers Review & Save')
    if (!(await read)) throw new Error('the draft’s top level was never read')
    await page.waitForFunction(() => [...document.querySelectorAll('.react-flow__node .gx-name')].some((n) => n.textContent.trim()), null, { timeout: 15_000 })
      .catch(() => { throw new Error('in the draft, the board drew nothing') })
    await settledAndSound(page, 'in the draft')
  })

  await attempt(page, 'Edit: rename, add inside, move by the grip, draw a link', async () => {
    // From the top level: what earlier steps opened would leave these few cards far out.
    const closeAll = page.getByRole('button', { name: 'Close all', exact: true })
    if (await closeAll.isEnabled()) {
      await closeAll.click()
      await settledAndSound(page, 'closed all')
      await fit(page)
    }
    await openNamed(page, 'Snowflake')
    draft.silver = await openNamed(page, 'SILVER')
    draft.gold = await openNamed(page, 'GOLD')

    // Rename a dataset of SILVER: select it, F2, a new name, Enter.
    const [dataset] = await cardsInside(page, draft.silver)
    if (!dataset) throw new Error('no dataset drawn inside SILVER')
    draft.renamed = dataset
    draft.original = (await node(page, dataset).locator('.gx-name').first().textContent())?.trim()
    await press(page, node(page, dataset).locator('.gx-card').first())
    await page.keyboard.press('F2')
    const input = page.locator('input:focus')
    await input.waitFor({ timeout: 5000 }).catch(() => { throw new Error('F2 opened no name to edit') })
    await input.fill(NEW_NAME)
    await input.press('Enter')
    await expectMark(page, dataset, 'modified:staged', `${draft.original} renamed with F2`)
    await settledAndSound(page, `renamed ${draft.original}`)

    // A new dataset inside SILVER, from its menu's Add Child Entity (the builder, in the right rail).
    // The menu from its title: a line may cross the island's body (lines yield only on its header).
    const title = await node(page, draft.silver).locator('.gx-island__title, .gx-section__title').first().boundingBox()
    if (!title) throw new Error('SILVER\'s title is not on screen')
    await page.mouse.click(title.x + Math.min(title.width / 2, 24), title.y + title.height / 2, { button: 'right' })
    await page.getByRole('menuitem', { name: 'Add Child Entity', exact: true }).click()
    const types = page.getByPlaceholder('Search entity types...')
    await types.waitFor({ timeout: 10_000 })
    await types.fill('dataset')
    await types.press('Enter')
    const name = page.getByPlaceholder('Enter display name...')
    await name.waitFor({ timeout: 5000 })
    await name.fill(ADDED)
    await page.getByRole('button', { name: 'Add', exact: true }).click()
    // Its name field empty again, Esc closes the builder.
    await name.press('Escape')
    await page.getByRole('heading', { name: 'Add entities' }).waitFor({ state: 'detached', timeout: 5000 }).catch(() => fail('Esc did not close the builder'))
    await page.waitForFunction((n) => [...document.querySelectorAll('.react-flow__node .gx-name')].some((e) => e.textContent.trim() === n), ADDED, { timeout: 10_000 })
      .catch(() => { throw new Error(`${ADDED} is not drawn`) })
    draft.added = await idNamed(page, ADDED)
    if (!(await cardsInside(page, draft.silver)).includes(draft.added)) throw new Error(`${ADDED} is not drawn inside SILVER`)
    await expectMark(page, draft.added, 'added:staged', `${ADDED} added inside SILVER`)

    // Into GOLD by its grip: the chip under the pointer says so before the drop — let go on GOLD's
    // own header, as near the dataset as it can be.
    const goldHead = async () => {
      const [b, near] = [await node(page, draft.gold).boundingBox(), await headOf(page, draft.added)]
      if (!b) throw new Error('GOLD is not on screen')
      return { x: Math.min(Math.max(near.x, b.x + 40), b.x + b.width - 40), y: b.y + 18 }
    }
    await zoomBetween(page, () => headOf(page, draft.added), goldHead)
    const grip = await toolOf(page, draft.added, '[aria-label$="to another parent"]')
    const spot = await headerSpot(page, draft.gold, await headOf(page, draft.added))
    if (!spot) throw new Error('no spot on GOLD\'s header to let go on')
    let says = ''
    await dragTo(page, grip, spot, async () => {
      says = ((await page.locator('[data-drop-hint]').textContent({ timeout: 3000 }).catch(() => '')) ?? '').trim()
      await page.screenshot({ path: `${OUT}/graph-live-grip.png` })
    })
    if (!/Move inside GOLD.*changes the data/.test(says)) throw new Error(`held over GOLD, the chip read “${says}”`)
    ok(`held over GOLD, the chip read “${says}”`)
    await settledAndSound(page, `moved ${ADDED}`)
    await fit(page)
    draft.added = await idNamed(page, ADDED)
    if (!(await cardsInside(page, draft.gold)).includes(draft.added)) throw new Error(`let go, ${ADDED} is not drawn inside GOLD`)
    ok(`let go, ${ADDED} is drawn inside GOLD`)

    // A link from it to another dataset of GOLD: at once when one relationship type fits, else the
    // picker asks which.
    // The nearest other dataset of GOLD, so both stay on screen as the board comes near.
    const from = await headOf(page, draft.added)
    let nearest = Infinity
    for (const id of await cardsInside(page, draft.gold)) {
      if (id === draft.added) continue
      const at = await headOf(page, id)
      const d = Math.hypot(at.x - from.x, at.y - from.y)
      if (d < nearest) [nearest, draft.partner] = [d, id]
    }
    if (!draft.partner) throw new Error('no other dataset drawn inside GOLD')
    await zoomBetween(page, () => headOf(page, draft.added), () => headOf(page, draft.partner))
    const handle = await toolOf(page, draft.added, 'button[data-connect-handle]')
    await dragTo(page, handle, await headOf(page, draft.partner))
    const picker = page.getByRole('heading', { name: 'Connect', exact: true })
    if (await picker.waitFor({ timeout: 2000 }).then(() => true, () => false)) {
      await page.getByRole('button', { name: /^Transforms/ }).click()
      ok('the picker asked which type: Transforms')
    } else ok('one relationship type fits: linked at once')
    await page.waitForSelector('.gx-line[data-line-change="added"]', { timeout: 10_000 })
      .then(() => ok('its line is drawn, marked new'), () => fail('no line drawn marked new'))
    await settledAndSound(page, 'after the edits')
    await page.screenshot({ path: `${OUT}/graph-live-edit.png` })
  })

  await attempt(page, 'Edit: Review & Save', async () => {
    await reviewSave(page).click()
    const panel = page.getByRole('dialog', { name: 'Review & Save Changes' })
    await panel.waitFor({ timeout: 10_000 })
    // The rename, the new dataset (its move points its create at GOLD) and the link.
    const save = panel.getByRole('button', { name: /^Save \d+ changes?$/ })
    const label = ((await save.textContent()) ?? '').trim()
    label === 'Save 3 changes' ? ok('the panel lists the 3 changes') : fail(`the panel offers “${label}”, not 3 changes`)
    await page.screenshot({ path: `${OUT}/graph-live-review.png` })
    const saved = page.waitForResponse((r) => r.url().includes('/graph/changes') && r.request().method() === 'POST', { timeout: 30_000 }).catch(() => null)
    await save.click()
    const res = await saved
    if (res?.status() !== 200) throw new Error(`the save answered ${res?.status() ?? 'nothing'}${res ? `: ${(await res.text()).slice(0, 240)}` : ''}`)
    await page.getByText('Saved to draft.').first().waitFor({ timeout: 10_000 })
      .then(() => ok('saved: “Saved to draft.”'), () => fail('no “Saved to draft.” notice'))
    // Saved to the draft, the panel closes by itself.
    await panel.waitFor({ state: 'hidden', timeout: 10_000 }).catch(() => { throw new Error('the panel stayed open after the save') })
    await settledAndSound(page, 'after the save')
    await fit(page)
    // The new dataset has its real id now; once the draft's diff is read again, the marks say saved.
    draft.added = await idNamed(page, ADDED)
    if (!draft.added) throw new Error(`after the save ${ADDED} is not drawn`)
    await expectMark(page, draft.added, 'added:committed', `${ADDED} saved`)
    await expectMark(page, draft.renamed, 'modified:committed', `${NEW_NAME} saved`)
  })

  await attempt(page, 'Edit: reload in the draft', async () => {
    if (!new URL(page.url()).searchParams.get('branch')) fail('the address does not keep the draft (?branch=)')
    await page.reload()
    await page.waitForSelector('.react-flow__node', { timeout: 30_000 })
    await steady(page)
    await settledAndSound(page, 'reloaded')
    await reviewSave(page).waitFor({ timeout: 15_000 })
      .catch(() => { throw new Error('after a reload the draft is not open') })
    await fit(page)
    // In the session a renamed card stays drawn; reloaded, it takes its place by its new name — here
    // past SILVER's window, behind its "+N more", which says a change is inside. Show more draws it.
    if (!(await idNamed(page, NEW_NAME))) {
      const more = node(page, `more:${draft.silver}`)
      if (!(await more.count())) throw new Error(`after a reload ${NEW_NAME} is not drawn, and SILVER shows no more`)
      if (!(await more.getByText('Changed inside').count())) fail(`SILVER's "+N more" does not say a change is inside it`)
      await press(page, more.locator('button.gx-more').first())
      await settledAndSound(page, 'SILVER, shown more')
      await fit(page)
    }
    if (!(await idNamed(page, NEW_NAME))) fail(`after a reload ${NEW_NAME} is not drawn`)
    else ok(`the rename is there: ${NEW_NAME}`)
    draft.added = await idNamed(page, ADDED)
    if (!draft.added || !(await cardsInside(page, draft.gold)).includes(draft.added)) throw new Error(`after a reload ${ADDED} is not drawn inside GOLD`)
    await expectMark(page, draft.added, 'added:committed', `${ADDED} inside GOLD`)
    const linked = await page.evaluate(({ a, b }) => [...document.querySelectorAll('.gx-line')]
      .some((l) => { const ends = (l.getAttribute('data-line-id') ?? '').split('>'); return ends.includes(a) && ends.includes(b) }), { a: draft.added, b: draft.partner })
    linked ? ok('and its link to the other dataset is drawn') : fail('after a reload the link is not drawn')
    await page.screenshot({ path: `${OUT}/graph-live-draft.png` })
  })

  await attempt(page, 'Edit: discard the draft', async () => {
    page.once('dialog', (d) => void d.accept())
    const abandoned = page.waitForResponse((r) => r.url().includes('/abandon') && r.request().method() === 'POST', { timeout: 20_000 }).catch(() => null)
    await page.getByRole('button', { name: 'Discard draft' }).click()
    const res = await abandoned
    if (!res || res.status() >= 300) throw new Error(`discarding the draft answered ${res?.status() ?? 'nothing'}`)
    await page.getByText('Draft discarded.').first().waitFor({ timeout: 10_000 })
      .then(() => ok('discarded: “Draft discarded.”'), () => fail('no “Draft discarded.” notice'))
    await page.locator('[data-toolbar-item="edit"]').waitFor({ timeout: 15_000 })
    await settledAndSound(page, 'back on Published')
    await fit(page)
    if (await idNamed(page, ADDED)) fail(`back on Published, ${ADDED} is still drawn`)
    else if (await idNamed(page, NEW_NAME)) fail(`back on Published, ${NEW_NAME} is still drawn`)
    else if (draft.original && !(await idNamed(page, draft.original))) fail(`back on Published, ${draft.original} is not drawn under its own name`)
    else ok('back on Published: none of it is there')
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
  step('Adopt onto a platform key: the board reads the same')
  await adoptOntoPlatformKey(context, setup).catch((e) => fail(e instanceof Error ? e.message : String(e)))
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

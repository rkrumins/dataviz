/**
 * The board from far away (zoomed out past `LOD_MAP`): a few labelled blocks to read it by — each
 * entity at the top of the board (Islands), each level (Tree), each column (Flow) — with how much
 * is in each and what crosses its edge (model/overview.ts). A click flies into a block, near enough
 * to read; pointing at an entity's block shows it on the board. Mounted only while the board is
 * that far out: one render each time the zoom crosses the line.
 */
import { memo, useMemo } from 'react'
import { useReactFlow, useStore } from '@xyflow/react'
import { DynamicIcon } from '@/components/ui/DynamicIcon'
import { useViewEntityType } from '@/hooks/useViewSchema'
import { nodeIndexOf } from '@/lib/storeIndex'
import { useCanvasStore } from '@/store/canvas'
import { formatCount } from '../lines/geometry'
import { revealCamera } from '../model/reveal'
import { placeLabels, type OverviewBlock } from '../model/overview'
import { LOD_MAP, reducedMotion } from '../motion'
import { useBoardFocus } from '../state/boardFocus'
import { Z } from '../toFlow'
import { ViewportPortal } from '../ViewportPortal'
import { useStep } from './useStep'

function figures(b: OverviewBlock): string {
  const parts = [`${formatCount(b.entities)} drawn`]
  if (b.inside > 0) parts.push(`${formatCount(b.inside)} within`)
  if (b.in > 0) parts.push(`${formatCount(b.in)} in`)
  if (b.out > 0) parts.push(`${formatCount(b.out)} out`)
  return parts.join(' · ')
}

function EntityTitle({ id }: { id: string }) {
  const { name, icon, color } = useStep(id)
  const node = useCanvasStore((s) => nodeIndexOf(s.nodes).get(id))
  const type = useViewEntityType(String(node?.data?.type ?? ''))
  return (
    <>
      <span className="gx-map-block__glyph" style={{ background: `${color}2e`, color }}>
        <DynamicIcon name={icon} className="w-[1em] h-[1em]" />
      </span>
      <span className="gx-map-block__name" title={type?.name ? `${name} · ${type.name}` : name}>{name}</span>
    </>
  )
}

const Block = memo(function Block({ block, color, labelled, onGo }: { block: OverviewBlock; color: string; labelled: boolean; onGo: (b: OverviewBlock) => void }) {
  const focus = useBoardFocus()
  const { box } = block
  const says = `${block.title ?? 'This part of the board'} — ${figures(block)}`
  return (
    <button
      type="button"
      className="gx-map-block nodrag nopan"
      style={{ transform: `translate(${box.x}px, ${box.y}px)`, width: box.w, height: box.h, zIndex: Z.map, '--gx-type': color } as React.CSSProperties}
      data-map-block={block.id}
      data-labelled={labelled || undefined}
      aria-label={says}
      title={labelled ? undefined : says}
      onClick={(e) => { e.stopPropagation(); onGo(block) }}
      onPointerEnter={() => { if (block.entity) focus.show(block.entity) }}
      onPointerLeave={() => { if (block.entity) focus.show(null) }}
    >
      {labelled && (
        <span className="gx-map-block__label">
          <span className="gx-map-block__title">
            {block.entity ? <EntityTitle id={block.entity} /> : <span className="gx-map-block__name">{block.title}</span>}
            <span className="gx-map-block__count">{formatCount(block.entities)}</span>
          </span>
          <span className="gx-map-block__figures">{figures(block)}</span>
        </span>
      )}
    </button>
  )
})

export const OverviewLayer = memo(function OverviewLayer({ blocks, colorOf, onWent }: {
  blocks: readonly OverviewBlock[]
  /** A block's colour: its entity's type colour, else the board's accent. */
  colorOf: (block: OverviewBlock) => string
  /** A block was gone to (focus goes on to what it holds: the layer goes as the camera nears it). */
  onWent?: (block: OverviewBlock) => void
}) {
  const rf = useReactFlow()
  // Zero while the board is nearer than the map; else the zoom, in hundredths (labels are placed
  // for it — a step at a time, not on every frame of a zoom).
  const zoom = useStore((s) => (s.transform[2] <= LOD_MAP ? Math.round(s.transform[2] * 100) / 100 : 0))
  const view = useStore((s) => ({ w: s.width, h: s.height }), (a, b) => a.w === b.w && a.h === b.h)
  const labelled = useMemo(() => (zoom > 0 ? placeLabels(blocks, zoom) : new Set<string>()), [blocks, zoom])
  if (!zoom) return null
  const go = (b: OverviewBlock) => {
    const cam = revealCamera(b.box, { w: view.w, h: view.h, zoom: rf.getZoom() })
    void rf.setCenter(cam.x, cam.y, { zoom: cam.zoom, duration: reducedMotion() ? 0 : 450 })
    onWent?.(b)
  }
  return (
    <ViewportPortal>
      {blocks.map((b) => <Block key={b.id} block={b} color={colorOf(b)} labelled={labelled.has(b.id)} onGo={go} />)}
    </ViewportPortal>
  )
})

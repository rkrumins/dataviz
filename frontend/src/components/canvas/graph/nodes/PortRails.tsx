/**
 * Lineage rails down a card's, row's or tile's sides — the Context View's port, the same drawing:
 * incoming on the left, outgoing on the right; solid for lines on the board (glowing brighter the
 * more they carry), hollow for flows only to entities off it. Each rail reads its own end's counts
 * from the board's ports, so lineage landing re-renders the rails it changed, not their cards.
 */
import { LineagePortGlyph } from '../../context-view/LineagePortGlyph'
import { usePorts } from '../state/boardPorts'

function viewOf(here: number, beyond: number, dir: 'in' | 'out') {
  if (here > 0) return { kind: 'here' as const, dir }
  if (beyond > 0) return { kind: 'beyond' as const, dir }
  return null
}
const strengthOf = (flows: number) => Math.min(1, Math.log10(1 + flows) / 3)

/** `end`: the drawn end (`endKey`): a card's id, `<rows card>#row:<row>`, `<rows card>#more`. */
export function PortRails({ end }: { end: string }) {
  const ports = usePorts(end)
  if (!ports) return null
  const left = viewOf(ports.in, ports.beyondIn, 'in')
  const right = viewOf(ports.out, ports.beyondOut, 'out')
  return (
    <>
      {left && <LineagePortGlyph side="left" view={left} strength={strengthOf(ports.in)} counts={{ in: ports.in + ports.beyondIn, out: 0 }} />}
      {right && <LineagePortGlyph side="right" view={right} strength={strengthOf(ports.out)} counts={{ in: 0, out: ports.out + ports.beyondOut }} />}
    </>
  )
}

/**
 * A card's words for a screen reader: its name, and what it is and how it stands — two hidden
 * spans its node is named and described by (toFlow's `aria-labelledby` and `aria-describedby`).
 * They follow the card's own render, so a rename or the persona reads true at once; the flows come
 * from the ports store, so lineage landing re-renders this span alone, never the card.
 */
import { descIdOf, nameIdOf } from '../a11y/ids'
import { usePorts } from '../state/boardPorts'
import { describeCard, type CardState } from './describeCard'

export function CardA11y({ id, name, ...state }: { id: string; name: string } & Omit<CardState, 'flows'>) {
  const ports = usePorts(id)
  return (
    <>
      <span id={nameIdOf(id)} hidden>{name}</span>
      <span id={descIdOf(id)} hidden>{describeCard({ ...state, flows: ports })}</span>
    </>
  )
}

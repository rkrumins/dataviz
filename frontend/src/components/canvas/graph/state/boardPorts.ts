/**
 * Each drawn end's lineage, for its ports — kept outside the node data, so lineage landing re-renders
 * the port rails whose counts changed and no card.
 */
import { createContext, useContext, useSyncExternalStore } from 'react'
import type { PortCounts } from '../model/lines'

const same = (a: PortCounts, b: PortCounts) =>
  a.in === b.in && a.out === b.out && a.beyondIn === b.beyondIn && a.beyondOut === b.beyondOut

export class BoardPorts {
  private ports: ReadonlyMap<string, PortCounts> = new Map()
  private readonly listeners = new Set<() => void>()

  subscribe = (listener: () => void) => {
    this.listeners.add(listener)
    return () => { this.listeners.delete(listener) }
  }
  get = (key: string): PortCounts | undefined => this.ports.get(key)

  /** The board's ports now (`portCounts`, by `endKey`). An end whose counts did not change keeps
   *  the same object, so its rails do not re-render. */
  set(next: ReadonlyMap<string, PortCounts>) {
    const merged = new Map<string, PortCounts>()
    for (const [key, p] of next) {
      const known = this.ports.get(key)
      merged.set(key, known && same(known, p) ? known : p)
    }
    this.ports = merged
    for (const l of this.listeners) l()
  }
}

export const BoardPortsContext = createContext<BoardPorts | null>(null)

const NO_PORTS = new BoardPorts()

/** The lineage meeting one drawn end (`endKey`). */
export function usePorts(key: string): PortCounts | undefined {
  const ports = useContext(BoardPortsContext) ?? NO_PORTS
  return useSyncExternalStore(ports.subscribe, () => ports.get(key), () => undefined)
}

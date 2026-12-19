/**
 * Which lineage orders each container's children.
 *
 * A container's children are ordered by the lineage between them — sources first — but lineage
 * lands after the children do, and keeps shifting as the reader opens things elsewhere (a closed
 * card's roll-ups hand over to its children's). So a container follows its lineage only until the
 * board's lineage has settled after its children changed, once — then that order holds until its
 * children change again. Late or shifting lineage never reshuffles a board the reader is reading.
 */
import type { SiblingEdge } from './order'

interface Entry { kids: string; edges: readonly SiblingEdge[]; frozen: boolean }

export class OrderMemory {
  private readonly entries = new Map<string, Entry>()

  /** The lineage to order `container`'s children by: `live` while the lineage is unsettled
   *  since its children changed, then the lineage it settled on. */
  edgesFor(container: string, kids: readonly string[], live: readonly SiblingEdge[], settled: boolean): readonly SiblingEdge[] {
    const key = kids.join('\u0000')
    const known = this.entries.get(container)
    if (known && known.kids === key && known.frozen) return known.edges
    this.entries.set(container, { kids: key, edges: live, frozen: settled })
    return live
  }

  /** Order these containers (or every one) by their lineage as it is now (Tidy up). */
  forget(containers?: readonly string[]): void {
    if (!containers) this.entries.clear()
    else for (const c of containers) this.entries.delete(c)
  }
}

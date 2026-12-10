/**
 * Element ids made from an entity's (or a tile's) id, fit for an id list (`aria-labelledby`,
 * `aria-describedby`): URNs hold spaces and colons, which an id list would split or a selector
 * misread. Each character outside [A-Za-z0-9_-] is written as its code between dots, so no two
 * ids ever meet.
 */
const escapeId = (id: string) => id.replace(/[^A-Za-z0-9_-]/g, (c) => `.${c.charCodeAt(0).toString(16)}.`)

/** The element that names it: a card's hidden name, a tile's button. */
export const nameIdOf = (id: string) => `gx-a-n-${escapeId(id)}`
/** The hidden sentence that describes a card. */
export const descIdOf = (id: string) => `gx-a-d-${escapeId(id)}`

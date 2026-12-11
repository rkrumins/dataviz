/**
 * What a card says about an entity beyond its name and type — only what the entity carries. Pure.
 *
 * An entity's tags (`classifications`) and its owner (`properties.owner`, a person's id or a free
 * name) make its facts line; a column's data type is `properties.dataType` (the seeds) or
 * `properties.data_type` (the ontology's field). Every value is free-form, so anything that is not
 * a non-empty string is ignored.
 */

/** The ids PersonChip can name (`ui/ValueView.tsx`): a user or a service account. */
const PERSON_ID = /^(usr|svc)_[A-Za-z0-9_-]{2,}$/

/** Tags a card names before "+N". */
const TAGS_SHOWN = 2

export interface CardFacts {
  /** The tags it names, at most TAGS_SHOWN. */
  tags: string[]
  /** Tags it carries beyond those. */
  more: number
  /** Its owner: a person's id (`person`), or a name as given. */
  owner: { id: string; person: boolean } | null
}

type Data = Record<string, unknown> | undefined

const text = (v: unknown): string | null => (typeof v === 'string' && v.trim() ? v.trim() : null)

function propertiesOf(data: Data): Record<string, unknown> | null {
  const p = data?.properties
  return p && typeof p === 'object' ? (p as Record<string, unknown>) : null
}

function tagsOf(data: Data): string[] {
  const raw = Array.isArray(data?.classifications) ? data.classifications : []
  return [...new Set(raw.map(text).filter((t): t is string => t !== null))]
}

/** The entity's facts line, or null when it carries none. */
export function cardFacts(data: Data): CardFacts | null {
  const tags = tagsOf(data)
  const owner = text(propertiesOf(data)?.owner)
  if (tags.length === 0 && !owner) return null
  return {
    tags: tags.slice(0, TAGS_SHOWN),
    more: Math.max(0, tags.length - TAGS_SHOWN),
    owner: owner ? { id: owner, person: PERSON_ID.test(owner) } : null,
  }
}

/** A column's data type as its source names it (`decimal(15,2)`), or null. */
export function columnType(data: Data): string | null {
  const p = propertiesOf(data)
  return p ? text(p.dataType) ?? text(p.data_type) : null
}

/** Whether a column holds personal data: it says so, or carries a `pii` tag. */
export function isPersonalData(data: Data): boolean {
  return propertiesOf(data)?.isPii === true || tagsOf(data).some((t) => t.toLowerCase() === 'pii')
}

export type DataTypeFamily = 'text' | 'number' | 'boolean' | 'datetime' | 'binary' | 'nested' | 'other'

const FAMILIES: [DataTypeFamily, RegExp][] = [
  // First: an array of timestamps is nested, not a timestamp.
  ['nested', /^(array|struct|map|record|row|object|variant|json|jsonb|list|union|tuple|nested|super)\b|[<[]/],
  ['boolean', /^(bool|boolean|bit)\b/],
  ['datetime', /date|time|interval|year/],
  ['number', /^(tinyint|smallint|mediumint|bigint|hugeint|int|integer|int\d+|uint\d+|serial|bigserial|smallserial|decimal|dec|numeric|number|float|float\d+|double|real|money|smallmoney|long|short)\b/],
  ['binary', /^(binary|varbinary|bytes|bytea|blob|tinyblob|mediumblob|longblob|raw|bfile)\b/],
  ['text', /^(varchar|varchar2|nvarchar|nvarchar2|char|nchar|character|text|tinytext|mediumtext|longtext|ntext|citext|string|str|clob|nclob|uuid|guid|enum)\b/],
]

/** Which kind of value a data type holds, from its name as any source writes it. */
export function dataTypeFamily(raw: string | null | undefined): DataTypeFamily {
  const t = raw?.trim().toLowerCase()
  if (!t) return 'other'
  return FAMILIES.find(([, re]) => re.test(t))?.[0] ?? 'other'
}

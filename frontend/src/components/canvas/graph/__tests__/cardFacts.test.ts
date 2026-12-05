import { describe, expect, it } from 'vitest'
import { cardFacts, columnType, dataTypeFamily, isPersonalData } from '../nodes/cardFacts'

describe('dataTypeFamily', () => {
  it.each([
    ['varchar(255)', 'text'],
    ['STRING', 'text'],
    ['uuid', 'text'],
    ['decimal(15,2)', 'number'],
    ['bigint', 'number'],
    ['int64', 'number'],
    ['double precision', 'number'],
    ['bool', 'boolean'],
    ['boolean', 'boolean'],
    ['timestamp_ntz', 'datetime'],
    ['date', 'datetime'],
    ['bytes', 'binary'],
    ['varbinary(16)', 'binary'],
    ['array<int>', 'nested'],
    ['array<timestamp>', 'nested'],
    ['struct<a:int,b:string>', 'nested'],
    ['variant', 'nested'],
    ['geography', 'other'],
    ['', 'other'],
  ] as const)('%s → %s', (raw, family) => {
    expect(dataTypeFamily(raw)).toBe(family)
  })

  it('is other for a column that names no type', () => {
    expect(dataTypeFamily(null)).toBe('other')
    expect(dataTypeFamily(undefined)).toBe('other')
  })
})

describe('columnType', () => {
  it('reads the seeds’ dataType, then the ontology’s data_type', () => {
    expect(columnType({ properties: { dataType: 'bigint' } })).toBe('bigint')
    expect(columnType({ properties: { data_type: 'text' } })).toBe('text')
    expect(columnType({ properties: { dataType: 'int', data_type: 'text' } })).toBe('int')
  })

  it('ignores what is not a type name', () => {
    expect(columnType({ properties: { dataType: 42 } })).toBeNull()
    expect(columnType({ properties: { dataType: '  ' } })).toBeNull()
    expect(columnType({})).toBeNull()
    expect(columnType(undefined)).toBeNull()
  })
})

describe('isPersonalData', () => {
  it('holds when the column says so, or carries a pii tag', () => {
    expect(isPersonalData({ properties: { isPii: true } })).toBe(true)
    expect(isPersonalData({ classifications: ['PII'] })).toBe(true)
    expect(isPersonalData({ properties: { isPii: 'yes' } })).toBe(false)
    expect(isPersonalData({})).toBe(false)
  })
})

describe('cardFacts', () => {
  it('is null for an entity that carries no facts', () => {
    expect(cardFacts({ label: 'orders' })).toBeNull()
    expect(cardFacts(undefined)).toBeNull()
  })

  it('names two tags and counts the rest', () => {
    expect(cardFacts({ classifications: ['pii', 'gold', 'finance', 'pii'] })).toEqual({ tags: ['pii', 'gold'], more: 1, owner: null })
  })

  it('tells a person from a name', () => {
    expect(cardFacts({ properties: { owner: 'usr_ada' } })?.owner).toEqual({ id: 'usr_ada', person: true })
    expect(cardFacts({ properties: { owner: 'data-platform' } })?.owner).toEqual({ id: 'data-platform', person: false })
  })

  it('ignores free-form values that are not strings', () => {
    expect(cardFacts({ classifications: [1, null, ' ', 'gold'], properties: { owner: { name: 'x' } } })).toEqual({ tags: ['gold'], more: 0, owner: null })
    expect(cardFacts({ classifications: 'pii' })).toBeNull()
  })
})

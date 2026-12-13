/**
 * RelationshipEnds — the From/To card shows each end's ID, with a copy button, to a reader who
 * wants IDs: the Technical view with Show entity IDs on. The Business view never does.
 */
import { render, screen } from '@testing-library/react'
import { afterEach, describe, expect, it } from 'vitest'
import { usePersonaStore } from '@/store/persona'
import { usePreferencesStore } from '@/store/preferences'
import { RelationshipEnds } from '../RelationshipEnds'

const card = () => render(
  <RelationshipEnds edgeType="FEEDS"
    from={{ name: 'Orders', type: 'Table', id: 'urn:li:dataset:orders' }}
    to={{ name: 'Revenue', type: 'Table', id: 'urn:li:dataset:revenue' }} />,
)

// The test setup starts every test in the Technical view; the switch is put back here.
afterEach(() => usePreferencesStore.setState({ showCanvasEntityIds: true }))

describe('a relationship’s ends, for each reader', () => {
  it('shows both ends’ IDs, each with a copy button, in the Technical view', () => {
    usePersonaStore.setState({ mode: 'technical' })
    card()
    expect(screen.getByText('urn:li:dataset:orders')).toBeInTheDocument()
    expect(screen.getByText('urn:li:dataset:revenue')).toBeInTheDocument()
    expect(screen.getAllByRole('button', { name: 'Copy ID' })).toHaveLength(2)
  })

  it('shows names alone in the Business view', () => {
    usePersonaStore.setState({ mode: 'business' })
    card()
    expect(screen.getByText('Orders')).toBeInTheDocument()
    expect(screen.queryByText('urn:li:dataset:orders')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Copy ID' })).toBeNull()
  })

  it('shows names alone in the Technical view with Show entity IDs off', () => {
    usePersonaStore.setState({ mode: 'technical' })
    usePreferencesStore.setState({ showCanvasEntityIds: false })
    card()
    expect(screen.queryByText('urn:li:dataset:orders')).toBeNull()
  })
})

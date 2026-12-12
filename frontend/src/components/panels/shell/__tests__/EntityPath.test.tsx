import { describe, expect, it } from 'vitest'
import { fireEvent, render, screen } from '@testing-library/react'

import { EntityPath } from '../EntityPath'
import type { AncestorRef } from '@/types/search'

const a = (urn: string, displayName = urn): AncestorRef => ({ urn, displayName, entityType: 'x' })

describe('EntityPath — where an entity sits', () => {
  it('says it is still finding out while the path is unknown, never a wrong path', () => {
    render(<EntityPath path={undefined} />)
    expect(screen.getByTitle('Finding where it sits')).toHaveTextContent('…')
  })

  it('says nothing for a top-level entity, unless asked to name it', () => {
    const { container, rerender } = render(<EntityPath path={[]} />)
    expect(container).toBeEmptyDOMElement()
    rerender(<EntityPath path={[]} topLevel="Top level" />)
    expect(container).toHaveTextContent('Top level')
  })

  it('names its containers, top first', () => {
    render(<EntityPath path={[a('p', 'Platform'), a('d', 'Sales DB')]} />)
    expect(screen.getByTestId('entity-path')).toHaveTextContent('Platform › Sales DB')
  })

  it('shortens a deep path to its top and the two above the entity — the whole path in its tip', async () => {
    render(<EntityPath path={[a('p', 'Platform'), a('d', 'DB'), a('s', 'Schema'), a('f', 'Folder')]} />)
    const el = screen.getByTestId('entity-path')
    expect(el).toHaveTextContent('Platform › … › Schema › Folder')
    fireEvent.mouseEnter(el.firstElementChild!)
    const tip = await screen.findByRole('tooltip')
    expect(tip).toHaveTextContent('Sits in')
    expect(tip).toHaveTextContent(/Platform.*DB.*Schema.*Folder/)
  })

  it('takes the containers by name alone, as a change list sends them', () => {
    render(<EntityPath path={['Platform', 'Sales DB']} />)
    expect(screen.getByTestId('entity-path')).toHaveTextContent('Platform › Sales DB')
  })

  it('says nothing of where an entity sits that is not in the graph now', () => {
    const { container } = render(<EntityPath path={null} topLevel="Top level" />)
    expect(container).toBeEmptyDOMElement()
  })
})

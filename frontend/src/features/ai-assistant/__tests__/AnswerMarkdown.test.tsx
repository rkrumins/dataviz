/**
 * An answer's words are written by a model that read the graph, and the graph's text is written
 * by whoever loaded it: an answer never loads an image on its own.
 */
import { render, screen } from '@testing-library/react'
import { MemoryRouter } from 'react-router-dom'
import { describe, expect, it } from 'vitest'

import { AnswerMarkdown } from '../components/AnswerMarkdown'

function show(text: string) {
    return render(
        <MemoryRouter>
            <AnswerMarkdown text={text} cited={new Set()} anchorPrefix="t" />
        </MemoryRouter>,
    )
}

describe('AnswerMarkdown', () => {
    it('shows an image as a link to open, and loads nothing', () => {
        const { container } = show('Here it is ![revenue chart](https://example.com/c.png?d=secret)')
        expect(container.querySelector('img')).toBeNull()
        const link = screen.getByRole('link', { name: 'Image: revenue chart' })
        expect(link.getAttribute('href')).toBe('https://example.com/c.png?d=secret')
    })

    it('says an image without an address is an image', () => {
        const { container } = show('![]()')
        expect(container.querySelector('img')).toBeNull()
        expect(screen.getByText('Image')).toBeTruthy()
    })
})

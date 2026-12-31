// Tests for the Artwork component, which draws a title's picture or its fallback art.
import { describe, expect, it } from 'vitest';
import { fireEvent, render } from '@testing-library/react';

import { Artwork } from '@/components/common/Artwork';
import type { Content } from '@/types';

function makeContent(overrides: Partial<Content> = {}): Content {
  return {
    id: 'c1',
    title: 'Die Hard',
    description: '',
    genre: 'Action',
    poster: 'https://img.test/poster.jpg',
    backdrop: 'https://img.test/backdrop.jpg',
    duration: 132,
    releaseDate: '1988-07-15',
    rating: 8.2,
    matchPercentage: 82,
    type: 'movie',
    ...overrides,
  } as Content;
}

describe('Artwork', () => {
  it('shows the title’s own poster for the poster variant', () => {
    const { container } = render(<Artwork content={makeContent()} />);
    expect(container.querySelector('img')).toHaveAttribute('src', 'https://img.test/poster.jpg');
    expect(container.querySelector('svg')).toBeNull();
  });

  it('shows the backdrop for the backdrop variant', () => {
    const { container } = render(<Artwork content={makeContent()} variant="backdrop" />);
    expect(container.querySelector('img')).toHaveAttribute('src', 'https://img.test/backdrop.jpg');
  });

  it('draws generated artwork when the title has no image', () => {
    const { container } = render(<Artwork content={makeContent({ poster: '' })} />);
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('svg')).not.toBeNull();
  });

  it('falls back to generated artwork when the image fails to load', () => {
    const { container } = render(<Artwork content={makeContent()} />);
    fireEvent.error(container.querySelector('img') as HTMLImageElement);
    expect(container.querySelector('img')).toBeNull();
    expect(container.querySelector('svg')).not.toBeNull();
  });

  it('tries a new image after an earlier one failed', () => {
    const { container, rerender } = render(<Artwork content={makeContent()} />);
    fireEvent.error(container.querySelector('img') as HTMLImageElement);
    rerender(<Artwork content={makeContent({ poster: 'https://img.test/other.jpg' })} />);
    expect(container.querySelector('img')).toHaveAttribute('src', 'https://img.test/other.jpg');
  });

  it('generates the same fallback every time for the same title', () => {
    const a = render(<Artwork content={makeContent({ poster: '' })} />).container.innerHTML;
    const b = render(<Artwork content={makeContent({ poster: '' })} />).container.innerHTML;
    expect(a).toBe(b);
  });
});

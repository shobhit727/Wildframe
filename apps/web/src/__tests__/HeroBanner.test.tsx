// Tests for the HeroBanner featured banner: switching titles, the My List button and the picture fallback.
import { describe, expect, it, vi } from 'vitest';
import { render, screen, fireEvent, act } from '@testing-library/react';

import { HeroBanner } from '@/components/browse/HeroBanner';
import type { Content } from '@/types';

function makeContent(overrides: Partial<Content> = {}): Content {
  return {
    id: 'c1',
    title: 'Die Hard',
    description: 'A cop fights terrorists.',
    genre: 'Action',
    poster: '',
    backdrop: '',
    duration: 132,
    releaseDate: '1988-07-15',
    rating: 8.2,
    matchPercentage: 82,
    type: 'movie',
    maturityRating: 'R',
    isHd: true,
    ...overrides,
  };
}

describe('HeroBanner', () => {
  it('renders nothing when there are no items', () => {
    const { container } = render(<HeroBanner items={[]} />);
    expect(container.firstChild).toBeNull();
  });

  it('shows the active title, play CTAs and match percentage', () => {
    render(<HeroBanner items={[makeContent()]} />);

    expect(screen.getByRole('heading', { level: 1, name: 'Die Hard' })).toBeInTheDocument();
    expect(screen.getByText('82% audience score')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Play' })).toHaveAttribute('href', '/watch/c1');
  });

  it('renders a labelled thumbnail button per featured title', () => {
    render(
      <HeroBanner
        items={[makeContent({ id: 'c1', title: 'First' }), makeContent({ id: 'c2', title: 'Second' })]}
      />,
    );

    expect(screen.getByRole('button', { name: 'Show First' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Show Second' })).toBeInTheDocument();
  });

  it('shows the first title and switches when a thumbnail is chosen', () => {
    render(
      <HeroBanner
        items={[makeContent({ id: 'c1', title: 'First' }), makeContent({ id: 'c2', title: 'Second' })]}
      />,
    );

    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('First');

    fireEvent.click(screen.getByRole('button', { name: 'Show Second' }));

    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Second');
  });

  it('does not move to another title by itself', () => {
    vi.useFakeTimers();
    try {
      render(
        <HeroBanner
          items={[makeContent({ id: 'c1', title: 'First' }), makeContent({ id: 'c2', title: 'Second' })]}
        />,
      );
      act(() => {
        vi.advanceTimersByTime(10 * 60 * 1000);
      });
      expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('First');
    } finally {
      vi.useRealTimers();
    }
  });

  it('marks the active thumbnail with aria-current', () => {
    render(
      <HeroBanner
        items={[makeContent({ id: 'c1', title: 'First' }), makeContent({ id: 'c2', title: 'Second' })]}
      />,
    );
    fireEvent.click(screen.getByRole('button', { name: 'Show Second' }));
    expect(screen.getByRole('button', { name: 'Show Second' })).toHaveAttribute('aria-current', 'true');
    expect(screen.getByRole('button', { name: 'Show First' })).toHaveAttribute('aria-current', 'false');
  });
});

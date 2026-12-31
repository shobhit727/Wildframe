// Tests for the 404 page: its message and its links back into the site.
import { describe, expect, it } from 'vitest';
import { render, screen } from '@testing-library/react';

import NotFound from '@/app/not-found';

describe('NotFound (404)', () => {
  it('tells the visitor the page does not exist', () => {
    render(<NotFound />);

    expect(
      screen.getByRole('heading', { level: 1, name: 'There’s nothing at this address' }),
    ).toBeInTheDocument();
  });

  it('offers a single recovery link back into the catalogue', () => {
    render(<NotFound />);

    const recovery = screen.getByRole('link', { name: 'Browse titles' });
    expect(recovery).toHaveAttribute('href', '/browse');
    // The only other link is the logo back to the landing page.
    expect(screen.getAllByRole('link')).toHaveLength(2);
  });

  it('does not render a dead-end dead button', () => {
    render(<NotFound />);

    // A 404 that offers no action leaves the visitor stuck; the page must be
    // navigable without a reload.
    expect(screen.queryByRole('button')).toBeNull();
  });
});

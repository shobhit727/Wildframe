// Tests for the checkout return pages (payment succeeded, or payment cancelled).
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { screen } from '@testing-library/react';

import CheckoutSuccessPage from '@/app/billing/success/page';
import CheckoutCancelledPage from '@/app/billing/cancel/page';
import { EmptyState } from '@/components/common/EmptyState';
import { renderWithQuery, makeUser } from '@/__tests__/app-helpers';
import { useAuthStore } from '@/stores/auth';

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), refresh: vi.fn() }),
  usePathname: () => '/billing/success',
  useSearchParams: () => new URLSearchParams(),
}));

describe('checkout return pages', () => {
  beforeEach(() => {
    useAuthStore.setState({ user: makeUser(), token: 'tok', isAuthenticated: true, isLoading: false });
  });

  it('thanks a viewer who paid, says the plan changes on confirmation, and links to plans', () => {
    renderWithQuery(<CheckoutSuccessPage />);

    expect(screen.getByRole('heading', { level: 1, name: 'Thanks for paying' })).toBeInTheDocument();
    expect(screen.getByText(/as soon as the payment is confirmed/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'See your plan' })).toHaveAttribute('href', '/billing');
  });

  it('tells a viewer who backed out that nothing was charged', () => {
    renderWithQuery(<CheckoutCancelledPage />);

    expect(screen.getByRole('heading', { level: 1, name: 'You left before paying' })).toBeInTheDocument();
    expect(screen.getByText(/Nothing was charged/)).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'Back to plans' })).toHaveAttribute('href', '/billing');
  });
});

describe('EmptyState level', () => {
  it('is an h3 by default and an h1 when it is the whole page', () => {
    const { rerender } = renderWithQuery(<EmptyState title="Quiet">Nothing here.</EmptyState>);
    expect(screen.getByRole('heading', { level: 3, name: 'Quiet' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { level: 1 })).toBeNull();

    rerender(<EmptyState title="Quiet" level={1}>Nothing here.</EmptyState>);
    expect(screen.getByRole('heading', { level: 1, name: 'Quiet' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { level: 3 })).toBeNull();
  });
});

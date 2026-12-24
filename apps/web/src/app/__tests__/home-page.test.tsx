import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

import HomePage from '@/app/page';
import { apiClient } from '@/api/client';
import { PLANS } from '@/constants/plans';

// Free on: the states the pages had before. The paid-only state is set per test.
const offer = vi.hoisted(() => ({ free: true }));
vi.mock('@/constants/freePlan', () => ({ freePlanOffered: () => offer.free }));


vi.mock('@/api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/client')>();
  return { ...actual, apiClient: { ...actual.apiClient, getContentList: vi.fn() } };
});

function renderHome() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={client}>
      <HomePage />
    </QueryClientProvider>,
  );
}

beforeEach(() => {
  vi.mocked(apiClient.getContentList).mockReset().mockResolvedValue([]);
});

describe('HomePage (/)', () => {
  it('renders the hero heading and its primary call to action', () => {
    renderHome();

    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent(/cartoons/i);
    expect(screen.getByRole('link', { name: 'Start watching free' })).toHaveAttribute('href', '/signup');
  });

  it('exposes sign-in and sign-up entry points in the top navigation', () => {
    renderHome();

    const nav = screen.getByRole('navigation', { name: 'Account' });
    expect(nav.querySelector('a[href="/login"]')).toHaveTextContent('Sign in');
    expect(nav.querySelector('a[href="/signup"]')).toHaveTextContent('Create account');
  });

  it('lists exactly the plans the services offer, with their prices', () => {
    renderHome();

    expect(PLANS.map((p) => p.id)).toEqual(['avod', 'svod']);
    for (const plan of PLANS) {
      const heading = screen.getByRole('heading', { level: 3, name: plan.name });
      expect(heading.parentElement).toHaveTextContent(plan.price);
    }
    expect(screen.queryByText(/pay per title/i)).toBeNull();
  });

  it('offers account creation and sign-in again at the foot of the page', () => {
    renderHome();

    const create = screen.getAllByRole('link', { name: 'Create account' });
    expect(create.length).toBeGreaterThanOrEqual(2);
    for (const link of create) expect(link).toHaveAttribute('href', '/signup');
    for (const link of screen.getAllByRole('link', { name: 'Sign in' })) {
      expect(link).toHaveAttribute('href', '/login');
    }
  });

  it('tells viewers who makes the titles without inviting anyone to publish', () => {
    renderHome();

    expect(screen.getByRole('heading', { name: 'Made by studios, theirs to keep' })).toBeInTheDocument();
    expect(screen.queryByText(/your art|our check|become a creator|upload/i)).toBeNull();
  });

  it('does not carry the removed FAQ disclosures', () => {
    const { container } = renderHome();
    expect(container.querySelectorAll('details')).toHaveLength(0);
  });

  it('asks the catalogue for published titles only', async () => {
    renderHome();
    await waitFor(() => expect(apiClient.getContentList).toHaveBeenCalled());
    expect(apiClient.getContentList).toHaveBeenCalledWith(
      expect.objectContaining({ status: 'published' }),
    );
  });
});

describe('HomePage with no free plan', () => {
  beforeEach(() => void (offer.free = false));
  afterEach(() => void (offer.free = true));

  it('offers Premium alone and promises nothing free', () => {
    const { container } = renderHome();

    expect(screen.getByRole('link', { name: 'Get started' })).toHaveAttribute('href', '/signup');
    expect(screen.getByRole('heading', { level: 3, name: 'Premium' })).toBeInTheDocument();
    expect(screen.queryByRole('heading', { level: 3, name: 'Free' })).toBeNull();
    expect(container.textContent).not.toMatch(/free|watch the ads|with ads/i);
  });
});

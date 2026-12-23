import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';

import BillingPage from '@/app/billing/page';
import { useAuthStore } from '@/stores/auth';
import { renderWithQuery, makeUser } from '@/__tests__/app-helpers';
import { toast } from 'sonner';
import type { Subscription } from '@/types';

const { apiClient } = vi.hoisted(() => ({
  apiClient: {
    getSubscription: vi.fn(),
    subscribe: vi.fn(),
    cancelSubscription: vi.fn(),
  },
}));

vi.mock('@/api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/client')>();
  return { ...actual, apiClient };
});

const push = vi.fn();

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push, replace: vi.fn(), refresh: vi.fn() }),
  usePathname: () => '/billing',
  useSearchParams: () => new URLSearchParams(),
}));

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() },
}));

function subscription(overrides: Partial<Subscription> = {}): Subscription {
  return {
    id: 'sub-1',
    tier: 'svod',
    is_active: true,
    monthly_price: '7.99',
    ...overrides,
  };
}

function planCard(name: string): HTMLElement {
  const heading = Array.from(document.querySelectorAll('h2')).find(
    (h) => (h.textContent ?? '').trim() === name,
  );
  if (!heading) throw new Error(`plan "${name}" not found`);
  return heading.closest('li') as HTMLElement;
}

function planButton(name: string): HTMLButtonElement {
  const button = planCard(name).querySelector('button');
  if (!button) throw new Error(`plan "${name}" has no button`);
  return button;
}

function findCurrentPlanLine(): Promise<HTMLElement> {
  return screen.findByText(
    (_content, node) => node?.tagName === 'P' && (node.textContent ?? '').includes('You are on the'),
  );
}

async function waitForSubscription(): Promise<void> {
  await waitFor(() =>
    expect(
      Array.from(document.querySelectorAll('button')).some((b) => b.textContent === 'Current plan'),
    ).toBe(true),
  );
}

const assign = vi.fn();
const realLocation = window.location;

beforeEach(() => {
  push.mockReset();
  assign.mockReset();
  vi.mocked(toast.success).mockReset();
  vi.mocked(toast.error).mockReset();
  Object.defineProperty(window, 'location', {
    configurable: true,
    value: { ...realLocation, assign },
  });
  for (const fn of Object.values(apiClient)) fn.mockReset();

  apiClient.getSubscription.mockResolvedValue(subscription());
  apiClient.subscribe.mockResolvedValue({});
  apiClient.cancelSubscription.mockResolvedValue({});

  useAuthStore.setState({
    user: makeUser(),
    token: 'tok',
    isAuthenticated: true,
    isLoading: false,
  });
});

afterEach(() => {
  Object.defineProperty(window, 'location', { configurable: true, value: realLocation });
});

describe('BillingPage (/billing)', () => {
  it('redirects a signed-out visitor away from the plans', async () => {
    useAuthStore.setState({ user: null, token: null, isAuthenticated: false });

    renderWithQuery(<BillingPage />);

    await waitFor(() => expect(push).toHaveBeenCalledWith('/login'));
    expect(apiClient.getSubscription).not.toHaveBeenCalled();
  });

  it('offers exactly the two plans the services support, with their prices', async () => {
    renderWithQuery(<BillingPage />);

    expect(await screen.findByRole('heading', { name: 'Choose your plan' })).toBeInTheDocument();
    expect(planCard('Free')).toHaveTextContent('$0');
    expect(planCard('Premium')).toHaveTextContent('$7.99');
    expect(planCard('Premium')).toHaveTextContent('a month');
    expect(document.querySelectorAll('ul > li')).toHaveLength(2);
    expect(screen.queryByText(/pay.per.(view|title)/i)).toBeNull();
  });

  it('does not advertise features the product does not have', async () => {
    renderWithQuery(<BillingPage />);
    await screen.findByRole('heading', { name: 'Choose your plan' });

    expect(screen.queryByText('Most popular')).toBeNull();
    expect(screen.queryByText(/download offline/i)).toBeNull();
  });

  describe('current subscription', () => {
    it('states the active plan by its name', async () => {
      renderWithQuery(<BillingPage />);

      expect(await findCurrentPlanLine()).toHaveTextContent('You are on the Premium plan.');
    });

    it('disables the button for the plan already held', async () => {
      renderWithQuery(<BillingPage />);
      await waitForSubscription();

      expect(planButton('Premium')).toBeDisabled();
      expect(planButton('Premium')).toHaveTextContent('Current plan');
    });

    it('leaves the other plan actionable', async () => {
      renderWithQuery(<BillingPage />);
      await waitForSubscription();

      expect(planButton('Free')).toBeEnabled();
    });

    it('ignores a click on the disabled current-plan button', async () => {
      renderWithQuery(<BillingPage />);
      await waitForSubscription();

      fireEvent.click(planButton('Premium'));

      expect(apiClient.subscribe).not.toHaveBeenCalled();
    });

    it('falls back to a neutral prompt when there is no subscription', async () => {
      apiClient.getSubscription.mockRejectedValue({ response: { status: 404 } });

      renderWithQuery(<BillingPage />);

      expect(await screen.findByText('Pick the plan that fits how you watch.')).toBeInTheDocument();
      expect(screen.queryByText(/You are on the/)).toBeNull();
      expect(screen.queryByRole('button', { name: /cancel subscription/i })).toBeNull();
    });

    it('hides the cancellation panel on the free plan', async () => {
      apiClient.getSubscription.mockResolvedValue(subscription({ tier: 'avod' }));

      renderWithQuery(<BillingPage />);
      await waitForSubscription();

      expect(screen.queryByRole('button', { name: /cancel subscription/i })).toBeNull();
      expect(planButton('Free')).toBeDisabled();
    });
  });

  describe('plan changes', () => {
    it('switches to the free plan and confirms it', async () => {
      renderWithQuery(<BillingPage />);
      await waitForSubscription();

      fireEvent.click(planButton('Free'));

      await waitFor(() => expect(apiClient.subscribe).toHaveBeenCalledWith('u-1', 'avod'));
      await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Your plan is now Free'));
      expect(assign).not.toHaveBeenCalled();
    });

    it('sends the browser to checkout when payment is required, with no success toast', async () => {
      apiClient.getSubscription.mockResolvedValue(subscription({ tier: 'avod' }));
      apiClient.subscribe.mockResolvedValue({
        status: 'checkout_required',
        checkout_url: 'https://pay.example/checkout/abc',
      });

      renderWithQuery(<BillingPage />);
      await waitForSubscription();

      fireEvent.click(planButton('Premium'));

      await waitFor(() => expect(apiClient.subscribe).toHaveBeenCalledWith('u-1', 'svod'));
      await waitFor(() => expect(assign).toHaveBeenCalledWith('https://pay.example/checkout/abc'));
      expect(toast.success).not.toHaveBeenCalled();
    });

    it('reports an error when checkout is required but no URL came back', async () => {
      apiClient.getSubscription.mockResolvedValue(subscription({ tier: 'avod' }));
      apiClient.subscribe.mockResolvedValue({ status: 'checkout_required' });

      renderWithQuery(<BillingPage />);
      await waitForSubscription();
      fireEvent.click(planButton('Premium'));

      await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Could not open the payment page'));
      expect(assign).not.toHaveBeenCalled();
      expect(toast.success).not.toHaveBeenCalled();
    });

    it('reports a failed plan change without losing the current plan', async () => {
      apiClient.subscribe.mockRejectedValue(new Error('stripe 402'));

      renderWithQuery(<BillingPage />);
      await waitForSubscription();

      fireEvent.click(planButton('Free'));

      await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Could not update your plan'));
      expect(await findCurrentPlanLine()).toHaveTextContent('You are on the Premium plan.');
      expect(planButton('Premium')).toHaveTextContent('Current plan');
      expect(planButton('Free')).toBeEnabled();
    });

    it('cancels a paid subscription', async () => {
      renderWithQuery(<BillingPage />);
      await waitForSubscription();

      fireEvent.click(screen.getByRole('button', { name: 'Cancel subscription' }));

      await waitFor(() => expect(apiClient.cancelSubscription).toHaveBeenCalledWith('u-1'));
      await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Subscription cancelled'));
    });

    it('says cancellation is immediate, because billing-service cancels immediately', async () => {
      renderWithQuery(<BillingPage />);
      await waitForSubscription();

      expect(screen.getByText(/move to the free plan as soon as you cancel/i)).toBeInTheDocument();
      expect(screen.queryByText(/until the end of the current period/i)).toBeNull();
    });

    it('keeps the plans usable when the cancellation fails', async () => {
      apiClient.cancelSubscription.mockRejectedValue(new Error('billing 500'));

      renderWithQuery(<BillingPage />);
      await waitForSubscription();

      fireEvent.click(screen.getByRole('button', { name: 'Cancel subscription' }));

      await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Could not cancel the subscription'));
      expect(screen.getByRole('button', { name: 'Cancel subscription' })).toBeEnabled();
      expect(await findCurrentPlanLine()).toHaveTextContent('You are on the Premium plan.');
    });
  });
});

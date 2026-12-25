import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, screen, waitFor } from '@testing-library/react';

import BillingPage from '@/app/billing/page';
import { useAuthStore } from '@/stores/auth';
import { renderWithQuery, makeUser } from '@/__tests__/app-helpers';
import { toast } from 'sonner';
import type { Subscription } from '@/types';

// Free on: the states the pages had before. The paid-only state is set per test.
const offer = vi.hoisted(() => ({ free: true }));
vi.mock('@/constants/freePlan', () => ({ freePlanOffered: () => offer.free }));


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
  vi.mocked(toast.info).mockReset();
  Object.defineProperty(window, 'location', {
    configurable: true,
    value: { ...realLocation, assign },
  });
  for (const fn of Object.values(apiClient)) fn.mockReset();

  apiClient.getSubscription.mockResolvedValue(subscription());
  apiClient.subscribe.mockResolvedValue({});
  apiClient.cancelSubscription.mockResolvedValue({ status: 'cancelled', tier: 'avod' });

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

    it('says so when the current plan could not be loaded', async () => {
      apiClient.getSubscription.mockRejectedValue({ response: { status: 500 } });

      renderWithQuery(<BillingPage />);

      expect(await screen.findByRole('alert')).toHaveTextContent('couldn’t load your current plan');
    });

    it('falls back to a neutral prompt when there is no subscription', async () => {
      apiClient.getSubscription.mockRejectedValue({ response: { status: 404 } });

      renderWithQuery(<BillingPage />);

      expect(await screen.findByText('Pick the plan that fits how you watch.')).toBeInTheDocument();
      expect(screen.queryByText(/You are on the/)).toBeNull();
      expect(screen.queryByRole('alert')).toBeNull();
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
      apiClient.subscribe.mockResolvedValue({ status: 'subscribed', tier: 'avod' });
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

  describe('cancellation at the end of the paid period', () => {
    const ENDS = '2033-05-18T12:00:00Z';
    const PENDING_TEXT = 'Premium until May 18, 2033. You won’t be charged again.';
    const pending = () => subscription({ cancel_at_period_end: true, access_ends_at: ENDS });
    const fails = (status: number) => Object.assign(new Error('billing'), { response: { status } });

    async function open(sub: Subscription) {
      apiClient.getSubscription.mockResolvedValue(sub);
      renderWithQuery(<BillingPage />);
      await waitForSubscription();
    }

    it('says until when Premium lasts and offers to keep it', async () => {
      await open(pending());

      expect(screen.getByRole('status')).toHaveTextContent(PENDING_TEXT);
      expect(screen.getByRole('button', { name: 'Keep Premium' })).toBeEnabled();
      expect(screen.queryByRole('button', { name: 'Cancel subscription' })).toBeNull();
      expect(planButton('Free')).toBeDisabled();
    });

    it('does not promise an immediate switch when the service reports the new fields', async () => {
      await open(subscription({ cancel_at_period_end: false, access_ends_at: null }));

      expect(screen.getByText(/keep Premium until the end of the period/i)).toBeInTheDocument();
      expect(screen.queryByText(/as soon as you cancel/i)).toBeNull();
    });

    it('confirms a pending cancellation with its end date', async () => {
      apiClient.cancelSubscription.mockResolvedValue({
        status: 'cancellation_pending',
        tier: 'svod',
        cancel_at_period_end: true,
        access_ends_at: ENDS,
      });
      await open(subscription({ cancel_at_period_end: false }));

      fireEvent.click(screen.getByRole('button', { name: 'Cancel subscription' }));

      await waitFor(() => expect(toast.success).toHaveBeenCalledWith(PENDING_TEXT));
    });

    it('says there was nothing to cancel', async () => {
      apiClient.cancelSubscription.mockResolvedValue({ status: 'not_subscribed', tier: 'avod' });
      await open(subscription());

      fireEvent.click(screen.getByRole('button', { name: 'Cancel subscription' }));

      await waitFor(() =>
        expect(toast.info).toHaveBeenCalledWith('You have no paid subscription to cancel.'),
      );
      expect(toast.success).not.toHaveBeenCalled();
    });

    it.each(['Cancel subscription', 'Choose Free'])(
      'says plainly after a 502 from "%s" that nothing was cancelled',
      async (name) => {
        apiClient.cancelSubscription.mockRejectedValue(fails(502));
        apiClient.subscribe.mockRejectedValue(fails(502));
        await open(subscription());

        fireEvent.click(screen.getByRole('button', { name }));

        expect(await screen.findByRole('alert')).toHaveTextContent(
          'Your plan was NOT cancelled and you are still being charged for Premium.',
        );
        expect(toast.success).not.toHaveBeenCalled();
      },
    );

    it('keeps Premium without going to checkout', async () => {
      apiClient.subscribe.mockResolvedValue({ status: 'resumed', tier: 'svod' });
      await open(pending());

      fireEvent.click(screen.getByRole('button', { name: 'Keep Premium' }));

      await waitFor(() => expect(apiClient.subscribe).toHaveBeenCalledWith('u-1', 'svod'));
      await waitFor(() =>
        expect(toast.success).toHaveBeenCalledWith('You’re keeping Premium. It renews as before.'),
      );
      expect(assign).not.toHaveBeenCalled();
    });

    it('says the plan still ends when resuming fails', async () => {
      apiClient.subscribe.mockRejectedValue(fails(502));
      await open(pending());

      fireEvent.click(screen.getByRole('button', { name: 'Keep Premium' }));

      expect(await screen.findByRole('alert')).toHaveTextContent(
        'Premium was not resumed. It still ends on May 18, 2033.',
      );
    });

    it('explains a 409 instead of starting a second payment', async () => {
      apiClient.subscribe.mockRejectedValue(fails(409));
      await open(subscription({ tier: 'avod' }));

      fireEvent.click(planButton('Premium'));

      await waitFor(() =>
        expect(toast.info).toHaveBeenCalledWith(
          'You already have Premium. No second payment was started.',
        ),
      );
      expect(assign).not.toHaveBeenCalled();
    });
  });
});

describe('BillingPage with no free plan', () => {
  const none = () => subscription({ tier: 'avod', monthly_price: '0' });
  const premium = () => screen.getByRole('button', { name: /choose premium|opening payment/i });

  beforeEach(() => {
    offer.free = false;
    apiClient.getSubscription.mockResolvedValue(none());
    apiClient.subscribe.mockResolvedValue({ status: 'checkout_required', checkout_url: 'https://pay.example/s' });
  });
  afterEach(() => void (offer.free = true));

  it('says there is no plan yet and offers Premium alone', async () => {
    renderWithQuery(<BillingPage />);

    expect(await screen.findByText('You don’t have a plan yet.')).toBeInTheDocument();
    expect(planButton('Premium')).toBeEnabled();
    expect(screen.queryByRole('heading', { name: 'Free' })).toBeNull();
    expect(document.body.textContent).not.toMatch(/free/i);
  });

  it('keeps Choose Premium disabled while the plan is loading', async () => {
    apiClient.getSubscription.mockReturnValue(new Promise(() => {}));

    renderWithQuery(<BillingPage />);

    expect(await screen.findByRole('button', { name: 'Choose Premium' })).toBeDisabled();
  });

  it('keeps Choose Premium disabled when the plan could not be loaded', async () => {
    apiClient.getSubscription.mockRejectedValue({ response: { status: 500 } });

    renderWithQuery(<BillingPage />);

    expect(await screen.findByRole('alert')).toHaveTextContent('couldn’t load your current plan');
    expect(premium()).toBeDisabled();
    fireEvent.click(premium());
    expect(apiClient.subscribe).not.toHaveBeenCalled();
  });

  it('sends one request for a double click and stays disabled while leaving for checkout', async () => {
    renderWithQuery(<BillingPage />);
    await screen.findByText('You don’t have a plan yet.');

    const button = premium();
    act(() => {
      button.click();
      button.click();
    });
    await waitFor(() => expect(assign).toHaveBeenCalledWith('https://pay.example/s'));
    fireEvent.click(premium());

    expect(apiClient.subscribe).toHaveBeenCalledTimes(1);
    expect(premium()).toBeDisabled();
  });

  it('enables the button again when checkout could not be started', async () => {
    apiClient.subscribe.mockRejectedValue({ response: { status: 502 } });
    renderWithQuery(<BillingPage />);
    await screen.findByText('You don’t have a plan yet.');

    fireEvent.click(premium());

    await waitFor(() => expect(toast.error).toHaveBeenCalled());
    await waitFor(() => expect(premium()).toBeEnabled());
  });

  it('claims no cancellation that the answer does not state', async () => {
    apiClient.getSubscription.mockResolvedValue(subscription());
    apiClient.cancelSubscription.mockResolvedValue({ status: 'something_else' } as never);
    renderWithQuery(<BillingPage />);
    await screen.findByText(/You are on the/);

    fireEvent.click(screen.getByRole('button', { name: /cancel subscription/i }));

    await waitFor(() => expect(toast.info).toHaveBeenCalled());
    expect(toast.success).not.toHaveBeenCalled();
    expect(document.body.textContent).not.toMatch(/free plan|as soon as you cancel/i);
  });
});

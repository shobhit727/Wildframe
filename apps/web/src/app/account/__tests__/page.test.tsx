import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';

import { toast } from 'sonner';
import AccountPage from '@/app/account/page';
import { useAuthStore } from '@/stores/auth';
import { renderWithQuery, makeUser } from '@/__tests__/app-helpers';
import type { Subscription, UserDevice, UserPreferences, UserProfile } from '@/types';

// Free on: the states the pages had before. The paid-only state is set per test.
const offer = vi.hoisted(() => ({ free: true }));
vi.mock('@/constants/freePlan', () => ({ freePlanOffered: () => offer.free }));


const { apiClient } = vi.hoisted(() => ({
  apiClient: {
    getProfile: vi.fn(),
    getSubscription: vi.fn(),
    getDevices: vi.fn(),
    getPreferences: vi.fn(),
    updateProfile: vi.fn(),
    updatePreferences: vi.fn(),
    removeDevice: vi.fn(),
  },
}));

vi.mock('@/api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/client')>();
  return { ...actual, apiClient };
});

const push = vi.fn();

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push, replace: vi.fn(), refresh: vi.fn() }),
  usePathname: () => '/account',
  useSearchParams: () => new URLSearchParams(),
}));

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() },
}));

const PROFILE = {
  id: 'p-1',
  user_id: 'u-1',
  country: 'GB',
  language: 'en',
  profile_completeness: 80,
  created_at: '2024-01-15T00:00:00Z',
  bio: 'Math and machine learning.',
  phone_number: '+44 20 7946 0958',
} satisfies Partial<UserProfile> as UserProfile;

function tab(name: RegExp | string) {
  return screen.getByRole('tab', { name });
}

/**
 * Activate a Radix tab the way a mouse user does. The Tabs trigger wires
 * onMouseDown / onFocus / onKeyDown and has no onClick handler, so a bare
 * `fireEvent.click` is silently ignored.
 */
function openTab(name: RegExp | string) {
  const trigger = tab(name);
  fireEvent.mouseDown(trigger, { button: 0, ctrlKey: false });
  fireEvent.focus(trigger);
  expect(trigger).toHaveAttribute('aria-selected', 'true');
}

beforeEach(() => {
  push.mockReset();
  for (const fn of Object.values(apiClient)) fn.mockReset();

  apiClient.getProfile.mockResolvedValue(PROFILE);
  apiClient.getSubscription.mockResolvedValue({
    id: 'sub-1',
    tier: 'svod',
    is_active: true,
    monthly_price: '7.99',
  } satisfies Subscription);
  apiClient.getDevices.mockResolvedValue([] as UserDevice[]);
  apiClient.getPreferences.mockResolvedValue({ autoplay_next_episode: true } as UserPreferences);
  apiClient.removeDevice.mockResolvedValue(undefined);
  vi.mocked(toast.success).mockReset();
  vi.mocked(toast.error).mockReset();
  apiClient.updateProfile.mockResolvedValue(PROFILE);
  apiClient.updatePreferences.mockResolvedValue({} as UserPreferences);

  useAuthStore.setState({
    user: makeUser(),
    token: 'tok',
    isAuthenticated: true,
    isLoading: false,
  });
});

describe('AccountPage (/account)', () => {
  describe('authentication', () => {
    it('redirects a signed-out visitor and issues no account requests', async () => {
      useAuthStore.setState({ user: null, token: null, isAuthenticated: false });

      renderWithQuery(<AccountPage />);

      expect(await screen.findByText('Loading...')).toBeInTheDocument();
      expect(push).toHaveBeenCalledWith('/login');
      expect(apiClient.getProfile).not.toHaveBeenCalled();
      expect(apiClient.getSubscription).not.toHaveBeenCalled();
    });

    it('waits on the profile skeleton while the user object is still unknown', async () => {
      // Session is restored but /me has not answered yet: rendering the signed
      // out shell here would flash a signed-out header before flipping.
      useAuthStore.setState({ user: null, token: 'tok', isAuthenticated: true });

      renderWithQuery(<AccountPage />);

      expect(screen.queryByRole('heading', { name: 'Account' })).toBeNull();
      expect(apiClient.getProfile).not.toHaveBeenCalled();
    });
  });

  describe('profile tab', () => {
    it('shows the account heading, name and verified email', async () => {
      renderWithQuery(<AccountPage />);

      expect(await screen.findByRole('heading', { name: 'Account' })).toBeInTheDocument();
      expect(screen.getByText('Ada Lovelace')).toBeInTheDocument();
      expect(screen.getByText('ada@wildframe.test')).toBeInTheDocument();
      expect(screen.getByText('Email verified')).toBeInTheDocument();
    });

    it('omits the verified badge for an unverified account', async () => {
      useAuthStore.setState({ user: makeUser({ emailVerified: false }) });

      renderWithQuery(<AccountPage />);

      await screen.findByRole('heading', { name: 'Account' });
      expect(screen.queryByText('Email verified')).toBeNull();
    });

    it('falls back to initials when the profile has no avatar', async () => {
      renderWithQuery(<AccountPage />);

      await screen.findByRole('heading', { name: 'Account' });
      expect(screen.getByText('AL')).toBeInTheDocument();
      expect(screen.queryByRole('img')).toBeNull();
    });

    it('renders the profile facts the service returned', async () => {
      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });

      await waitFor(() => expect(screen.getByText('GB')).toBeInTheDocument());
      expect(screen.getByText('English')).toBeInTheDocument();
      expect(screen.getByText('+44 20 7946 0958')).toBeInTheDocument();
      expect(screen.getByText('Math and machine learning.')).toBeInTheDocument();
      expect(screen.getByText(/January 2024/)).toBeInTheDocument();
    });

    it('says "Not added" for profile facts that have not loaded', async () => {
      apiClient.getProfile.mockRejectedValue(new Error('users 500'));

      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });

      await waitFor(() => expect(screen.getAllByText('Not added').length).toBeGreaterThan(0));
      expect(screen.queryByText('GB')).toBeNull();
    });

    it('replaces the Edit action with Cancel and Save while editing', async () => {
      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });

      await waitFor(() => expect(screen.getByText('GB')).toBeInTheDocument());
      fireEvent.click(screen.getByRole('button', { name: 'Edit' }));

      expect(screen.getByRole('button', { name: 'Save' })).toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Cancel' })).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: 'Edit' })).toBeNull();
    });

    it('returns to read-only mode when the edit is cancelled', async () => {
      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });

      await waitFor(() => expect(screen.getByText('GB')).toBeInTheDocument());
      fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
      fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));

      expect(screen.getByRole('button', { name: 'Edit' })).toBeInTheDocument();
      expect(apiClient.updateProfile).not.toHaveBeenCalled();
    });

    it('restores the saved values when an edit is cancelled', async () => {
      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });
      await waitFor(() => expect(screen.getByText('GB')).toBeInTheDocument());

      fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
      fireEvent.change(screen.getByRole('textbox', { name: 'Bio' }), { target: { value: 'Typed then abandoned' } });
      fireEvent.click(screen.getByRole('button', { name: 'Cancel' }));
      fireEvent.click(screen.getByRole('button', { name: 'Edit' }));

      expect(screen.getByRole('textbox', { name: 'Bio' })).toHaveValue('Math and machine learning.');
    });

    it('hydrates the editable fields from the loaded profile', async () => {
      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });
      await waitFor(() => expect(screen.getByText('GB')).toBeInTheDocument());

      fireEvent.click(screen.getByRole('button', { name: 'Edit' }));

      expect(screen.getByRole('textbox', { name: 'Bio' })).toHaveValue('Math and machine learning.');
      expect(screen.getByRole('textbox', { name: 'Phone number' })).toHaveValue('+44 20 7946 0958');
      expect(screen.getByRole('textbox', { name: 'Country' })).toHaveValue('GB');
    });

    it('submits only the profile field that was explicitly changed', async () => {
      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });
      await waitFor(() => expect(screen.getByText('GB')).toBeInTheDocument());

      fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
      fireEvent.change(screen.getByRole('textbox', { name: 'Bio' }), {
        target: { value: 'Updated bio' },
      });
      fireEvent.click(screen.getByRole('button', { name: 'Save' }));

      await waitFor(() =>
        expect(apiClient.updateProfile).toHaveBeenCalledWith('u-1', {
          bio: 'Updated bio',
        }),
      );
      expect(apiClient.updateProfile).toHaveBeenCalledTimes(1);
    });

    it('blocks a no-op Save without making an update request', async () => {
      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });
      await waitFor(() => expect(screen.getByText('GB')).toBeInTheDocument());

      fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
      fireEvent.click(screen.getByRole('button', { name: 'Save' }));

      expect(apiClient.updateProfile).not.toHaveBeenCalled();
      expect(screen.getByRole('button', { name: 'Save' })).toBeInTheDocument();
    });

    it('disables profile editing when the profile lookup fails', async () => {
      apiClient.getProfile.mockRejectedValue(new Error('users 500'));

      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });
      await waitFor(() => expect(screen.getAllByText('Not added').length).toBeGreaterThan(0));

      expect(screen.getByRole('button', { name: 'Edit' })).toBeDisabled();
      expect(apiClient.updateProfile).not.toHaveBeenCalled();
    });

    it('reports a failed profile save and stays in edit mode', async () => {
      apiClient.updateProfile.mockRejectedValue(new Error('validation 422'));

      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });
      await waitFor(() => expect(screen.getByText('GB')).toBeInTheDocument());

      fireEvent.click(screen.getByRole('button', { name: 'Edit' }));
      fireEvent.change(screen.getByRole('textbox', { name: 'Bio' }), {
        target: { value: 'Rejected update' },
      });
      fireEvent.click(screen.getByRole('button', { name: 'Save' }));

      // Losing the edit form on a rejected save would discard the user's work
      // with no way back.
      await waitFor(() => expect(apiClient.updateProfile).toHaveBeenCalled());
      expect(screen.getByRole('button', { name: 'Save' })).toBeInTheDocument();
    });
  });

  describe('subscription tab', () => {
    it('links onward to billing for a plan change', async () => {
      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });
      openTab('Subscription');

      expect(await screen.findByRole('link', { name: /change plan/i })).toHaveAttribute(
        'href',
        '/billing',
      );
    });

    it('shows the plan name, status and what the plan does', async () => {
      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });

      openTab('Subscription');

      expect(await screen.findByRole('heading', { name: 'Premium' })).toBeInTheDocument();
      expect(screen.getByText('active')).toBeInTheDocument();
      expect(screen.getByText(/Watch without ads/)).toBeInTheDocument();
    });

    it('shows a monthly price for a paid plan', async () => {
      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });
      openTab('Subscription');

      expect(await screen.findByText(/\$7\.99/)).toHaveTextContent('$7.99 a month');
    });

    it('shows the free price with no monthly suffix for the free plan', async () => {
      apiClient.getSubscription.mockResolvedValue({
        id: 'sub-2',
        tier: 'avod',
        is_active: true,
      } satisfies Subscription);

      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });
      openTab('Subscription');

      expect(await screen.findByRole('heading', { name: 'Free' })).toBeInTheDocument();
      expect(screen.getByText('$0')).toBeInTheDocument();
      expect(screen.queryByText(/a month/)).toBeNull();
    });

    it('marks a lapsed subscription inactive from is_active', async () => {
      apiClient.getSubscription.mockResolvedValue({
        id: 'sub-3',
        tier: 'svod',
        is_active: false,
        monthly_price: '7.99',
      } satisfies Subscription);

      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });
      openTab('Subscription');

      expect(await screen.findByText('inactive')).toBeInTheDocument();
      expect(screen.queryByText('active')).toBeNull();
    });

    it('states plainly when there is no subscription', async () => {
      // billing-service 404s for a user who has never subscribed, so the query
      // errors and leaves the panel without data.
      apiClient.getSubscription.mockRejectedValue({ response: { status: 404 } });

      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });
      openTab('Subscription');

      expect(await screen.findByText('No active subscription')).toBeInTheDocument();
    });

    it('says until when a cancelled Premium plan lasts', async () => {
      apiClient.getSubscription.mockResolvedValue({
        id: 'sub-4',
        tier: 'svod',
        is_active: true,
        cancel_at_period_end: true,
        access_ends_at: '2033-05-18T12:00:00Z',
      } satisfies Subscription);

      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });
      openTab('Subscription');

      expect(
        await screen.findByText('Premium until May 18, 2033. You won’t be charged again.'),
      ).toBeInTheDocument();
    });

    it('does not claim there is no subscription when the lookup failed', async () => {
      apiClient.getSubscription.mockRejectedValue({ response: { status: 500 } });

      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });
      openTab('Subscription');

      expect(await screen.findByRole('alert')).toHaveTextContent('couldn’t load your subscription');
      expect(screen.queryByText('No active subscription')).toBeNull();
    });

    it('does not crash on an unrecognised tier', async () => {
      apiClient.getSubscription.mockResolvedValue({
        id: 'sub-4',
        tier: 'premium-plus',
        is_active: true,
      } as unknown as Subscription);

      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });
      openTab('Subscription');

      expect(await screen.findByText('active')).toBeInTheDocument();
    });
  });

  describe('preferences tab', () => {
    const toggle = () => screen.findByRole('switch', { name: 'Toggle Autoplay next episode' });

    it('offers only the autoplay-next-episode preference', async () => {
      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });
      openTab('Preferences');

      await toggle();
      expect(screen.getAllByRole('switch')).toHaveLength(1);
      expect(screen.queryByText(/mature content|email notifications/i)).toBeNull();
    });

    it('turns the preference off when it is on, and confirms once', async () => {
      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });
      openTab('Preferences');

      const sw = await toggle();
      await waitFor(() => expect(sw).toHaveAttribute('aria-checked', 'true'));
      fireEvent.click(sw);

      await waitFor(() =>
        expect(apiClient.updatePreferences).toHaveBeenCalledWith('u-1', { autoplay_next_episode: false }),
      );
      await waitFor(() => expect(toast.success).toHaveBeenCalledTimes(1));
      expect(toast.success).toHaveBeenCalledWith('Autoplay next episode turned off');
    });

    it('turns the preference on when it is off', async () => {
      apiClient.getPreferences.mockResolvedValue({} as UserPreferences);

      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });
      openTab('Preferences');

      const sw = await toggle();
      await waitFor(() => expect(sw).toBeEnabled());
      expect(sw).toHaveAttribute('aria-checked', 'false');
      fireEvent.click(sw);

      await waitFor(() =>
        expect(apiClient.updatePreferences).toHaveBeenCalledWith('u-1', { autoplay_next_episode: true }),
      );
    });

    it('reports a failed save with no success toast and leaves the toggle as it was', async () => {
      apiClient.getPreferences.mockResolvedValue({} as UserPreferences);
      apiClient.updatePreferences.mockRejectedValue(new Error('users 422'));

      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });
      openTab('Preferences');

      const sw = await toggle();
      await waitFor(() => expect(sw).toBeEnabled());
      fireEvent.click(sw);

      await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Failed to update preference'));
      expect(toast.success).not.toHaveBeenCalled();
      expect(sw).toHaveAttribute('aria-checked', 'false');
    });
  });

  describe('devices tab', () => {
    const DEVICE = {
      id: 'd-1',
      device_id: 'dev-1',
      device_name: 'Ada’s Laptop',
      device_type: 'web',
      is_active: true,
      is_trusted: true,
    } as UserDevice;

    it('explains the empty state', async () => {
      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });
      openTab('Devices');

      expect(await screen.findByText(/No devices are registered to this account/)).toBeInTheDocument();
    });

    it('lists a device with its name and trust state', async () => {
      apiClient.getDevices.mockResolvedValue([DEVICE]);

      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });
      openTab('Devices');

      expect(await screen.findByText('Ada’s Laptop')).toBeInTheDocument();
      expect(screen.getByText('Active')).toBeInTheDocument();
      expect(screen.getByText('Trusted')).toBeInTheDocument();
    });

    it('falls back to the device type, shown once, when the device has no name', async () => {
      apiClient.getDevices.mockResolvedValue([
        { id: 'd-2', device_id: 'dev-2', device_name: '', device_type: 'tv' } as UserDevice,
      ]);

      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });
      openTab('Devices');

      expect(await screen.findByText('tv')).toBeInTheDocument();
      expect(screen.getAllByText('tv')).toHaveLength(1);
    });

    it('offers removal for every device, active or not', async () => {
      apiClient.getDevices.mockResolvedValue([
        DEVICE,
        { id: 'd-3', device_id: 'dev-3', device_name: 'Old Phone', device_type: 'mobile', is_active: false } as UserDevice,
      ]);

      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });
      openTab('Devices');

      expect(await screen.findByRole('button', { name: 'Remove Ada’s Laptop' })).toBeInTheDocument();
      expect(screen.getByRole('button', { name: 'Remove Old Phone' })).toBeInTheDocument();
    });

    it('calls the delete endpoint with the device record id, then refreshes the list', async () => {
      apiClient.getDevices.mockResolvedValueOnce([DEVICE]).mockResolvedValue([]);

      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });
      openTab('Devices');

      fireEvent.click(await screen.findByRole('button', { name: 'Remove Ada’s Laptop' }));

      await waitFor(() => expect(apiClient.removeDevice).toHaveBeenCalledWith('d-1'));
      await waitFor(() => expect(toast.success).toHaveBeenCalledWith('Device removed'));
      await waitFor(() => expect(screen.queryByText('Ada’s Laptop')).toBeNull());
    });

    it('keeps the device row and reports the error when removal fails', async () => {
      apiClient.getDevices.mockResolvedValue([DEVICE]);
      apiClient.removeDevice.mockRejectedValue(new Error('users 500'));

      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });
      openTab('Devices');

      fireEvent.click(await screen.findByRole('button', { name: 'Remove Ada’s Laptop' }));

      await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Could not remove the device'));
      expect(toast.success).not.toHaveBeenCalled();
      expect(screen.getByText('Ada’s Laptop')).toBeInTheDocument();
    });

    it('says the devices could not be loaded, not that there are none', async () => {
      apiClient.getDevices.mockRejectedValue(new Error('users 503'));

      renderWithQuery(<AccountPage />);
      await screen.findByRole('heading', { name: 'Account' });
      openTab('Devices');

      expect(await screen.findByText('We couldn’t load your devices.')).toBeInTheDocument();
      expect(screen.queryByText(/No devices are registered/)).toBeNull();
    });

  });
});

describe('AccountPage with no free plan', () => {
  beforeEach(() => void (offer.free = false));
  afterEach(() => void (offer.free = true));

  it('says there is no plan yet and links to the plans', async () => {
    apiClient.getSubscription.mockResolvedValue({ id: '', tier: 'avod', is_active: true } satisfies Subscription);
    renderWithQuery(<AccountPage />);
    await screen.findByRole('tab', { name: 'Subscription' });
    openTab('Subscription');

    expect(await screen.findByText('You don’t have a plan yet.')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'See plans' })).toHaveAttribute('href', '/billing');
    expect(screen.queryByText('Free')).toBeNull();
  });
});

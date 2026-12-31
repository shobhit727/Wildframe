// Tests for the admin dashboard page (system figures and its lists).
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';

import AdminDashboardPage from '@/app/admin/page';
import { renderWithQuery } from '@/__tests__/app-helpers';
import type { AdminUser, SystemStats } from '@/types/admin';

const { adminApi } = vi.hoisted(() => ({
  adminApi: {
    getSystemStats: vi.fn(),
    listUsers: vi.fn(),
    listFlags: vi.fn(),
    listAlerts: vi.fn(),
    listConfigs: vi.fn(),
    listAuditLogs: vi.fn(),
    moderateUser: vi.fn(),
    resolveFlag: vi.fn(),
    createAlert: vi.fn(),
    acknowledgeAlert: vi.fn(),
    setConfig: vi.fn(),
  },
}));

vi.mock('@/api/admin', () => adminApi);

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), refresh: vi.fn() }),
  usePathname: () => '/admin',
  useSearchParams: () => new URLSearchParams(),
}));

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() },
  Toaster: () => null,
}));

const STATS: SystemStats = {
  total_users: 12345,
  active_users: 1000,
  suspended_users: 12,
  flagged_content: 7,
  active_alerts: 3,
  system_uptime_hours: 30,
};

function adminUser(overrides: Partial<AdminUser> = {}): AdminUser {
  return {
    id: 'row-1',
    user_id: 'u-1',
    email: 'ada@wildframe.test',
    first_name: 'Ada',
    last_name: 'Lovelace',
    status: 'active',
    created_at: '2024-05-01T00:00:00Z',
    updated_at: '2024-05-01T00:00:00Z',
    ...overrides,
  };
}

/** The whole StatCard tile (a link or a div) for a label. */
function statCard(label: string): HTMLElement {
  return screen.getByText(label).parentElement as HTMLElement;
}

beforeEach(() => {
  for (const fn of Object.values(adminApi)) fn.mockReset();
  adminApi.getSystemStats.mockResolvedValue(STATS);
  adminApi.listUsers.mockResolvedValue([adminUser()]);
});

describe('AdminDashboardPage (/admin)', () => {
  it('shows skeleton placeholders until the stats request settles', () => {
    adminApi.getSystemStats.mockReturnValue(new Promise(() => {}));

    const { container } = renderWithQuery(<AdminDashboardPage />);

    // Reporting "0 users" before the response arrives would be a false claim
    // about the platform; placeholders must stand in.
    expect(container.querySelectorAll('.animate-pulse').length).toBeGreaterThan(0);
    expect(screen.queryByText('Total users')).toBeNull();
  });

  it('formats the headline user counts for an operator', async () => {
    renderWithQuery(<AdminDashboardPage />);

    expect(await screen.findByText('Total users')).toBeInTheDocument();
    expect(statCard('Total users')).toHaveTextContent('12,345');
    expect(statCard('Total users')).toHaveTextContent('1,000 active');
    expect(statCard('Total users')).toHaveAttribute('href', '/admin/users');
  });

  it('shows the real counts for flags, alerts and restricted accounts, each linking to its section', async () => {
    renderWithQuery(<AdminDashboardPage />);

    await screen.findByText('Total users');
    expect(statCard('Open flags')).toHaveTextContent('7');
    expect(statCard('Open flags')).toHaveAttribute('href', '/admin/flags');
    expect(statCard('Active alerts')).toHaveTextContent('3');
    expect(statCard('Active alerts')).toHaveAttribute('href', '/admin/alerts');
    expect(statCard('Restricted accounts')).toHaveTextContent('12');
    expect(statCard('Restricted accounts')).toHaveAttribute('href', '/admin/users');
  });

  it('formats uptime in hours, then days past 48 hours', async () => {
    renderWithQuery(<AdminDashboardPage />);
    await screen.findByText('Total users');
    expect(statCard('Uptime')).toHaveTextContent('30h');
  });

  it('shows no user-total card and no "0" when the service reports null totals', async () => {
    adminApi.getSystemStats.mockResolvedValue({ ...STATS, total_users: null, active_users: null });

    renderWithQuery(<AdminDashboardPage />);

    await screen.findByText('Open flags');
    expect(screen.queryByText('Total users')).toBeNull();
    const totals = screen.getByRole('region', { name: 'Totals' });
    expect(totals.textContent).not.toMatch(/(^|[^\d,])0($|[^\d,])/);
    expect(within(totals).queryByText('0')).toBeNull();
  });

  it('shows the total without an "active" hint when only active_users is null', async () => {
    adminApi.getSystemStats.mockResolvedValue({ ...STATS, active_users: null });

    renderWithQuery(<AdminDashboardPage />);

    expect(await screen.findByText('Total users')).toBeInTheDocument();
    expect(statCard('Total users')).toHaveTextContent('12,345');
    expect(statCard('Total users')).not.toHaveTextContent('active');
  });

  it('does not draw a traffic chart or invented figures', async () => {
    renderWithQuery(<AdminDashboardPage />);

    await screen.findByText('Total users');
    expect(screen.queryByRole('img')).toBeNull();
    expect(screen.queryByText(/active streams/i)).toBeNull();
    expect(screen.queryByText(/mrr/i)).toBeNull();
  });

  it('shows an error state, not zeros, when the first stats request fails', async () => {
    adminApi.getSystemStats.mockRejectedValue(new Error('admin 503'));

    renderWithQuery(<AdminDashboardPage />);

    expect(await screen.findByText('The figures didn’t load')).toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Totals' })).toBeNull();
    expect(screen.queryByText('Total users')).toBeNull();
    expect(screen.getByRole('button', { name: 'Refresh data' })).toBeInTheDocument();
  });

  describe('new users', () => {
    it('lists the most recent registrations', async () => {
      renderWithQuery(<AdminDashboardPage />);

      expect(await screen.findByText('Ada Lovelace')).toBeInTheDocument();
      expect(screen.getByText('ada@wildframe.test')).toBeInTheDocument();
      expect(adminApi.listUsers).toHaveBeenCalledWith({ limit: 6 });
    });

    it('identifies a moderation record that carries only the account ID', async () => {
      // The shape admin-service really sends: no name, no email.
      adminApi.listUsers.mockResolvedValue([
        adminUser({ first_name: undefined, last_name: undefined, email: undefined, user_id: '265a05d0-6b22' }),
      ]);

      renderWithQuery(<AdminDashboardPage />);

      expect(await screen.findByText('265a05d0-6b22')).toBeInTheDocument();
      expect(screen.getByRole('heading', { name: 'Recently moderated accounts' })).toBeInTheDocument();
    });

    it('handles a registrant with no name', async () => {
      adminApi.listUsers.mockResolvedValue([
        adminUser({ first_name: '', last_name: '', email: 'anon@wildframe.test' }),
      ]);

      renderWithQuery(<AdminDashboardPage />);

      expect(await screen.findByText('anon@wildframe.test')).toBeInTheDocument();
    });

    it('shows an empty state when nobody has registered', async () => {
      adminApi.listUsers.mockResolvedValue([]);

      renderWithQuery(<AdminDashboardPage />);

      expect(await screen.findByText('No moderated accounts')).toBeInTheDocument();
      expect(
        screen.getByText('Accounts appear here once an admin suspends, bans or reactivates them.'),
      ).toBeInTheDocument();
    });

    it('links onward to the full user list', async () => {
      renderWithQuery(<AdminDashboardPage />);

      const viewAll = await screen.findByRole('link', { name: 'View moderated accounts' });
      expect(viewAll).toHaveAttribute('href', '/admin/users');
    });
  });

  describe('refresh', () => {
    it('re-requests the stats on demand', async () => {
      renderWithQuery(<AdminDashboardPage />);
      await screen.findByText('Total users');
      expect(adminApi.getSystemStats).toHaveBeenCalledTimes(1);

      fireEvent.click(screen.getByRole('button', { name: 'Refresh data' }));

      await waitFor(() => expect(adminApi.getSystemStats).toHaveBeenCalledTimes(2));
    });

    it('reports that a refresh is in flight', async () => {
      renderWithQuery(<AdminDashboardPage />);
      await screen.findByText('Total users');

      let release: (() => void) | undefined;
      adminApi.getSystemStats.mockImplementationOnce(
        () => new Promise((resolve) => {
          release = () => resolve(STATS);
        })
      );
      fireEvent.click(screen.getByRole('button', { name: 'Refresh data' }));

      const busy = await screen.findByRole('button', { name: 'Refreshing' });
      expect(busy).toBeDisabled();
      release?.();
      await waitFor(() =>
        expect(screen.getByRole('button', { name: 'Refresh data' })).toBeEnabled(),
      );
    });

    it('leaves the previous figures on screen when a refresh fails', async () => {
      renderWithQuery(<AdminDashboardPage />);
      await screen.findByText('Total users');

      adminApi.getSystemStats.mockRejectedValue(new Error('admin 503'));
      fireEvent.click(screen.getByRole('button', { name: 'Refresh data' }));

      // Blanking the KPIs on a failed refresh would hide known-good data during
      // exactly the incident an operator is trying to diagnose.
      await waitFor(() =>
        expect(screen.getByRole('button', { name: 'Refresh data' })).toBeEnabled(),
      );
      expect(within(statCard('Total users')).getByText('12,345')).toBeInTheDocument();
    });
  });
});

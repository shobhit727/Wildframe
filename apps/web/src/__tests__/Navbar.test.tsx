// Tests for the Navbar: signed-in links, the search box, the profile menu and the signed-out buttons.
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';

import { Navbar } from '@/components/layout/Navbar';
import { useAuthStore } from '@/stores/auth';

const push = vi.fn();
const logout = vi.fn().mockResolvedValue(undefined);

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: push }),
  usePathname: () => '/browse',
}));

function authState(overrides: Record<string, unknown> = {}) {
  useAuthStore.setState({ isAuthenticated: true, logout, ...overrides });
}

beforeEach(() => {
  useAuthStore.setState({ user: null, token: null, isAuthenticated: false });
});

describe('Navbar', () => {
  it('shows sign in links when logged out', () => {
    render(<Navbar />);

    expect(screen.getByRole('link', { name: 'Sign in' })).toHaveAttribute('href', '/login');
    expect(screen.getByRole('link', { name: 'Create account' })).toHaveAttribute('href', '/signup');
  });

  it('hides search and profile menu when logged out', () => {
    render(<Navbar />);

    expect(screen.queryByLabelText('Search')).not.toBeInTheDocument();
    expect(screen.queryByLabelText('Profile menu')).not.toBeInTheDocument();
  });

  it('shows navigation links for authenticated users', () => {
    authState({ user: { firstName: 'Ada', lastName: 'Lovelace', email: 'ada@x.io' } });

    render(<Navbar />);

    expect(screen.getByRole('link', { name: 'Browse' })).toHaveAttribute('href', '/browse');
    expect(screen.getByRole('link', { name: 'My List' })).toHaveAttribute('href', '/my-list');
  });

  it('initial profile avatar shows the first letter of the first name', () => {
    authState({ user: { firstName: 'Ada', lastName: 'Lovelace', email: 'ada@x.io' } });

    render(<Navbar />);
    expect(screen.getByText('A')).toBeInTheDocument();
  });

  it('opens search and reports query changes', () => {
    const onSearchChange = vi.fn();
    authState({ user: { firstName: 'Ada', lastName: 'Lovelace', email: 'ada@x.io' } });

    render(<Navbar onSearchChange={onSearchChange} />);

    const searchToggle = screen.getByLabelText('Search');
    fireEvent.click(searchToggle);

    const input = screen.getByLabelText('Search titles, people, or genres');
    fireEvent.change(input, { target: { value: 'matrix' } });
    expect(onSearchChange).toHaveBeenCalledWith('matrix');
  });

  it('renders no search control when the page gives it nowhere to send the query', () => {
    authState({ user: { firstName: 'Ada', lastName: 'Lovelace', email: 'ada@x.io' } });

    render(<Navbar />);

    expect(screen.queryByLabelText('Search')).not.toBeInTheDocument();
  });

  it('has no notification bell', () => {
    authState({ user: { firstName: 'Ada', lastName: 'Lovelace', email: 'ada@x.io' } });

    render(<Navbar onSearchChange={vi.fn()} />);

    expect(screen.queryByLabelText('Notifications')).not.toBeInTheDocument();
  });

  it('links the logo to browse when signed in and to the landing page when signed out', () => {
    authState({ user: { firstName: 'Ada', lastName: 'Lovelace', email: 'ada@x.io' } });
    const { unmount } = render(<Navbar />);
    expect(screen.getByRole('link', { name: 'Wildframe home' })).toHaveAttribute('href', '/browse');
    unmount();

    useAuthStore.setState({ user: null, token: null, isAuthenticated: false });
    render(<Navbar />);
    expect(screen.getByRole('link', { name: 'Wildframe home' })).toHaveAttribute('href', '/');
  });

  it.each(['Escape', 'the close button'])('returns focus to the search button after %s', (how) => {
    authState({ user: { firstName: 'Ada', lastName: 'Lovelace', email: 'ada@x.io' } });
    render(<Navbar onSearchChange={vi.fn()} />);
    fireEvent.click(screen.getByLabelText('Search'));
    const input = screen.getByLabelText('Search titles, people, or genres');
    expect(input).toHaveFocus();

    if (how === 'Escape') fireEvent.keyDown(input, { key: 'Escape' });
    else fireEvent.click(screen.getByLabelText('Close search'));

    expect(screen.getByLabelText('Search')).toHaveFocus();
  });

  it('returns focus to the profile button when Escape closes its menu', async () => {
    authState({ user: { firstName: 'Ada', lastName: 'Lovelace', email: 'ada@x.io' } });
    render(<Navbar />);
    const trigger = screen.getByLabelText('Profile menu');
    trigger.focus();
    fireEvent.keyDown(trigger, { key: 'Enter' });
    fireEvent.keyDown(await screen.findByRole('menu'), { key: 'Escape' });

    await waitFor(() => expect(trigger).toHaveFocus());
    expect(screen.queryByRole('menu')).not.toBeInTheDocument();
  });
});

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

import { apiClient } from '@/api/client';
import VerifyEmailPage from '@/app/verify-email/page';
import { VerifyEmailNotice } from '@/components/layout/VerifyEmailNotice';
import { useAuthStore } from '@/stores/auth';

const user = { id: '1', email: 'ada@wildframe.test', firstName: '', lastName: '', role: 'user' as const };

beforeEach(() => {
  vi.restoreAllMocks();
  useAuthStore.setState({ user: null, isAuthenticated: false });
  window.history.replaceState(null, '', '/verify-email#token=secret-from-the-mail');
});

describe('verify e-mail page', () => {
  it('sends the secret once and takes it out of the address', async () => {
    const verify = vi.spyOn(apiClient, 'verifyEmail').mockResolvedValue();
    render(<VerifyEmailPage />);
    await screen.findByRole('heading', { name: 'Address confirmed' });
    expect(verify).toHaveBeenCalledTimes(1);
    expect(verify).toHaveBeenCalledWith('secret-from-the-mail');
    expect(window.location.hash).toBe('');
  });

  it('says that a used or old link no longer works', async () => {
    vi.spyOn(apiClient, 'verifyEmail').mockRejectedValue({ response: { status: 400 } });
    render(<VerifyEmailPage />);
    await screen.findByRole('heading', { name: 'This link no longer works' });
  });

  it('offers another try when the service is down', async () => {
    const verify = vi.spyOn(apiClient, 'verifyEmail').mockRejectedValueOnce({ response: { status: 503 } });
    verify.mockResolvedValue();
    render(<VerifyEmailPage />);
    fireEvent.click(await screen.findByRole('button', { name: 'Try again' }));
    await screen.findByRole('heading', { name: 'Address confirmed' });
  });
});

describe('unverified address notice', () => {
  it('shows only for an unverified address and sends the link again', async () => {
    const resend = vi.spyOn(apiClient, 'resendVerification').mockResolvedValue();
    useAuthStore.setState({ user: { ...user, emailVerified: false } });
    render(<VerifyEmailNotice />);
    fireEvent.click(screen.getByRole('button', { name: 'Send again' }));
    await waitFor(() => expect(screen.getByRole('status').textContent).toContain('on its way'));
    expect(resend).toHaveBeenCalledWith(user.email);
  });

  it('stays away once the address is confirmed', () => {
    useAuthStore.setState({ user: { ...user, emailVerified: true } });
    const { container } = render(<VerifyEmailNotice />);
    expect(container.innerHTML).toBe('');
  });
});

// Tests that the sign-in and sign-up forms move keyboard focus to the first field with an error.
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, render, screen, waitFor } from '@testing-library/react';

import LoginPage from '@/app/login/page';
import SignupPage from '@/app/signup/page';

const { auth } = vi.hoisted(() => ({
  auth: { login: vi.fn(), verifyMfa: vi.fn(), register: vi.fn(), isLoading: false },
}));

vi.mock('@/hooks', () => ({ useAuth: () => auth }));
vi.mock('next/navigation', () => ({ useRouter: () => ({ push: vi.fn() }) }));
vi.mock('sonner', () => ({ toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() } }));

const type = (label: RegExp, value: string) =>
  fireEvent.change(screen.getByLabelText(label), { target: { value } });
const press = (name: string) => fireEvent.click(screen.getByRole('button', { name }));

beforeEach(() => {
  auth.login.mockReset();
  auth.register.mockReset();
});

describe('focus goes to the first field with an error', () => {
  it('on sign-in validation', async () => {
    render(<LoginPage />);
    type(/email/i, 'ada@example.com');
    press('Sign in');
    await waitFor(() => expect(screen.getByLabelText(/password/i)).toHaveFocus());
  });

  it('on a refused sign-in', async () => {
    auth.login.mockRejectedValue(new Error('401'));
    render(<LoginPage />);
    type(/email/i, 'ada@example.com');
    type(/password/i, 'wrong-password');
    press('Sign in');
    await waitFor(() => expect(screen.getByLabelText(/password/i)).toHaveFocus());

    // Typing elsewhere afterwards must not pull focus back.
    screen.getByLabelText(/email/i).focus();
    type(/email/i, 'ada@example.org');
    expect(screen.getByLabelText(/email/i)).toHaveFocus();
  });

  it('on sign-up validation', async () => {
    render(<SignupPage />);
    type(/first name/i, 'Ada');
    press('Create account');
    await waitFor(() => expect(screen.getByLabelText(/last name/i)).toHaveFocus());
  });

  it('on a refused sign-up', async () => {
    auth.register.mockRejectedValue({ response: { status: 409 } });
    render(<SignupPage />);
    type(/first name/i, 'Ada');
    type(/last name/i, 'Lovelace');
    type(/email/i, 'ada@example.com');
    type(/^password/i, 'Long-enough-pass1');
    type(/confirm password/i, 'Long-enough-pass1');
    press('Create account');
    await waitFor(() => expect(screen.getByLabelText(/email/i)).toHaveFocus());
  });
});

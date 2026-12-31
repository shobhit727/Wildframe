// Zustand store for auth state.
import { create } from 'zustand';
import { User } from '@/types';
import { apiClient, getAccessToken } from '@/api/client';
import { queryClient } from '@/utils/queryClient';

export interface AuthStore {
  user: User | null;
  token: string | null;
  isLoading: boolean;
  isAuthenticated: boolean;
  mfaChallenge: string | null;

  login: (email: string, password: string) => Promise<'mfa' | 'ok'>;
  verifyMfa: (code: string) => Promise<void>;
  register: (email: string, password: string, firstName: string, lastName: string) => Promise<void>;
  logout: () => Promise<void>;
  setUser: (user: User | null) => void;
  setToken: (token: string | null) => void;
  hydrate: () => Promise<void>;
  refreshMe: () => Promise<void>;
}

/**
 * The one shared store for who is signed in: the user, the access token, the
 * sign-in step, and the loading flag. Pages read it through useUser and useIsAuthenticated.
 */
export const useAuthStore = create<AuthStore>((set, get) => ({
  user: null,
  token: null,
  isLoading: false,
  isAuthenticated: false,
  mfaChallenge: null,

  // Step 1 of sign-in: check email and password. If the account has two-step sign-in,
  // the server answers "mfa" and the code step (verifyMfa) comes next.
  login: async (email: string, password: string) => {
    set({ isLoading: true });
    try {
      const data = await apiClient.login(email, password);
      if ((data as { requires_mfa?: boolean }).requires_mfa) {
        const challenge = (data as { mfa_challenge: string }).mfa_challenge;
        set({ isLoading: false, mfaChallenge: challenge });
        return 'mfa';
      }
      // Step 2: tokens are already stored by the API client. Load the user, then mark as signed in.
      const tokens = data as { access_token: string };
      const user = await apiClient.getMe();
      set({
        token: tokens.access_token,
        user,
        isAuthenticated: true,
        isLoading: false,
        mfaChallenge: null,
      });
      return 'ok';
    } catch (error) {
      set({ isLoading: false });
      throw error;
    }
  },

  // Second step of sign-in, only when the server asked for a code. Uses the challenge
  // saved by login. Without a challenge it fails at once.
  verifyMfa: async (code: string) => {
    const challenge = get().mfaChallenge;
    if (!challenge) throw new Error('No MFA challenge in progress');
    set({ isLoading: true });
    try {
      const tokens = await apiClient.verifyMfaLogin(challenge, code);
      const user = await apiClient.getMe();
      set({
        token: tokens.access_token,
        user,
        isAuthenticated: true,
        isLoading: false,
        mfaChallenge: null,
      });
    } catch (error) {
      set({ isLoading: false });
      throw error;
    }
  },

  // Creates an account, then signs the new user in. Callers decide where to go next.
  register: async (email: string, password: string, firstName: string, lastName: string) => {
    set({ isLoading: true });
    try {
      const tokens = await apiClient.register(email, password, firstName, lastName);
      const user = await apiClient.getMe();
      set({
        token: tokens.access_token,
        user,
        isAuthenticated: true,
        isLoading: false,
      });
    } catch (error) {
      set({ isLoading: false });
      throw error;
    }
  },

  // Ends the session on the server first. If that fails, the error is thrown and the
  // viewer stays signed in here.
  logout: async () => {
    await apiClient.logout();
    // Drop all cached query data so the next session starts fresh.
    queryClient.clear();
    set({
      user: null,
      token: null,
      isAuthenticated: false,
      mfaChallenge: null,
    });
  },

  setUser: (user: User | null) => set({ user }),
  setToken: (token: string | null) => set({ token }),

  // Runs once when the app opens. It restores the session from the refresh cookie,
  // so a reload does not sign the viewer out.
  hydrate: async () => {
    // Mark hydration in progress so role guards (AdminGate) wait for /me
    // instead of bouncing admins before the user object loads.
    set({ isLoading: true });
    // Step 1: use the token in memory, or ask /auth-session for one. No token = signed out.
    let token = getAccessToken();
    if (!token) {
      token = await apiClient.refreshAccessToken();
      if (!token) {
        set({ user: null, token: null, isAuthenticated: false, isLoading: false });
        return;
      }
    }
    // Step 2: mark as signed in, then load the user. A failure here keeps the session;
    // the next 401 from the API decides whether it is really gone.
    set({ token, isAuthenticated: true });
    try {
      const user = await apiClient.getMe();
      set({ user, isLoading: false });
    } catch {
      // Token invalid/expired — the interceptor will handle the next 401.
      set({ isLoading: false });
    }
  },

  refreshMe: async () => {
    if (!get().isAuthenticated) return;
    try {
      const user = await apiClient.getMe();
      set({ user });
    } catch {
      // ignore
    }
  },
}));

export function useIsAuthenticated(): boolean {
  return useAuthStore((s) => s.isAuthenticated);
}

export function useUser(): User | null {
  return useAuthStore((s) => s.user);
}
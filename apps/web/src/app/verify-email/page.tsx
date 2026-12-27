'use client';

import { useCallback, useEffect, useRef, useState } from 'react';
import Link from 'next/link';
import { apiClient } from '@/api/client';
import { AuthShell } from '@/components/layout/AuthShell';
import { useAuthStore } from '@/stores/auth';

type State = 'checking' | 'confirmed' | 'invalid' | 'failed';

const TITLES: Record<State, string> = {
  checking: 'Confirming your address',
  confirmed: 'Address confirmed',
  invalid: 'This link no longer works',
  failed: 'We could not confirm it yet',
};

/** Where the link in the verification mail leads. */
export default function VerifyEmailPage() {
  const [state, setState] = useState<State>('checking');
  const token = useRef<string | null>(null);
  const refreshMe = useAuthStore((s) => s.refreshMe);

  const confirm = useCallback(async () => {
    if (!token.current) {
      setState('invalid');
      return;
    }
    setState('checking');
    try {
      await apiClient.verifyEmail(token.current);
      setState('confirmed');
      await refreshMe();
    } catch (error) {
      const status = (error as { response?: { status?: number } })?.response?.status;
      setState(status === 400 || status === 422 ? 'invalid' : 'failed');
    }
  }, [refreshMe]);

  useEffect(() => {
    // The secret follows "#", so no server or Referer sees it. Take it out of
    // the address bar and history; a second run of this effect keeps it.
    if (token.current === null) {
      token.current = new URLSearchParams(window.location.hash.slice(1)).get('token') ?? '';
      window.history.replaceState(null, '', window.location.pathname);
      void confirm();
    }
  }, [confirm]);

  return (
    <AuthShell
      title={TITLES[state]}
      footer={
        <Link href="/browse" className="py-3 font-semibold text-brand-400 underline-offset-4 hover:underline">
          Go to Wildframe
        </Link>
      }
    >
      <div role="status" className="space-y-5">
        {state === 'checking' && <p>One moment.</p>}
        {state === 'confirmed' && <p>Thank you. Your email address is confirmed.</p>}
        {state === 'invalid' && (
          <p>It was used already or is older than 24 hours. Sign in and choose “Send again” for a new one.</p>
        )}
        {state === 'failed' && (
          <>
            <p>Something went wrong on our side or with your connection. The link still works.</p>
            <button type="button" onClick={() => void confirm()} className="wf-btn wf-btn-primary w-full">
              Try again
            </button>
          </>
        )}
      </div>
    </AuthShell>
  );
}

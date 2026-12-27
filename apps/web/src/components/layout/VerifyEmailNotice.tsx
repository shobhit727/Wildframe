'use client';

import { useState } from 'react';
import { apiClient, getApiErrorMessage } from '@/api/client';
import { useUser } from '@/stores/auth';

/** Says that the address is not confirmed yet, and sends the link again. */
export function VerifyEmailNotice() {
  const user = useUser();
  const [state, setState] = useState<'idle' | 'sending' | 'sent'>('idle');
  const [error, setError] = useState('');

  if (!user || user.emailVerified !== false) return null;

  const send = async () => {
    setState('sending');
    setError('');
    try {
      await apiClient.resendVerification(user.email);
      setState('sent');
    } catch (cause) {
      setState('idle');
      setError(getApiErrorMessage(cause, 'The mail could not be sent. Please try again.'));
    }
  };

  return (
    <section aria-label="Email confirmation" className="wf-gutter pt-[84px]">
      <div className="flex flex-wrap items-center gap-x-4 gap-y-2 rounded-md bg-dark-800 px-4 py-3 text-sm">
        <p role="status">
          {state === 'sent'
            ? `A new link is on its way to ${user.email}.`
            : `Please confirm your email address. We sent a link to ${user.email}.`}
        </p>
        {state !== 'sent' && (
          <button type="button" onClick={send} disabled={state === 'sending'} className="wf-btn wf-btn-quiet">
            {state === 'sending' ? 'Sending...' : 'Send again'}
          </button>
        )}
        {error && (
          <p role="alert" className="font-medium text-red-400">
            {error}
          </p>
        )}
      </div>
    </section>
  );
}

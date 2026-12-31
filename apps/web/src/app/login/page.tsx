'use client';

/*
 * The sign-in page. It asks for an email and a password, and if the account has
 * two-step sign-in turned on, asks for a second code (an authenticator or backup code).
 * The actual login is done by the auth hook; this file only checks the form and shows errors.
 */
import { useState } from 'react';
import { useAuth } from '@/hooks';
import { useRouter } from 'next/navigation';
import Link from 'next/link';
import { toast } from 'sonner';
import { REGEX } from '@/constants';
import { getApiErrorMessage } from '@/api/client';
import { AuthShell, FormField, useErrorFocus } from '@/components/layout/AuthShell';

/**
 * The sign-in page. It has two steps: first email and password, then, only if the
 * server asks for it, the second-step code. A successful sign-in goes to /browse.
 */
export default function LoginPage() {
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [mfaCode, setMfaCode] = useState('');
  const [mfaStep, setMfaStep] = useState(false);
  const [errors, setErrors] = useState<{ email?: string; password?: string; mfa?: string }>({});
  const { login, verifyMfa, isLoading } = useAuth();
  const router = useRouter();
  const { formRef, focusError } = useErrorFocus(errors);

  const validate = (): boolean => {
    const newErrors: { email?: string; password?: string } = {};
    if (!email) {
      newErrors.email = 'Email is required';
    } else if (!REGEX.EMAIL.test(email)) {
      newErrors.email = 'Enter a valid email address';
    }
    if (!password) {
      newErrors.password = 'Password is required';
    } else if (password.length < 6) {
      newErrors.password = 'Password must be at least 6 characters';
    }
    setErrors(newErrors);
    focusError();
    return Object.keys(newErrors).length === 0;
  };

  // Runs when the form is sent. Step 1 checks the fields, then logs in. If the server
  // answers "mfa", the page switches to the code step. Any error is shown on the field.
  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (isLoading || (!mfaStep && !validate())) return;
    setErrors({});

    try {
      if (mfaStep) {
        if (!mfaCode.trim()) {
          setErrors({ mfa: 'Enter a verification code' });
          focusError();
          return;
        }
        await verifyMfa(mfaCode.trim());
      } else if (await login(email, password) === 'mfa') {
        setMfaStep(true);
        setPassword('');
        toast.info('Two-step verification required');
        return;
      }
      toast.success('Signed in');
      router.push('/browse');
    } catch (error) {
      const msg = mfaStep
        ? getApiErrorMessage(error, 'Invalid verification code', 'Invalid verification code')
        : getApiErrorMessage(error, 'Invalid email or password. Please try again.');
      setErrors(mfaStep ? { mfa: msg } : { password: msg });
      focusError();
      toast.error(msg);
    }
  };

  return (
    <AuthShell
      title={mfaStep ? 'Enter your code' : 'Sign in'}
      footer={
        <>
          New to Wildframe?{' '}
          <Link href="/signup" className="py-3 font-semibold text-brand-400 underline-offset-4 hover:underline">
            Create an account
          </Link>
        </>
      }
    >
      <form ref={formRef} onSubmit={handleSubmit} className="space-y-5" noValidate>
        {mfaStep ? (
          <FormField id="mfa-code" label="Authenticator or backup code" error={errors.mfa}>
            <input
              id="mfa-code"
              value={mfaCode}
              onChange={(e) => setMfaCode(e.target.value)}
              autoComplete="one-time-code"
              className="wf-input"
              aria-invalid={!!errors.mfa}
              aria-describedby={errors.mfa ? 'mfa-code-error' : undefined}
            />
          </FormField>
        ) : (
          <>
            <FormField id="email" label="Email" error={errors.email}>
              <input
                id="email"
                type="email"
                autoComplete="email"
                value={email}
                onChange={(e) => {
                  setEmail(e.target.value);
                  setErrors((p) => ({ ...p, email: undefined }));
                }}
                className="wf-input"
                aria-invalid={!!errors.email}
              aria-describedby={errors.email ? 'email-error' : undefined}
              />
            </FormField>
            <FormField id="password" label="Password" error={errors.password}>
              <input
                id="password"
                type="password"
                autoComplete="current-password"
                value={password}
                onChange={(e) => {
                  setPassword(e.target.value);
                  setErrors((p) => ({ ...p, password: undefined }));
                }}
                className="wf-input"
                aria-invalid={!!errors.password}
              aria-describedby={errors.password ? 'password-error' : undefined}
              />
            </FormField>
          </>
        )}

        <button type="submit" disabled={isLoading} className="wf-btn wf-btn-primary w-full">
          {isLoading ? 'Signing in...' : mfaStep ? 'Verify' : 'Sign in'}
        </button>
        {mfaStep && (
          <button
            type="button"
            disabled={isLoading}
            className="wf-btn wf-btn-quiet w-full"
            onClick={() => {
              setMfaStep(false);
              setMfaCode('');
              setErrors({});
            }}
          >
            Back to sign in
          </button>
        )}
      </form>
    </AuthShell>
  );
}

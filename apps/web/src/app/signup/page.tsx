'use client';

import { useState } from 'react';
import { useAuth } from '@/hooks';
import { useRouter } from 'next/navigation';
import Link from 'next/link';
import { toast } from 'sonner';
import { freePlanOffered } from '@/constants/freePlan';
import { REGEX } from '@/constants';
import { getApiErrorMessage } from '@/api/client';
import { AuthShell, FormField, useErrorFocus } from '@/components/layout/AuthShell';

export default function SignupPage() {
  const [firstName, setFirstName] = useState('');
  const [lastName, setLastName] = useState('');
  const [email, setEmail] = useState('');
  const [password, setPassword] = useState('');
  const [confirmPassword, setConfirmPassword] = useState('');
  const [birthDate, setBirthDate] = useState('');
  const [errors, setErrors] = useState<Record<string, string>>({});
  const { register, isLoading } = useAuth();
  const router = useRouter();
  const { formRef, focusError } = useErrorFocus(errors);

  const validate = (): boolean => {
    const newErrors: Record<string, string> = {};
    if (!firstName.trim()) newErrors.firstName = 'First name is required';
    if (!lastName.trim()) newErrors.lastName = 'Last name is required';
    if (!email) {
      newErrors.email = 'Email is required';
    } else if (!REGEX.EMAIL.test(email)) {
      newErrors.email = 'Enter a valid email address';
    }
    if (!password) {
      newErrors.password = 'Password is required';
    } else if (password.length < 12) {
      // Mirrors the backend's NIST 800-63B policy: length is the primary
      // signal; composition classes are not individually required.
      newErrors.password = 'Password must be at least 12 characters';
    } else {
      const classes = [/[a-z]/, /[A-Z]/, /[0-9]/, /[^A-Za-z0-9]/].filter((r) => r.test(password)).length;
      if (classes < 2) {
        newErrors.password = 'Password must mix at least two of: letters, numbers, symbols';
      }
    }
    if (password !== confirmPassword) {
      newErrors.confirmPassword = 'Passwords do not match';
    }
    if (!birthDate) newErrors.birthDate = 'Date of birth is required';
    setErrors(newErrors);
    focusError();
    return Object.keys(newErrors).length === 0;
  };

  const handleSubmit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (!validate()) return;

    try {
      await register(email, password, firstName, lastName, birthDate);
      toast.success(freePlanOffered()
          ? 'Account created. Sign in to start watching.'
          : 'Account created. Sign in to choose your plan.');
      router.push('/login');
    } catch (error) {
      const status = (error as { response?: { status?: number } })?.response?.status;
      // A refusal for age belongs to the date field; the rest to the email field.
      const msg =
        status === 409
          ? 'An account with this email already exists. Try signing in.'
          : status === 403
            ? 'An account is for adults. An adult can add a teen profile for you in theirs.'
            : getApiErrorMessage(error, 'Could not create the account. Please try again.');
      setErrors(status === 403 ? { birthDate: msg } : { email: msg });
      focusError();
      toast.error(msg);
    }
  };

  return (
    <AuthShell
      title="Create your account"
      footer={
        <>
          Already have an account?{' '}
          <Link href="/login" className="py-3 font-semibold text-brand-400 underline-offset-4 hover:underline">
            Sign in
          </Link>
        </>
      }
    >
      <form ref={formRef} onSubmit={handleSubmit} className="space-y-5" noValidate>
        <div className="grid gap-5 sm:grid-cols-2 sm:gap-4">
        <FormField id="firstName" label="First name" error={errors.firstName}>
          <input
            id="firstName"
            type="text"
            autoComplete="given-name"
            value={firstName}
            onChange={(e) => {
              setFirstName(e.target.value);
              setErrors((p) => ({ ...p, firstName: '' }));
            }}
            className="wf-input"
            aria-invalid={!!errors.firstName}
            aria-describedby={errors.firstName ? 'firstName-error' : undefined}
          />
        </FormField>
        <FormField id="lastName" label="Last name" error={errors.lastName}>
          <input
            id="lastName"
            type="text"
            autoComplete="family-name"
            value={lastName}
            onChange={(e) => {
              setLastName(e.target.value);
              setErrors((p) => ({ ...p, lastName: '' }));
            }}
            className="wf-input"
            aria-invalid={!!errors.lastName}
            aria-describedby={errors.lastName ? 'lastName-error' : undefined}
          />
        </FormField>
        </div>
        <FormField id="email" label="Email" error={errors.email}>
          <input
            id="email"
            type="email"
            autoComplete="email"
            value={email}
            onChange={(e) => {
              setEmail(e.target.value);
              setErrors((p) => ({ ...p, email: '' }));
            }}
            className="wf-input"
            aria-invalid={!!errors.email}
            aria-describedby={errors.email ? 'email-error' : undefined}
          />
        </FormField>
        <FormField id="password" label="Password" error={errors.password} hint="At least 12 characters, mixing letters with numbers or symbols.">
          <input
            id="password"
            type="password"
            autoComplete="new-password"
            value={password}
            onChange={(e) => {
              setPassword(e.target.value);
              setErrors((p) => ({ ...p, password: '' }));
            }}
            className="wf-input"
            aria-invalid={!!errors.password}
            aria-describedby={errors.password ? 'password-error' : 'password-hint'}
          />
        </FormField>
        <FormField id="confirmPassword" label="Confirm password" error={errors.confirmPassword}>
          <input
            id="confirmPassword"
            type="password"
            autoComplete="new-password"
            value={confirmPassword}
            onChange={(e) => {
              setConfirmPassword(e.target.value);
              setErrors((p) => ({ ...p, confirmPassword: '' }));
            }}
            className="wf-input"
            aria-invalid={!!errors.confirmPassword}
            aria-describedby={errors.confirmPassword ? 'confirmPassword-error' : undefined}
          />
        </FormField>
        <FormField id="birthDate" label="Date of birth" error={errors.birthDate}>
          <input
            id="birthDate"
            type="date"
            autoComplete="bday"
            value={birthDate}
            onChange={(e) => {
              setBirthDate(e.target.value);
              setErrors((p) => ({ ...p, birthDate: '' }));
            }}
            className="wf-input"
            aria-invalid={!!errors.birthDate}
            aria-describedby={errors.birthDate ? 'birthDate-error' : undefined}
          />
        </FormField>
        <button type="submit" disabled={isLoading} className="wf-btn wf-btn-primary w-full">
          {isLoading ? 'Creating account...' : 'Create account'}
        </button>
        {!freePlanOffered() && <p className="text-sm text-muted">Watching needs a plan, $7.99 a month.</p>}
        </form>
    </AuthShell>
  );
}

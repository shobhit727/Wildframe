import Link from 'next/link';
import { ReactNode, useEffect, useRef } from 'react';
import { Logo } from '@/components/brand/Logo';
import { Character } from '@/components/cast/Character';

/** Sign-in and sign-up: the form on the left, a doorman on the right. */
export function AuthShell({ title, children, footer }: { title: string; children: ReactNode; footer: ReactNode }) {
  return (
    <main className="grid min-h-screen bg-night lg:grid-cols-[minmax(28rem,5fr)_7fr]">
      <div className="flex flex-col px-6 py-6 sm:px-12 lg:px-16">
        <Link href="/" className="self-start py-2 text-xl" aria-label="Wildframe home">
          <Logo />
        </Link>
        <div className="my-auto w-full max-w-md py-10">
          <h1 className="wf-display text-4xl text-white sm:text-5xl">{title}</h1>
          <div className="mt-8">{children}</div>
          <p className="mt-8 text-base text-muted">{footer}</p>
        </div>
      </div>
      <div className="relative hidden overflow-hidden bg-violet lg:block">
        <Character name="doorman" action="slouch" viewBox="-95 -200 190 150" className="absolute inset-x-0 bottom-0 h-full w-full" />
      </div>
    </main>
  );
}

/**
 * After a failed submit, moves focus to the first field marked invalid. Call
 * `focusError` with the errors being set; editing a field later moves nothing.
 */
export function useErrorFocus(errors: object) {
  const formRef = useRef<HTMLFormElement>(null);
  const wanted = useRef(false);
  useEffect(() => {
    if (!wanted.current) return;
    const field = formRef.current?.querySelector<HTMLElement>('[aria-invalid="true"]');
    if (field) {
      wanted.current = false;
      field.focus();
    }
  }, [errors]);
  return { formRef, focusError: () => void (wanted.current = true) };
}

/** A labelled field with its error underneath, announced when it appears. */
export function FormField({ id, label, error, hint, children }: { id: string; label: string; error?: string; hint?: string; children: ReactNode }) {
  return (
    <div>
      <label htmlFor={id} className="wf-label">{label}</label>
      {children}
      {hint && !error && <p id={`${id}-hint`} className="mt-1.5 text-sm text-muted">{hint}</p>}
      {error && <p id={`${id}-error`} role="alert" className="mt-1.5 text-sm font-medium text-red-400">{error}</p>}
    </div>
  );
}

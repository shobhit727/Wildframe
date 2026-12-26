'use client';

import { Character } from '@/components/cast/Character';

/**
 * The message of the caught error is written for developers, so it stays in the
 * console; the digest is what support can look up.
 */
export default function Error({
  error,
  reset,
}: {
  error: Error & { digest?: string };
  reset: () => void;
}) {
  return (
    <main className="wf-gutter flex min-h-screen flex-col items-start justify-center gap-0 bg-night py-10">
      <Character name="flat out" action="slouch" playing={false} className="mb-8 h-40 w-auto rotate-90 sm:h-56" />
      <h1 className="wf-display max-w-3xl text-5xl text-white sm:text-7xl">This page stopped working</h1>
      <p className="mt-5 max-w-xl text-lg text-muted">
        Trying again often fixes it. If it doesn’t, reload the page or come back in a few minutes.
      </p>
      {error.digest && <p className="mt-2 text-sm text-muted">Error ID: {error.digest}</p>}
      <button type="button" onClick={reset} className="wf-btn wf-btn-primary mt-8">
        Try again
      </button>
    </main>
  );
}

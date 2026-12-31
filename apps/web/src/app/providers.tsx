'use client';

/*
 * The app-wide providers, wrapped around every page by the root layout: the query
 * cache for API data, the "service unavailable" gate and the motion toggle. It also
 * waits for the sign-in check to finish before it shows any page.
 */
import { ReactNode, useEffect, useState } from 'react';
import { QueryClientProvider } from '@tanstack/react-query';
import { useAuthStore } from '@/stores/auth';
import { queryClient } from '@/utils/queryClient';
import { UnavailableGate } from '@/components/common/UnavailableGate';
import { Loading } from '@/components/common/Loading';
import { MotionToggle } from '@/components/cast/MotionToggle';

/**
 * Wraps the whole app. Shows a loading screen until the sign-in check has finished
 * (it always finishes, even on failure), then provides the query cache to the pages.
 */
export function Providers({ children }: { children: ReactNode }) {
  const hydrate = useAuthStore((state) => state.hydrate);
  // Hold the tree until the session check resolves once. Page-level guards
  // read `isAuthenticated` on mount; without this gate every hard navigation
  // briefly looked logged-out and bounced users to /login (middleware then
  // sent them to /browse).
  const [authReady, setAuthReady] = useState(false);

  useEffect(() => {
    hydrate().finally(() => setAuthReady(true));
  }, [hydrate]);

  if (!authReady) {
    return <Loading label="Loading" />;
  }

  return (
    <QueryClientProvider client={queryClient}>
      <UnavailableGate>{children}</UnavailableGate>
      <MotionToggle />
    </QueryClientProvider>
  );
}

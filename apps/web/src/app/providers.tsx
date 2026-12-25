'use client';

import { ReactNode, useEffect, useState } from 'react';
import { QueryClientProvider } from '@tanstack/react-query';
import { useAuthStore } from '@/stores/auth';
import { queryClient } from '@/utils/queryClient';
import { UnavailableGate } from '@/components/common/UnavailableGate';
import { Loading } from '@/components/common/Loading';
import { MotionToggle } from '@/components/cast/MotionToggle';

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

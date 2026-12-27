'use client';

import { ReactNode, useEffect } from 'react';
import { useRouter } from 'next/navigation';
import { Loading } from '@/components/common/Loading';
import { useIsAuthenticated } from '@/hooks';
import { Navbar } from './Navbar';
import { VerifyEmailNotice } from './VerifyEmailNotice';

interface HomeShellProps {
  children: ReactNode;
  onSearchChange?: (query: string) => void;
  requireAuth?: boolean;
}

export function HomeShell({ children, onSearchChange, requireAuth = true }: HomeShellProps) {
  const isAuthenticated = useIsAuthenticated();
  const router = useRouter();

  useEffect(() => {
    if (requireAuth && !isAuthenticated) {
      router.push('/login');
    }
  }, [isAuthenticated, router, requireAuth]);

  if (requireAuth && !isAuthenticated) return <Loading label="Loading..." />;

  return (
    <div className="min-h-screen bg-night text-white">
      <Navbar onSearchChange={onSearchChange} />
      <main>
        <VerifyEmailNotice />
        {children}
      </main>
    </div>
  );
}

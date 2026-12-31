'use client';

/*
 * The frame around every signed-in page: the top navigation bar and the main area.
 * With requireAuth on (the default), a visitor who is not signed in is sent to
 * /login and sees a loading screen meanwhile. Pages pass their content as children.
 */
import { ReactNode, useEffect } from 'react';
import { useRouter } from 'next/navigation';
import { Loading } from '@/components/common/Loading';
import { useIsAuthenticated } from '@/hooks';
import { Navbar } from './Navbar';

interface HomeShellProps {
  children: ReactNode;
  onSearchChange?: (query: string) => void;
  requireAuth?: boolean;
}

/**
 * Page frame: draws the navigation bar above the page content. Set requireAuth to
 * false for pages that also work when logged out. onSearchChange receives the search text.
 */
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
      <main>{children}</main>
    </div>
  );
}

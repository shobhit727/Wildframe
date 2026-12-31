/**
 * Admin layout — sidebar navigation + top bar.
 * Gated: non-admin users are redirected to /login (see AdminGate).
 */
'use client';

import { ReactNode, useState } from 'react';
import Link from 'next/link';
import { usePathname } from 'next/navigation';
import clsx from 'clsx';
import { Toaster, toast } from 'sonner';
import { useAuth, useIsAdmin, useUser } from '@/hooks';
import { useRouter } from 'next/navigation';
import { useEffect } from 'react';
import { Logo } from '@/components/brand/Logo';
import { Loading } from '@/components/common/Loading';
import {
  DashboardIcon,
  UsersIcon,
  FlagIcon,
  BellIcon,
  SettingsIcon,
  ClipboardIcon,
  MenuIcon,
  LogoutIcon,
} from '@/components/admin/icons';

const NAV = [
  { href: '/admin', label: 'Dashboard', icon: DashboardIcon },
  { href: '/admin/users', label: 'Users', icon: UsersIcon },
  { href: '/admin/flags', label: 'Content flags', icon: FlagIcon },
  { href: '/admin/alerts', label: 'Alerts', icon: BellIcon },
  { href: '/admin/config', label: 'System config', icon: SettingsIcon },
  { href: '/admin/audit', label: 'Audit log', icon: ClipboardIcon },
];

/**
 * Shows the admin pages only to signed-in admins. While the session loads it shows a
 * loading screen; a signed-out visitor goes to /login and a non-admin goes to /account.
 */
function AdminGate({ children }: { children: ReactNode }) {
  const isAuthenticated = useAuth();
  const isAdmin = useIsAdmin();
  const router = useRouter();
  const authed = isAuthenticated.isAuthenticated;
  // Role is only known after /me hydration completes; redirecting earlier
  // bounced freshly-authenticated admins to /account on hard navigation.
  const roleKnown = isAuthenticated.user !== null || !isAuthenticated.isLoading;

  useEffect(() => {
    // Wait for session hydration before deciding — acting early sent
    // freshly-authenticated admins through /login (middleware bounces them
    // to /browse) or /account.
    if (!roleKnown) return;
    if (!authed) {
      router.replace('/login');
      return;
    }
    if (!isAdmin) {
      router.replace('/account');
    }
  }, [authed, isAdmin, roleKnown, router]);

  if (!authed) {
    return <Loading label="Redirecting to sign in…" />;
  }

  if (!isAdmin) {
    return <Loading label="Checking permissions…" />;
  }

  return <>{children}</>;
}

/**
 * The frame of every admin page: a sidebar with the admin sections (on phones it slides in
 * from the left), a top bar, a sign-out button and the page content. The whole frame sits
 * inside AdminGate, so nothing shows to a non-admin.
 */
export default function AdminLayout({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const user = useUser();
  const { logout } = useAuth();
  const router = useRouter();
  const [navOpen, setNavOpen] = useState(false);

  const handleLogout = async () => {
    try {
      await logout();
      router.push('/login');
    } catch {
      toast.error('Could not sign out. Please try again.');
    }
  };

  return (
    <AdminGate>
      <div className="min-h-screen bg-night text-zinc-100">
        {/* Mobile top bar */}
        <header className="sticky top-0 z-30 flex items-center justify-between border-b border-white/10 bg-night px-4 py-3 lg:hidden">
          <button
            onClick={() => setNavOpen((v) => !v)}
            aria-label="Toggle navigation"
            className="rounded-lg p-2 text-zinc-300 hover:bg-white/5"
          >
            <MenuIcon />
          </button>
          <Link href="/admin" className="text-lg" aria-label="Wildframe admin">
            <Logo />
          </Link>
          <div className="h-9 w-9 rounded-full bg-pale text-ink grid place-items-center text-xs font-bold uppercase">
            {user?.firstName?.[0] ?? 'A'}
          </div>
        </header>

        <div className="flex">
          {/* Sidebar */}
          <aside
            className={clsx(
              'fixed inset-y-0 left-0 z-40 w-64 transform border-r border-white/10 bg-night transition-transform lg:sticky lg:top-0 lg:h-screen lg:shrink-0 lg:translate-x-0',
              navOpen ? 'translate-x-0' : '-translate-x-full',
            )}
          >
            <div className="flex h-full flex-col">
              <div className="flex h-16 items-center gap-2 border-b border-white/10 px-5">
                <Link href="/browse" className="text-lg" aria-label="Wildframe home">
                  <Logo />
                </Link>
                <span className="mt-0.5 text-sm text-muted">Admin</span>
              </div>

              <nav className="flex-1 overflow-y-auto px-3 py-4">
                <ul className="space-y-1">
                  {NAV.map((item) => {
                    const active =
                      item.href === '/admin'
                        ? pathname === '/admin'
                        : pathname.startsWith(item.href);
                    const Icon = item.icon;
                    return (
                      <li key={item.href}>
                        <Link
                          href={item.href}
                          onClick={() => setNavOpen(false)}
                          className={clsx(
                            'group flex items-center gap-3 rounded-lg px-3 py-2.5 text-sm font-medium transition',
                            active
                              ? 'bg-dark-800 text-white'
                              : 'text-zinc-400 hover:bg-white/5 hover:text-white',
                          )}
                        >
                          <Icon
                            className={clsx(
                              'shrink-0',
                              active ? 'text-brand-400' : 'text-muted group-hover:text-zinc-300',
                            )}
                          />
                          {item.label}
                        </Link>
                      </li>
                    );
                  })}
                </ul>
              </nav>

              <div className="border-t border-white/10 p-3">
                <div className="mb-2 flex items-center gap-3 rounded-lg px-2 py-2">
                  <div className="h-9 w-9 grid place-items-center rounded-full bg-pale text-xs font-bold uppercase text-ink">
                    {user?.firstName?.[0] ?? 'A'}
                    {user?.lastName?.[0] ?? ''}
                  </div>
                  <div className="min-w-0 flex-1">
                    <p className="truncate text-sm font-medium text-white">
                      {user?.firstName} {user?.lastName}
                    </p>
                    <p className="truncate text-xs text-muted">{user?.email}</p>
                  </div>
                </div>
                <button
                  onClick={handleLogout}
                  className="flex w-full items-center gap-3 rounded-lg px-3 py-2 text-sm font-medium text-zinc-400 transition hover:bg-white/5 hover:text-white"
                >
                  <LogoutIcon className="shrink-0 text-muted" />
                  Sign out
                </button>
              </div>
            </div>
          </aside>

          {/* Backdrop for mobile */}
          {navOpen && (
            <div
              className="fixed inset-0 z-30 bg-black/60 lg:hidden"
              onClick={() => setNavOpen(false)}
            />
          )}

          {/* Main content. min-w-0 is load-bearing: a flex item's default
              min-width is auto, so it refuses to shrink below the admin
              tables' intrinsic width and the whole page scrolls sideways. */}
          <main className="min-w-0 flex-1">
            <div className="mx-auto max-w-7xl px-4 py-6 sm:px-6 lg:px-8 lg:py-8">{children}</div>
          </main>
        </div>
      </div>
      <Toaster
        theme="dark"
        position="top-right"
        toastOptions={{
          style: {
            background: '#2a1e6b',
            color: '#ffffff',
            border: '1px solid #5e4fb8',
          },
        }}
      />
    </AdminGate>
  );
}

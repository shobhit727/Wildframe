'use client';

/*
 * The top bar on every signed-in page: the logo, Browse and My List links, a search
 * box (only on pages that can show results), and the profile menu with Account,
 * Plans and billing, Admin (admins only) and Sign out. Signed-out visitors see Sign in and Create account.
 */
import Link from 'next/link';
import { useAuth } from '@/hooks';
import { useRouter, usePathname } from 'next/navigation';
import { useState, useRef, useEffect } from 'react';
import * as DropdownMenu from '@radix-ui/react-dropdown-menu';
import { toast } from 'sonner';
import { Logo } from '@/components/brand/Logo';
import { ChevronDownIcon, CloseIcon, SearchIcon } from '@/components/common/icons';

interface NavbarProps {
  onSearchChange?: (query: string) => void;
}

const NAV_LINKS = [
  { href: '/browse', label: 'Browse' },
  { href: '/my-list', label: 'My List' },
];

/**
 * The navigation bar. It shows the signed-in links and the profile menu, or the
 * sign-in buttons when nobody is signed in. Search only appears when a page passes onSearchChange.
 */
export function Navbar({ onSearchChange }: NavbarProps) {
  const { user, logout, isAuthenticated } = useAuth();
  const router = useRouter();
  const pathname = usePathname();
  const [searchOpen, setSearchOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState('');
  const searchRef = useRef<HTMLInputElement>(null);
  const searchWrapRef = useRef<HTMLDivElement>(null);
  const searchButtonRef = useRef<HTMLButtonElement>(null);
  // Set when the viewer closes search themselves, not by clicking elsewhere.
  const returnFocus = useRef(false);


  useEffect(() => {
    // Focus the search field immediately after its animation mounts.
    if (searchOpen && searchRef.current) searchRef.current.focus();
    if (!searchOpen && returnFocus.current) {
      returnFocus.current = false;
      searchButtonRef.current?.focus();
    }
  }, [searchOpen]);

  useEffect(() => {
    // Close the search popover when the user clicks outside it.
    const onClickOutside = (e: MouseEvent) => {
      if (searchWrapRef.current && !searchWrapRef.current.contains(e.target as Node)) {
        // Keep the field while it holds a query: its results are on the page.
        setSearchOpen((open) => open && !!searchRef.current?.value);
      }
    };
    document.addEventListener('mousedown', onClickOutside);
    return () => document.removeEventListener('mousedown', onClickOutside);
  }, []);

  const handleSearch = (value: string) => {
    setSearchQuery(value);
    onSearchChange?.(value);
  };

  const handleLogout = async () => {
    try {
      await logout();
      router.push('/login');
    } catch {
      toast.error('Could not sign out. Please try again.');
    }
  };

  const closeSearch = () => {
    returnFocus.current = true;
    setSearchOpen(false);
    handleSearch('');
  };

  const menuItem =
    'flex cursor-pointer items-center rounded-md px-3 py-2.5 text-[0.9375rem] text-white outline-none data-[highlighted]:bg-white/10';

  return (
    <header className="fixed inset-x-0 top-0 z-50 bg-night">
      <nav aria-label="Main" className="wf-gutter flex h-[72px] items-center justify-between gap-4">
        <div className="flex min-w-0 items-center gap-6 lg:gap-10">
          <Link href={isAuthenticated ? '/browse' : '/'} className={`py-2 text-lg sm:text-xl ${isAuthenticated ? 'max-sm:hidden' : ''}`} aria-label="Wildframe home">
            <Logo />
          </Link>
          {isAuthenticated && (
            <div className={`flex items-center gap-1 ${searchOpen ? 'max-md:hidden' : ''}`}>
              {NAV_LINKS.map((link) => {
                const isActive = pathname.startsWith(link.href);
                return (
                  <Link
                    key={link.href}
                    href={link.href}
                    aria-current={isActive ? 'page' : undefined}
                    className={`whitespace-nowrap rounded px-3 py-2 text-[0.9375rem] font-medium transition-colors sm:px-4 ${
                      isActive ? 'bg-white/12 text-white' : 'text-dark-200 hover:text-white'
                    }`}
                  >
                    {link.label}
                  </Link>
                );
              })}
            </div>
          )}
        </div>

        {isAuthenticated ? (
          <div className="flex min-w-0 items-center gap-2">
            {/* Search only exists where the page can show its results. */}
            {onSearchChange && (
              <div ref={searchWrapRef} className="flex min-w-0 items-center">
                {searchOpen ? (
                  <div className="relative flex min-w-0 items-center">
                    <SearchIcon className="pointer-events-none absolute left-3.5 h-4 w-4 text-muted" />
                    <input
                      ref={searchRef}
                      type="text"
                      value={searchQuery}
                      onChange={(e) => handleSearch(e.target.value)}
                      placeholder="Titles, people, genres"
                      aria-label="Search titles, people, or genres"
                      className="wf-input !min-h-11 w-full min-w-0 !rounded-full !pl-10 !pr-11 !text-[0.9375rem] sm:w-80"
                      onKeyDown={(e) => {
                        if (e.key === 'Escape') closeSearch();
                      }}
                    />
                    <button
                      type="button"
                      onClick={closeSearch}
                      className="absolute right-1.5 grid h-8 w-8 place-items-center rounded-full text-muted hover:text-white"
                      aria-label="Close search"
                    >
                      <CloseIcon className="h-4 w-4" />
                    </button>
                  </div>
                ) : (
                  <button
                    ref={searchButtonRef}
                    type="button"
                    onClick={() => setSearchOpen(true)}
                    className="grid h-11 w-11 place-items-center rounded-full text-white transition-colors hover:bg-white/10"
                    aria-label="Search"
                  >
                    <SearchIcon />
                  </button>
                )}
              </div>
            )}

            <DropdownMenu.Root>
              <DropdownMenu.Trigger asChild>
                <button
                  type="button"
                  className="group flex shrink-0 items-center gap-1.5 rounded-full p-1 pr-2 text-white transition-colors hover:bg-white/10"
                  aria-label="Profile menu"
                >
                  <span className="grid h-9 w-9 place-items-center rounded-full bg-pale text-sm font-bold text-ink">
                    {user?.firstName?.[0]?.toUpperCase() ?? user?.email?.[0]?.toUpperCase() ?? ''}
                  </span>
                  <ChevronDownIcon className="h-3.5 w-3.5 transition-transform group-data-[state=open]:rotate-180" />
                </button>
              </DropdownMenu.Trigger>

              <DropdownMenu.Portal>
                <DropdownMenu.Content
                  className="animate-scale-in z-50 w-64 origin-top-right rounded-xl border border-dark-700 bg-dark-900 p-1.5 shadow-2xl shadow-black/40"
                  sideOffset={10}
                  align="end"
                >
                  <div className="px-3 pb-3 pt-2">
                    <p className="font-semibold text-white">{user?.firstName} {user?.lastName}</p>
                    <p className="truncate text-sm text-muted">{user?.email}</p>
                  </div>
                  <DropdownMenu.Separator className="mx-1.5 mb-1.5 h-px bg-dark-700" />
                  <DropdownMenu.Item asChild>
                    <Link href="/account" className={menuItem}>Account</Link>
                  </DropdownMenu.Item>
                  <DropdownMenu.Item asChild>
                    <Link href="/billing" className={menuItem}>Plans and billing</Link>
                  </DropdownMenu.Item>
                  {user?.role === 'admin' && (
                    <DropdownMenu.Item asChild>
                      <Link href="/admin" className={menuItem}>Admin</Link>
                    </DropdownMenu.Item>
                  )}
                  <DropdownMenu.Item onSelect={handleLogout} className={menuItem}>Sign out</DropdownMenu.Item>
                </DropdownMenu.Content>
              </DropdownMenu.Portal>
            </DropdownMenu.Root>
          </div>
        ) : (
          <div className="flex items-center gap-2">
            <Link href="/login" className="wf-btn text-white hover:bg-white/10">Sign in</Link>
            <Link href="/signup" className="wf-btn wf-btn-primary">Create account</Link>
          </div>
        )}
      </nav>
    </header>
  );
}

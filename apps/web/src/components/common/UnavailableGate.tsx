'use client';

import { ReactNode, useEffect, useState } from 'react';
import Link from 'next/link';
import { usePathname } from 'next/navigation';

export const COUNTRY_UNAVAILABLE_EVENT = 'wildframe:country-unavailable';

// Pages that stay usable from a closed country.
const ACCOUNT_PAGES = ['/login', '/account', '/billing'];

// Replaces the page once the API answers 451 country_not_available.
export function UnavailableGate({ children }: { children: ReactNode }) {
  const pathname = usePathname();
  const [refused, setRefused] = useState(false);

  useEffect(() => {
    const show = () => {
      setRefused(true);
    };
    window.addEventListener(COUNTRY_UNAVAILABLE_EVENT, show);
    return () => {
      window.removeEventListener(COUNTRY_UNAVAILABLE_EVENT, show);
    };
  }, []);

  if (!refused || ACCOUNT_PAGES.includes(pathname)) return children;

  return (
    <main className="min-h-screen bg-dark-950 flex items-center justify-center px-4">
      <div className="text-center">
        <h1 className="text-3xl font-bold text-white mb-4">Wildframe is not available there yet</h1>
        <p className="text-gray-400 mb-8">
          If you already have an account, you can still sign in and manage it.
        </p>
        <Link
          href="/account"
          className="bg-red-600 hover:bg-red-700 text-white px-6 py-3 rounded-lg font-medium transition-colors"
        >
          Manage your account
        </Link>
      </div>
    </main>
  );
}

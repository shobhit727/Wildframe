import { freePlanOffered } from '@/constants/freePlan';
import type { Metadata } from 'next';
import './globals.css';
import { Providers } from './providers';
import { Toaster } from 'sonner';

// The CSP in src/proxy.ts carries a fresh per-request nonce in script-src.
// A statically prerendered route is rendered ONCE at build time, before any
// request (and therefore any nonce) exists, and its cached HTML is then
// replayed verbatim for every request via x-nextjs-cache: HIT. The inline
// RSC bootstrap scripts in that cached HTML can never carry the per-request
// nonce, so script-src 'self' 'nonce-…' blocks them and the client never
// hydrates — a blank page on every route. Force per-request rendering at the
// root so Next applies the nonce from the CSP request header to its own
// scripts. See src/__tests__/csp-nonce-plumbing.test.ts for the regression.
export const dynamic = 'force-dynamic';

export const metadata: Metadata = {
  title: 'Wildframe: animated films and series, streaming',
  description: `Animated films and series from studios and professional creators. ${
    freePlanOffered() ? 'Watch free with ads, or go ad-free for $7.99 a month.' : '$7.99 a month, with no ads.'
  }`,
};

/**
 * The outer HTML page for the whole site: sets the language, the dark theme and the
 * body style, wraps every page in Providers, and adds the toast pop-up area.
 */
export default function RootLayout({
  children,
}: {
  children: React.ReactNode;
}) {
  return (
    <html lang="en" className="dark" data-scroll-behavior="smooth" suppressHydrationWarning>
      <body className="bg-night text-white antialiased">
        <Providers>
          {children}
          <Toaster
            theme="dark"
            position="top-right"
            toastOptions={{
              style: {
                background: '#2a1e6b',
                border: '1px solid #5e4fb8',
                color: '#ffffff',
                fontFamily: 'inherit',
              },
            }}
          />
        </Providers>
      </body>
    </html>
  );
}

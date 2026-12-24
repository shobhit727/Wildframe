import { describe, expect, it, vi } from 'vitest';

import RootLayout, { metadata } from '@/app/layout';

// Free on: the states the pages had before. The paid-only state is set per test.
const offer = vi.hoisted(() => ({ free: true }));
vi.mock('@/constants/freePlan', () => ({ freePlanOffered: () => offer.free }));


/**
 * The root layout's <html>/<body> shell cannot be rendered in jsdom — the
 * document already exists and React refuses to nest a second one — so this
 * covers the part of the layout that is genuinely a page concern: the SEO
 * metadata Next.js turns into the document head.
 */
describe('RootLayout metadata (/ layout)', () => {
  it('exposes a document title for the browser tab and SERP', () => {
    expect(metadata.title).toBe('Wildframe: animated films and series, streaming');
  });

  it('exposes a search-description blurb', () => {
    expect(metadata.description).toBe(
      'Animated films and series from studios and professional creators. Watch free with ads, or go ad-free for $7.99 a month.',
    );
  });

  it('tells Next.js that <html> scrolls smoothly, so route changes do not warn', () => {
    expect(RootLayout({ children: null }).props['data-scroll-behavior']).toBe('smooth');
  });

  it('exports a root layout component', () => {
    expect(typeof RootLayout).toBe('function');
  });
});

describe('RootLayout metadata with no free plan', () => {
  it('describes the paid plan only', async () => {
    offer.free = false;
    vi.resetModules();
    const paidOnly = await import('@/app/layout');
    offer.free = true;

    expect(paidOnly.metadata.description).toBe(
      'Animated films and series from studios and professional creators. $7.99 a month, with no ads.',
    );
  });
});

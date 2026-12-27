/**
 * Lighthouse for the checkout return and e-mail link pages, against a running stack.
 * Run: npx @lhci/cli@0.15 autorun --config=lighthouserc.real.js
 * (needs `puppeteer` for the sign-in script). Not part of CI, which has no backend.
 */
const origin = process.env.E2E_WEB_URL || 'https://localhost:3000';

module.exports = {
  ci: {
    collect: {
      url: [
        'https://localhost:3000/billing/success',
        'https://localhost:3000/billing/cancel',
        'https://localhost:3000/verify-email',
      ].map((url) => url.replace('https://localhost:3000', origin)),
      numberOfRuns: 1,
      puppeteerScript: './lighthouse-sign-in.js',
      puppeteerLaunchOptions: {
        args: [
          '--ignore-certificate-errors',
          // Chrome refuses to start its sandbox as root (containers).
          ...(process.getuid?.() === 0 ? ['--no-sandbox'] : []),
          ...(process.env.E2E_ANY_ORIGIN ? ['--disable-web-security'] : []),
        ],
      },
      settings: { disableStorageReset: true, preset: 'desktop' },
    },
    assert: {
      assertions: {
        'categories:accessibility': ['error', { minScore: 0.9 }],
        'categories:best-practices': ['warn', { minScore: 0.9 }],
      },
    },
  },
};

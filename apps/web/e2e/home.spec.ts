/**
 * Public landing page — `/`.
 *
 * Regression guard for the marketing surface: hero copy, the creator deal and
 * plans, the catalogue strip, and the sign-in/sign-up entry points.
 */
import { test, expect, loggedOut } from './fixtures';

test.describe('Home page', () => {
  test.beforeEach(async ({ page }) => {
    await page.goto('/');
  });

  test('renders the hero with its exact headline and calls to action', async ({ page }) => {
    await expect(page).toHaveTitle(/Wildframe/i);
    await expect(
      page.getByRole('heading', { level: 1, name: 'Cartoons that aren’t afraid to say it' })
    ).toBeVisible();
    await expect(page.getByText(/Animated films and series/)).toBeVisible();
    await expect(page.getByRole('link', { name: 'Get started' })).toHaveAttribute('href', '/signup');
    await expect(page.getByRole('link', { name: 'Sign in' }).first()).toHaveAttribute('href', '/login');
  });

  test('states the creator deal and the one paid plan', async ({ page }) => {
    await expect(
      page.getByRole('heading', { level: 2, name: 'Made by studios, still theirs' })
    ).toBeVisible();
    await expect(page.getByText(/at least 55% of net subscription revenue/)).toBeVisible();

    await expect(
      page.getByRole('heading', { level: 2, name: 'One plan, no ads' })
    ).toBeVisible();
    await expect(page.getByRole('heading', { level: 3 })).toHaveText(['Premium']);
    await expect(page.getByText(/free/i)).toHaveCount(0);
    await expect(page.getByText('$7.99', { exact: true })).toBeVisible();
  });

  test('routes the sign-in and sign-up entry points to the right pages', async ({ page }) => {
    await page.getByRole('link', { name: 'Sign in' }).first().click();
    await expect(page).toHaveURL(/\/login$/);
    await expect(page.getByRole('heading', { level: 1, name: 'Sign in' })).toBeVisible();

    await page.getByRole('link', { name: 'Create an account' }).click();
    await expect(page).toHaveURL(/\/signup$/);
    await expect(page.getByRole('heading', { level: 1, name: 'Create your account' })).toBeVisible();
  });

  test('closes with a create-account call to action and a current-year footer', async ({
    page,
  }) => {
    // "Create account" appears in the header, the plans section and the footer.
    const links = page.getByRole('link', { name: 'Create account', exact: true });
    await expect(links).toHaveCount(3);
    for (const link of await links.all()) {
      await expect(link).toHaveAttribute('href', '/signup');
    }

    await expect(
      page.getByText(`© ${new Date().getFullYear()} Wildframe`)
    ).toBeVisible();
  });
});

test.describe('Home page — catalogue strip', () => {
  test('shows published titles from the public catalogue', async ({ page }) => {
    await loggedOut(page);
    const queries: string[] = [];
    page.on('request', (r) => {
      if (r.url().includes('/content/api/v1/content') && r.method() === 'GET') queries.push(r.url());
    });
    await page.goto('/');

    await expect(page.getByRole('heading', { level: 2, name: 'On Wildframe now' })).toBeVisible();
    expect(queries.some((q) => q.includes('status=published'))).toBe(true);
  });

  test('is absent while the catalogue is unreachable, and the page still works', async ({ page }) => {
    await loggedOut(page);
    await page.route('https://localhost:8000/content/**', (route) =>
      route.fulfill({ status: 503, contentType: 'application/json', body: '{}' })
    );
    await page.goto('/');

    await expect(page.getByRole('heading', { level: 1 })).toBeVisible();
    await expect(page.getByRole('heading', { name: 'On Wildframe now' })).toHaveCount(0);
  });
});

test.describe('Home page — pause control on a phone', () => {
  test.use({ viewport: { width: 390, height: 844 } });

  test('sits on the strip of figures and stays there when the page scrolls', async ({ page }) => {
    await page.goto('/');
    const strip = page.locator('canvas:visible');
    const button = page.getByRole('button', { name: 'Pause animation' });

    for (const scroll of [0, 250]) {
      await page.evaluate((y) => window.scrollTo(0, y), scroll);
      await expect(async () => {
        const outer = (await strip.boundingBox())!;
        const inner = (await button.boundingBox())!;
        expect(inner.y).toBeGreaterThanOrEqual(outer.y);
        expect(inner.y + inner.height).toBeLessThanOrEqual(outer.y + outer.height);
      }).toPass({ timeout: 5000 });
    }
  });
});

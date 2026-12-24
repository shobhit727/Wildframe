/**
 * Plan selection — `/billing`.
 *
 * Renamed from `subscription.spec.ts`, which visited `/subscription` (a route
 * that does not exist) and asserted only that some `h1` was visible. The
 * not-found page's `<h1>404</h1>` satisfied that assertion.
 */
import {
  CHECKOUT_URL,
  test,
  expect,
  anonymous,
  signedIn,
  expectRedirectedToLogin,
} from './fixtures';

test.describe('/billing — gate', () => {
  test('sends an anonymous visitor to the sign-in form', async ({ page }) => {
    await anonymous(page);
    await page.goto('/billing');
    await expectRedirectedToLogin(page);
  });
});

test.describe('/billing — plan grid', () => {
  test.beforeEach(async ({ page }) => {
    await signedIn(page);
    await page.goto('/billing');
    await expect(page.getByRole('heading', { level: 1, name: 'Choose your plan' })).toBeVisible();
  });

  test('renders the two plans with their headline prices', async ({ page }) => {
    for (const plan of ['Free', 'Premium']) {
      await expect(page.getByRole('heading', { level: 2, name: plan, exact: true })).toBeVisible();
    }
    await expect(page.getByRole('heading', { level: 2, name: 'Pay-Per-View' })).toHaveCount(0);
    await expect(page.getByText('$0', { exact: true })).toBeVisible();
    await expect(page.getByText('$7.99', { exact: false })).toBeVisible();
  });

  test('states what each plan is: ads and creator share', async ({ page }) => {
    await expect(page.getByText(/Watch with ads/)).toBeVisible();
    await expect(page.getByText(/Watch without ads/)).toBeVisible();
    await expect(page.getByText(/55% of net subscription revenue/)).toBeVisible();
  });

  test('marks the subscribed plan as current and disables its button', async ({ page }) => {
    await expect(page.getByText('You are on the')).toBeVisible();
    await expect(page.locator('p', { hasText: 'You are on the' })).toContainText('Premium');

    const currentPlanButton = page.getByRole('button', { name: 'Current plan' });
    await expect(currentPlanButton).toHaveCount(1);
    await expect(currentPlanButton).toBeDisabled();

    // The other plan still offers a change.
    await expect(page.getByRole('button', { name: 'Choose Free' })).toBeEnabled();
  });

  test('offers cancellation for a paid plan and says it takes effect at once', async ({ page }) => {
    await expect(page.getByRole('heading', { level: 2, name: 'Cancel Premium' })).toBeVisible();
    await expect(
      page.getByText('You move to the free plan as soon as you cancel.')
    ).toBeVisible();
    await expect(
      page.getByRole('button', { name: 'Cancel subscription' })
    ).toBeEnabled();
  });

  test('cancels through the billing API and confirms', async ({ page }) => {
    const cancels: string[] = [];
    page.on('request', (r) => {
      if (r.method() === 'POST' && r.url().includes('/billing/api/v1/billing/cancel/')) cancels.push(r.url());
    });
    await page.getByRole('button', { name: 'Cancel subscription' }).click();
    await expect(page.getByText('Subscription cancelled')).toBeVisible();
    expect(cancels).toHaveLength(1);
  });
});

test.describe('/billing — plan changes', () => {
  test('sends a viewer choosing Premium to the payment provider, changing nothing yet', async ({ page }) => {
    await signedIn(page);
    // Start from the free plan so Premium is selectable.
    await page.route(
      'https://localhost:8000/billing/api/v1/billing/subscription/**',
      (route) =>
        route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({ id: 's', tier: 'avod', is_active: true }),
        })
    );
    const hits: string[] = [];
    await page.route(CHECKOUT_URL, (route) => {
      hits.push(route.request().url());
      return route.fulfill({ status: 200, contentType: 'text/html', body: '<h1>Payment provider</h1>' });
    });
    await page.goto('/billing');

    await page.getByRole('button', { name: 'Choose Premium' }).click();

    await expect(page).toHaveURL(CHECKOUT_URL);
    expect(hits).toHaveLength(1);
  });

  test('switches to the free plan at once and confirms', async ({ page }) => {
    await signedIn(page);
    await page.goto('/billing');

    await page.getByRole('button', { name: 'Choose Free' }).click();

    await expect(page.getByText('Your plan is now Free')).toBeVisible();
  });

  test('hides the cancel section for a user on the free plan', async ({ page }) => {
    await signedIn(page);
    // Registered after the catch-all so this override wins.
    await page.route(
      'https://localhost:8000/billing/api/v1/billing/subscription/**',
      (route) =>
        route.fulfill({
          status: 200,
          contentType: 'application/json',
          body: JSON.stringify({ id: 's', tier: 'avod', is_active: false }),
        })
    );
    await page.goto('/billing');

    await expect(page.locator('p', { hasText: 'You are on the' })).toContainText('Free');
    // avod is the free tier, so there is nothing to cancel.
    await expect(page.getByRole('button', { name: 'Cancel subscription' })).toHaveCount(0);
    await expect(page.getByRole('button', { name: 'Current plan' })).toHaveCount(1);
  });

  test('falls back to generic copy while the subscription is still loading', async ({
    page,
  }) => {
    await signedIn(page);
    // Hold the subscription request, then abort it, so the pre-load branch is
    // observable without leaving a request pending at context teardown.
    await page.route(
      'https://localhost:8000/billing/api/v1/billing/subscription/**',
      async (route) => {
        await new Promise((resolve) => setTimeout(resolve, 2000));
        await route.abort();
      }
    );
    await page.goto('/billing');

    await expect(
      page.getByText('Pick the plan that fits how you watch.')
    ).toBeVisible();
  });
});

test.describe('/billing — payment provider returns', () => {
  test('thanks a viewer who paid and links back to the plans', async ({ page }) => {
    await signedIn(page);
    await page.goto('/billing/success');
    await expect(page.getByRole('heading', { level: 1, name: 'Thanks for paying' })).toBeVisible();
    await expect(page.getByRole('link', { name: 'See your plan' })).toHaveAttribute('href', '/billing');
  });

  test('tells a viewer who backed out that nothing was charged', async ({ page }) => {
    await signedIn(page);
    await page.goto('/billing/cancel');
    await expect(page.getByRole('heading', { level: 1, name: 'You left before paying' })).toBeVisible();
    await expect(page.getByText('Nothing was charged and your plan has not changed.')).toBeVisible();
    await expect(page.getByRole('link', { name: 'Back to plans' })).toHaveAttribute('href', '/billing');
  });
});

test.describe('/billing — current plan', () => {
  const answer = async (page: import('@playwright/test').Page, status: number) => {
    await signedIn(page);
    await page.route('**/billing/api/v1/billing/subscription/**', (route) =>
      route.fulfill({ status, contentType: 'application/json', body: '{"detail":"x"}' }),
    );
    await page.goto('/billing');
  };

  test('shows the free plan to a viewer with no subscription record', async ({ page }) => {
    await answer(page, 404);
    await expect(page.getByRole('button', { name: 'Current plan' })).toBeDisabled();
    await expect(page.getByText(/You are on the\s+Free\s+plan/)).toBeVisible();
    await expect(page.getByText(/couldn’t load your current plan/)).toHaveCount(0);
  });

  test('says so when the plan cannot be read', async ({ page }) => {
    await answer(page, 500);
    await expect(page.getByText(/couldn’t load your current plan/)).toBeVisible({ timeout: 20_000 });
  });
});

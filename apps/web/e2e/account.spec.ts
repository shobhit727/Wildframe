/**
 * Account settings — `/account`.
 *
 * Four tabs (Profile, Subscription, Preferences, Devices), each backed by a
 * different user-service / billing-service endpoint.
 */
import {
  test,
  expect,
  anonymous,
  signedIn,
  expectRedirectedToLogin,
  VIEWER,
} from './fixtures';

test.describe('/account — gate', () => {
  test('sends an anonymous visitor to the sign-in form', async ({ page }) => {
    await anonymous(page);
    await page.goto('/account');
    await expectRedirectedToLogin(page);
  });
});

test.describe('/account — profile tab', () => {
  test.beforeEach(async ({ page }) => {
    await signedIn(page);
    await page.goto('/account');
    await expect(page.getByRole('heading', { level: 1, name: 'Account' })).toBeVisible();
  });

  test('shows the signed-in identity and the four tab triggers', async ({ page }) => {
    await expect(
      page.getByRole('heading', { level: 2, name: 'Ada Lovelace' })
    ).toBeVisible();
    await expect(page.getByText(VIEWER.email)).toBeVisible();
    await expect(page.getByText('Email verified')).toBeVisible();

    for (const tab of ['Profile', 'Subscription', 'Preferences', 'Devices']) {
      await expect(page.getByRole('tab', { name: tab })).toBeVisible();
    }
  });

  test('renders the profile metadata grid from user-service', async ({ page }) => {
    await expect(page.getByText('Country', { exact: true })).toBeVisible();
    await expect(page.getByText('New Zealand', { exact: true })).toBeVisible();
    await expect(page.getByText('Language', { exact: true })).toBeVisible();
    await expect(page.getByText('Member since', { exact: true })).toBeVisible();
    await expect(page.getByText('Phone number', { exact: true })).toBeVisible();
    await expect(page.getByText('Bio', { exact: true })).toBeVisible();
  });

  test('switches into edit mode and saves the profile', async ({ page }) => {
    const save = page.getByRole('button', { name: 'Save' });
    await expect(save).toHaveCount(0);

    await page.getByRole('button', { name: 'Edit' }).click();
    await expect(save).toBeVisible();
    await expect(page.getByRole('button', { name: 'Cancel' })).toBeVisible();

    // Edit a field before saving: `handleSaveProfile` deliberately returns
    // early with "No profile changes to save" when nothing changed, so a
    // no-op save never shows "Profile updated". Exercise the real path.
    await page.locator('#profile-bio').fill('Updated bio for the E2E suite');

    await save.click();
    await expect(page.getByText('Profile updated')).toBeVisible();
  });
});

test.describe('/account — subscription tab', () => {
  test.beforeEach(async ({ page }) => {
    await signedIn(page);
    await page.goto('/account');
    await page.getByRole('tab', { name: 'Subscription' }).click();
  });

  test('shows the active tier, price and plan benefits', async ({ page }) => {
    await expect(page.getByRole('heading', { level: 2, name: 'Premium' })).toBeVisible();
    await expect(page.getByText('active', { exact: true })).toBeVisible();
    await expect(page.getByText('$7.99', { exact: false })).toBeVisible();
    await expect(page.getByText(/Watch without ads/)).toBeVisible();
  });

  test('links onward to the billing plan picker', async ({ page }) => {
    const changePlan = page.getByRole('link', { name: /Change plan/ });
    await expect(changePlan).toHaveAttribute('href', '/billing');
  });
});

test.describe('/account — preferences tab', () => {
  test('lists the one setting something acts on and flips it through the API', async ({ page }) => {
    await signedIn(page);
    await page.goto('/account');
    await page.getByRole('tab', { name: 'Preferences' }).click();

    await expect(page.getByText('Autoplay next episode', { exact: true })).toBeVisible();
    await expect(page.getByRole('switch')).toHaveCount(1);
    for (const gone of ['Auto-advance', 'Show subtitles', 'Allow mature content', 'Email notifications']) {
      await expect(page.getByText(gone, { exact: true })).toHaveCount(0);
    }

    // `autoplay_next_episode` is false in the fixture, so one click enables it.
    const toggle = page.getByRole('switch', { name: 'Toggle Autoplay next episode' });
    await expect(toggle).toHaveAttribute('aria-checked', 'false');
    await toggle.click();
    await expect(page.getByText('Autoplay next episode turned on')).toBeVisible();
  });
});

test.describe('/account — devices tab', () => {
  test('lists the registered device with its trust badges', async ({ page }) => {
    await signedIn(page);
    await page.goto('/account');
    await page.getByRole('tab', { name: 'Devices' }).click();

    await expect(page.getByText('Living Room TV', { exact: true })).toBeVisible();
    await expect(page.getByText('Active', { exact: true })).toBeVisible();
    await expect(page.getByText('Trusted', { exact: true })).toBeVisible();
  });

  test('removes a device by really calling DELETE on it', async ({ page }) => {
    await signedIn(page);
    const deletes: string[] = [];
    page.on('request', (r) => {
      if (r.method() === 'DELETE' && r.url().includes('/users/api/v1/devices/')) deletes.push(r.url());
    });
    await page.goto('/account');
    await page.getByRole('tab', { name: 'Devices' }).click();

    await page.getByRole('button', { name: 'Remove Living Room TV' }).click();

    await expect(page.getByText('Device removed')).toBeVisible();
    expect(deletes).toHaveLength(1);
    expect(deletes[0]).toMatch(/\/users\/api\/v1\/devices\/e2e-device-0001$/);
  });

  test('shows the empty-state copy when no devices are registered', async ({ page }) => {
    await signedIn(page, { user: { ...VIEWER, id: 'e2e-user-deviceless' } });
    // Registered after the catch-all so this override wins.
    await page.route(
      'https://localhost:8000/users/api/v1/devices/**',
      (route) => route.fulfill({ status: 200, contentType: 'application/json', body: '[]' })
    );

    await page.goto('/account');
    await page.getByRole('tab', { name: 'Devices' }).click();

    await expect(
      page.getByText('No devices are registered to this account.')
    ).toBeVisible();
  });
});

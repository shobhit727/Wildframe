// covers-web: /verify-email | journey
import AxeBuilder from '@axe-core/playwright';
import { test, expect, anonymous } from './fixtures';

test.describe('Link from the verification mail — /verify-email', () => {
  test('confirms the address, drops the secret from the address bar and passes axe', async ({ page }) => {
    await anonymous(page);
    const sent: unknown[] = [];
    await page.route('**/auth/api/v1/auth/verify-email', async (route) => {
      if (route.request().method() === 'POST') sent.push(route.request().postDataJSON());
      await route.fulfill({
        json: { message: 'Email verified successfully' },
        headers: {
          'Access-Control-Allow-Origin': 'https://localhost:3000',
          'Access-Control-Allow-Credentials': 'true',
          'Access-Control-Allow-Headers': '*',
        },
      });
    });

    await page.goto('/verify-email#token=secret-from-the-mail-0123456789');

    await expect(page.getByRole('heading', { name: 'Address confirmed' })).toBeVisible();
    expect(sent).toEqual([{ token: 'secret-from-the-mail-0123456789' }]);
    expect(page.url()).toMatch(/\/verify-email$/);
    const { violations } = await new AxeBuilder({ page }).analyze();
    expect(violations).toEqual([]);
  });
});

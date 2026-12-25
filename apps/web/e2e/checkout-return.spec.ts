/**
 * The pages the payment provider returns a viewer to, with an accessibility
 * scan of each (mocked gateway; the real-stack journey is in e2e-real/).
 */
import AxeBuilder from '@axe-core/playwright';
import { test, expect, signedIn } from './fixtures';

test.describe('Checkout return pages', () => {
  test('/billing/success thanks the viewer and passes axe', async ({ page }) => {
    await signedIn(page);
    await page.goto('/billing/success');

    await expect(page.getByRole('heading', { level: 1, name: 'Thanks for paying' })).toBeVisible();
    const { violations } = await new AxeBuilder({ page }).analyze();
    expect(violations).toEqual([]);
  });

  test('/billing/cancel says nothing was charged and passes axe', async ({ page }) => {
    await signedIn(page);
    await page.goto('/billing/cancel');

    await expect(page.getByRole('heading', { level: 1, name: 'You left before paying' })).toBeVisible();
    const { violations } = await new AxeBuilder({ page }).analyze();
    expect(violations).toEqual([]);
  });
});

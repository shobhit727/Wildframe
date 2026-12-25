/**
 * Checkout return journey against a running stack: no mocks. A new synthetic
 * viewer signs up, signs in and lands on each page the payment provider returns
 * to. Run: npx playwright test -c playwright.real.config.ts
 */
import { test, expect } from '@playwright/test';
import { signUpAndSignIn } from './session';

test('a signed-in viewer returns from checkout and gets back to the plans', async ({ page }) => {
  await signUpAndSignIn(page);

  await page.goto('/billing/success');
  await expect(page.getByRole('heading', { level: 1, name: 'Thanks for paying' })).toBeVisible();
  await page.getByRole('link', { name: 'See your plan' }).click();
  await expect(page.getByRole('heading', { level: 1, name: 'Choose your plan' })).toBeVisible();

  await page.goto('/billing/cancel');
  await expect(page.getByRole('heading', { level: 1, name: 'You left before paying' })).toBeVisible();
  await page.getByRole('link', { name: 'Back to plans' }).click();
  await expect(page.getByRole('heading', { level: 1, name: 'Choose your plan' })).toBeVisible();
});

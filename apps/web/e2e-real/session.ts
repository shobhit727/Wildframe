import { expect, type Page } from '@playwright/test';

/** Register a throwaway viewer through the UI, then sign in. */
export async function signUpAndSignIn(page: Page): Promise<void> {
  const email = `e2e-web-${Date.now()}-${Math.floor(Math.random() * 1e6)}@example.com`;
  const password = 'SecurePass123!';

  await page.goto('/signup');
  await page.getByLabel('First name', { exact: true }).fill('E2E');
  await page.getByLabel('Last name', { exact: true }).fill('Web');
  await page.getByLabel('Email', { exact: true }).fill(email);
  await page.getByLabel('Password', { exact: true }).fill(password);
  await page.getByLabel('Confirm password', { exact: true }).fill(password);
  await page.getByRole('button', { name: 'Create account', exact: true }).click();
  await expect(page).toHaveURL(/\/login$/);

  await page.getByLabel('Email', { exact: true }).fill(email);
  await page.getByLabel('Password', { exact: true }).fill(password);
  await page.getByRole('button', { name: 'Sign in', exact: true }).click();
  await expect(page).toHaveURL(/\/browse$/);
}

/** Lighthouse CI sign-in step: registers a throwaway viewer and signs in. */
let signedIn = false;

module.exports = async (browser, { url }) => {
  if (signedIn) return;
  const origin = new URL(url).origin;
  const email = `e2e-lh-${Date.now()}@example.com`;
  const password = 'SecurePass123!';
  const page = await browser.newPage();

  await page.goto(`${origin}/signup`, { waitUntil: 'networkidle0', timeout: 180000 });
  await page.type('#firstName', 'E2E');
  await page.type('#lastName', 'Lighthouse');
  await page.type('#email', email);
  await page.type('#password', password);
  await page.type('#confirmPassword', password);
  await page.click('button[type=submit]');
  await page.waitForFunction(() => location.pathname === '/login', { timeout: 180000 });

  await page.type('#email', email);
  await page.type('#password', password);
  await page.click('button[type=submit]');
  await page.waitForFunction(() => location.pathname === '/browse', { timeout: 180000 });
  await page.close();
  signedIn = true;
};

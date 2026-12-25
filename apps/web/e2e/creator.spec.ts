/**
 * Creator workspace — `/creator`.
 *
 * The creator catalogue is protected at the same request boundary as the
 * viewer catalogue, so anonymous navigation must redirect before page content
 * is rendered.
 */
import {
  test,
  expect,
  anonymous,
  signedIn,
  expectRedirectedToLogin,
  MOVIES,
  SHOWS,
} from './fixtures';

const CATALOG_TOTAL = MOVIES.length + SHOWS.length;

test.describe('/creator — gate', () => {
  test('sends an anonymous visitor to the sign-in form', async ({ page }) => {
    await anonymous(page);
    await page.goto('/creator');
    await expectRedirectedToLogin(page);
  });
});

test.describe('/creator — workspace', () => {
  test('renders the published-titles page with its count line', async ({ page }) => {
    await signedIn(page);
    await page.goto('/creator');

    await expect(
      page.getByRole('heading', { level: 1, name: 'Published titles' })
    ).toBeVisible();
    await expect(
      page.getByText(
        `${MOVIES.length} films and ${SHOWS.length} series`,
        { exact: false }
      )
    ).toBeVisible();
    // Publishing is not part of the web client: nothing is promised.
    await expect(page.getByText(/coming soon/i)).toHaveCount(0);
    await expect(page.getByRole('button', { name: /upload/i })).toHaveCount(0);
  });

  test('does not render creator content before the session is established', async ({ page }) => {
    await anonymous(page);
    await page.goto('/creator');

    await expect(page).toHaveURL(/\/login$/);
    await expect(page.getByRole('heading', { level: 1, name: 'Sign in' })).toBeVisible();
    // A protected route must redirect before its catalogue can reach the browser.
    await expect(page.getByText('Published titles')).toHaveCount(0);
  });

  test('links every catalogue card to its watch route', async ({ page }) => {
    await signedIn(page);
    await page.goto('/creator');

    for (const movie of MOVIES) {
      const card = page.locator(`a[href="/watch/${movie.id}"]`);
      await expect(card).toHaveCount(1);
      await expect(card).toContainText(movie.title);
    }
    expect(CATALOG_TOTAL).toBe(MOVIES.length + SHOWS.length);
    await expect(page.locator('main a[href^="/watch/"]')).toHaveCount(CATALOG_TOTAL);
  });

  test('asks the catalogue only for published titles', async ({ page }) => {
    const queries: string[] = [];
    page.on('request', (r) => {
      if (r.url().includes('/content/api/v1/content?')) queries.push(r.url());
    });
    await signedIn(page);
    await page.goto('/creator');
    await expect(page.locator('main a[href^="/watch/"]').first()).toBeVisible();

    expect(queries.length).toBeGreaterThan(0);
    for (const q of queries) expect(q).toContain('status=published');
  });

  test('reports a catalogue outage instead of rendering an empty grid', async ({ page }) => {
    await signedIn(page, { failAll: true });
    await page.goto('/creator');

    await expect(
      page.getByRole('heading', { level: 3, name: 'The catalogue didn’t load' })
    ).toBeVisible({ timeout: 20_000 });
    await expect(page.getByRole('button', { name: 'Try again' })).toBeVisible();
    await expect(page.locator('main a[href^="/watch/"]')).toHaveCount(0);
  });

  test('shows the empty-catalogue message when the gateway returns nothing', async ({
    page,
  }) => {
    await signedIn(page, { content: [] });
    await page.goto('/creator');

    await expect(page.getByRole('heading', { level: 3, name: 'Nothing published yet' })).toBeVisible();
    await expect(page.getByText('Titles appear here as soon as they go live.')).toBeVisible();
  });
});

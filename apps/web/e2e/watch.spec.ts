/**
 * Playback detail surface — `/watch/[id]`.
 *
 * This is the route the old `content.spec.ts` meant to cover when it visited
 * `/content/1` (which does not exist).
 */
import {
  test,
  expect,
  anonymous,
  signedIn,
  expectRedirectedToLogin,
  MOVIE_ID,
  SHOW_ID,
} from './fixtures';

test.describe('/watch/[id] — gate', () => {
  test('sends an anonymous visitor to the sign-in form', async ({ page }) => {
    await anonymous(page);
    await page.goto(`/watch/${MOVIE_ID}`);
    await expectRedirectedToLogin(page);
  });
});

test.describe('/watch/[id] — movie', () => {
  test.beforeEach(async ({ page }) => {
    await signedIn(page);
    await page.goto(`/watch/${MOVIE_ID}`);
  });

  test('shows the title, kind, year, runtime, certificate and audience score', async ({ page }) => {
    await expect(
      page.getByRole('heading', { level: 1, name: 'Nightfall Protocol' })
    ).toBeVisible();
    const facts = page.locator('h1 + p, h1 ~ p').filter({ hasText: 'audience score' }).first();
    await expect(facts).toContainText('Film');
    await expect(facts).toContainText('2024');
    await expect(facts).toContainText('1h 58m');
    await expect(facts).toContainText('PG-13');
    await expect(facts).toContainText('84% audience score');
    await expect(page.getByText(/% match/i)).toHaveCount(0);
  });

  test('shows the synopsis and the genres', async ({ page }) => {
    await expect(
      page.getByText('A courier races a dying city to hand off a single reel of film.')
    ).toBeVisible();
    await expect(page.locator('p.text-muted', { hasText: /^Thriller$/ })).toBeVisible();
  });

  test('says so when a test video stands in for a title with no packaged media', async ({
    page,
  }) => {
    await expect(
      page.getByRole('note').filter({
        hasText: 'This title’s video isn’t available yet, so a test video is playing in its place.',
      })
    ).toBeVisible();
  });

  test('recommends similar titles but never the one being watched', async ({ page }) => {
    await expect(
      page.getByRole('heading', { level: 2, name: 'More to watch' })
    ).toBeVisible();

    // Similar content excludes the current id, so the watched title must not
    // appear in its own carousel.
    await expect(page.locator(`a[href="/watch/${MOVIE_ID}"]`)).toHaveCount(0);
    await expect(page.locator(`a[href="/watch/wf-movie-lantern"]`)).toHaveCount(1);
    await expect(page.locator(`a[href="/watch/${SHOW_ID}"]`)).toHaveCount(1);
  });

  test('navigates back to browse', async ({ page }) => {
    const back = page.getByRole('link', { name: 'Back to Browse' });
    await expect(back).toHaveCount(1);

    await back.click();
    await expect(page).toHaveURL(/\/browse$/);
    await expect(
      page.getByRole('heading', { level: 2, name: 'Trending', exact: true })
    ).toBeVisible();
  });

  test('toggles the title in and out of My List', async ({ page }) => {
    const toggle = page.getByRole('button', { name: 'Add to My List' });
    await expect(toggle).toHaveAttribute('aria-pressed', 'false');

    await toggle.click();
    await expect(page.getByText('Added to My List')).toBeVisible();
    await expect(page.getByRole('button', { name: 'In My List' })).toHaveAttribute('aria-pressed', 'true');

    await page.getByRole('button', { name: 'In My List' }).click();
    await expect(page.getByText('Removed from My List')).toBeVisible();
    await expect(page.getByRole('button', { name: 'Add to My List' })).toHaveAttribute('aria-pressed', 'false');
  });
});

test.describe('/watch/[id] — series', () => {
  test('lists the season and its episodes', async ({ page }) => {
    await signedIn(page);
    await page.goto(`/watch/${SHOW_ID}`);

    await expect(
      page.getByRole('heading', { level: 1, name: 'Meridian Station' })
    ).toBeVisible();
    // One season: a heading, no selector.
    await expect(page.getByRole('heading', { level: 2, name: 'Season 1' })).toBeVisible();
    await expect(page.getByRole('combobox', { name: 'Season' })).toHaveCount(0);
    await expect(
      page.getByRole('button', { name: /Episode 1: Departure Board/ })
    ).toBeVisible();
    await expect(
      page.getByRole('button', { name: /Episode 2: Sleeper Car/ })
    ).toBeVisible();
  });

  test('shows the season and episode number once an episode is selected', async ({ page }) => {
    await signedIn(page);
    await page.goto(`/watch/${SHOW_ID}`);

    await page.getByRole('button', { name: /Episode 2: Sleeper Car/ }).click();

    await expect(page.getByText('Season 1, episode 2')).toBeVisible();
    await expect(page.getByRole('button', { name: /Episode 2: Sleeper Car/ })).toHaveAttribute('aria-current', 'true');
  });

  test('offers a season select for a show with several seasons', async ({ page }) => {
    await signedIn(page);
    await page.route(`**/content/api/v1/content/${SHOW_ID}/seasons`, (route) =>
      route.fulfill({
        status: 200,
        contentType: 'application/json',
        body: JSON.stringify([1, 2].map((n) => ({
          id: `wf-season-${n}`,
          season_number: n,
          title: `Season ${n}`,
          episode_count: 1,
          episodes: [{
            id: `wf-s${n}-ep-1`,
            episode_number: 1,
            title: n === 1 ? 'Departure Board' : 'Night Service',
            duration_minutes: 45,
            release_date: '2023-01-01',
          }],
        }))),
      })
    );
    await page.goto(`/watch/${SHOW_ID}`);

    const select = page.getByRole('combobox', { name: 'Season' });
    await expect(select).toBeVisible();
    await expect(page.getByRole('heading', { level: 2, name: 'Episodes' })).toBeVisible();
    await expect(page.getByRole('button', { name: /Episode 1: Departure Board/ })).toBeVisible();

    await select.selectOption({ label: 'Season 2' });

    await expect(page.getByRole('button', { name: /Episode 1: Night Service/ })).toBeVisible();
    await expect(page.getByRole('button', { name: /Departure Board/ })).toHaveCount(0);
  });
});

test.describe('/watch/[id] — unknown id', () => {
  test('renders the player shell without inventing content', async ({ page }) => {
    await signedIn(page);
    await page.goto('/watch/wf-movie-does-not-exist');

    // No title block, so no h1 and no "More Like This" carousel — the page
    // must not fall back to some other title's data.
    await expect(page.getByRole('heading', { level: 1 })).toHaveCount(0);
    await expect(
      page.getByRole('heading', { level: 2, name: 'More to watch' })
    ).toHaveCount(0);
    await expect(page.getByRole('link', { name: 'Back to Browse' }).first()).toBeVisible();
  });
});

test.describe('/watch/[id] — no plan', () => {
  test('says a plan is needed, links to the plans and starts no playback', async ({ page }) => {
    await signedIn(page);
    await page.route('**/billing/api/v1/billing/subscription/**', (route) =>
      route.fulfill({ status: 404, contentType: 'application/json', body: '{"detail":"x"}' }),
    );
    let sessions = 0;
    page.on('request', (r) => {
      if (r.method() === 'POST' && r.url().includes('playback-sessions')) sessions += 1;
    });
    await page.goto(`/watch/${MOVIE_ID}`);

    await expect(page.getByRole('heading', { name: 'You need a plan to watch this' })).toBeVisible();
    await expect(page.getByRole('link', { name: 'See plans' })).toHaveAttribute('href', '/billing');
    await expect(page.locator('video')).toHaveCount(0);
    expect(sessions).toBe(0);
  });
});

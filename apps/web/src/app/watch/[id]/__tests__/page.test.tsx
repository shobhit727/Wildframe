import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, screen, waitFor, within } from '@testing-library/react';

import WatchPage from '@/app/watch/[id]/page';
import { API_BASE_URL, DEMO_HLS_URL } from '@/api/client';
import { useAuthStore } from '@/stores/auth';
import {
  renderWithQuery,
  makeBackendContent,
  makeBackendSeason,
  makeBackendEpisode,
  makePlaybackSession,
  makeUser,
} from '@/__tests__/app-helpers';

const { apiClient } = vi.hoisted(() => ({
  apiClient: {
    getContentById: vi.fn(),
    getSeasons: vi.fn(),
    getContentList: vi.fn(),
    startPlaybackSession: vi.fn(),
    getManifestForEpisode: vi.fn(),
    getPreferences: vi.fn(),
    getSubscription: vi.fn(),
  },
}));

vi.mock('@/api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/client')>();
  return { ...actual, apiClient };
});

// The real player pulls in hls.js/dashjs and owns a <video> element; the page
// only needs to know it received a stream URL, so a stub keeps the test focused
// on the page's own behaviour.
vi.mock('@/components/player/VideoPlayer', () => ({
  VideoPlayer: ({
    title,
    src,
    autoPlay,
    onEnded,
  }: {
    title?: string;
    src?: string;
    autoPlay?: boolean;
    onEnded?: () => void;
  }) => (
    <div data-testid="video-player" data-src={src ?? ''} data-autoplay={String(!!autoPlay)}>
      {title ?? 'untitled'}
      <button type="button" onClick={onEnded}>
        finish playback
      </button>
    </div>
  ),
}));

const push = vi.fn();

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push, replace: vi.fn(), refresh: vi.fn() }),
  usePathname: () => '/watch/c-1',
  useParams: () => ({ id: 'c-1' }),
  useSearchParams: () => new URLSearchParams(),
}));

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() },
}));

const MOVIE = makeBackendContent({ id: 'c-1', title: 'Neon Drift', content_type: 'movie' });
const SHOW = makeBackendContent({
  id: 'c-1',
  title: 'Orbital Drift',
  content_type: 'series',
  duration_minutes: 45,
  genres: [makeBackendContent().genres[0], { id: 'g-2', name: 'thriller', slug: 'thriller' }],
});
const SIMILAR = makeBackendContent({ id: 'c-9', title: 'Solar Winter' });

const LIST_KEY = 'wildframe_my_list:u-1';
const PLAYBACK_PATH = '/api/v1/playback/sess-1/99/sig/master.m3u8';
const PLAYBACK_URL = `${API_BASE_URL}/streaming${PLAYBACK_PATH}`;

function sessionWithoutMedia() {
  apiClient.startPlaybackSession.mockResolvedValue(makePlaybackSession());
}

/** An axios-shaped refusal from streaming-service. */
function refusal(status: number) {
  return Object.assign(new Error(`streaming ${status}`), { response: { status } });
}

/** Structural query: see the note in the browse page test. */
function similarHrefs(): string[] {
  return Array.from(document.querySelectorAll('a[href^="/watch/"]')).map((a) =>
    a.getAttribute('href') as string,
  );
}

/** Wait until the playback session has resolved and the detail view is up. */
async function waitForPlayer(): Promise<void> {
  await screen.findByTestId('video-player');
}

beforeEach(() => {
  push.mockReset();
  for (const fn of Object.values(apiClient)) fn.mockReset();
  localStorage.clear();

  apiClient.getContentById.mockResolvedValue(MOVIE);
  apiClient.getSeasons.mockResolvedValue([]);
  apiClient.getContentList.mockResolvedValue([SIMILAR]);
  apiClient.startPlaybackSession.mockResolvedValue(
    makePlaybackSession({ playback_url: PLAYBACK_PATH }),
  );
  vi.unstubAllEnvs();
  apiClient.getManifestForEpisode.mockResolvedValue(null);
  apiClient.getPreferences.mockResolvedValue({ autoplay_next_episode: false });

  useAuthStore.setState({
    user: makeUser(),
    token: 'tok',
    isAuthenticated: true,
    isLoading: false,
  });
});

describe('WatchPage (/watch/[id])', () => {
  describe('authentication', () => {
    it('redirects a signed-out visitor and starts no session', async () => {
      useAuthStore.setState({ user: null, token: null, isAuthenticated: false });

      renderWithQuery(<WatchPage />);

      await waitFor(() => expect(push).toHaveBeenCalledWith('/login'));
      // Opening a playback session without a user would create an orphaned
      // streaming-service row on every bot visit.
      expect(apiClient.startPlaybackSession).not.toHaveBeenCalled();
    });

    it('renders an explanatory sign-in prompt when signed out', async () => {
      useAuthStore.setState({ user: null, token: null, isAuthenticated: false });

      renderWithQuery(<WatchPage />);

      expect(await screen.findByRole('heading', { name: 'Sign in to watch' })).toBeInTheDocument();
      expect(screen.getByText('Sign in to start playback and access this title.')).toBeInTheDocument();

      const signIn = screen.getByRole('link', { name: 'Sign in' });
      expect(signIn).toHaveAttribute('href', '/login');
      expect(screen.queryByText('Starting playback...')).toBeNull();
    });

    it('keeps the sign-in link usable when the redirect is a no-op', async () => {
      useAuthStore.setState({ user: null, token: null, isAuthenticated: false });
      push.mockImplementation(() => {});

      renderWithQuery(<WatchPage />);

      const signIn = await screen.findByRole('link', { name: 'Sign in' });
      expect(signIn).toHaveAttribute('href', '/login');
      expect(push).toHaveBeenCalledWith('/login');
      expect(apiClient.startPlaybackSession).not.toHaveBeenCalled();
    });
  });

  describe('playback session', () => {
    it('shows a starting state until the session resolves', () => {
      apiClient.startPlaybackSession.mockReturnValue(new Promise(() => {}));

      renderWithQuery(<WatchPage />);

      expect(screen.getByText('Starting playback...')).toBeInTheDocument();
      expect(screen.queryByTestId('video-player')).toBeNull();
    });

    it('opens a session for the current user, content and web player', async () => {
      renderWithQuery(<WatchPage />);
      await waitForPlayer();

      expect(apiClient.startPlaybackSession).toHaveBeenCalledWith({
        user_id: 'u-1',
        content_id: 'c-1',
        episode_id: undefined,
        device_id: 'web-player',
      });
    });

    it('mounts the player once the session resolves', async () => {
      renderWithQuery(<WatchPage />);

      expect(await screen.findByTestId('video-player')).toBeInTheDocument();
      expect(screen.queryByText('Starting playback...')).toBeNull();
    });

    it('points the player at the playlist the session grants', async () => {
      renderWithQuery(<WatchPage />);
      await waitForPlayer();

      expect(screen.getByTestId('video-player')).toHaveAttribute('data-src', PLAYBACK_URL);
      expect(screen.queryByRole('note')).toBeNull();
    });

    it('says so, and never plays the demo stream, when there is no media', async () => {
      sessionWithoutMedia();

      renderWithQuery(<WatchPage />);

      expect(await screen.findByRole('alert')).toHaveTextContent(
        'This title is not available to play yet.',
      );
      expect(screen.queryByTestId('video-player')).toBeNull();
    });

    it('uses the labelled demo stream for missing media in development only', async () => {
      vi.stubEnv('NODE_ENV', 'development');
      sessionWithoutMedia();

      renderWithQuery(<WatchPage />);
      await waitForPlayer();

      expect(screen.getByTestId('video-player')).toHaveAttribute('data-src', DEMO_HLS_URL);
      expect(screen.getByRole('note')).toHaveTextContent(/test video is playing/);
    });

    it('tells a viewer streaming turns away for payment how to get a plan', async () => {
      apiClient.startPlaybackSession.mockRejectedValue(refusal(402));
      apiClient.getSubscription.mockResolvedValue(null);

      renderWithQuery(<WatchPage />);

      expect(await screen.findByRole('alert')).toHaveTextContent(
        'You need a plan, or to buy this title, to watch it.',
      );
      expect(screen.getByRole('link', { name: 'See plans' })).toHaveAttribute('href', '/billing');
      expect(screen.queryByTestId('video-player')).toBeNull();
    });

    it.each([
      [404, 'This title is not available.'],
      [451, 'This title is not available in your country.'],
      [503, 'Playback is not available right now. Please try again.'],
    ])('explains a %i from streaming in place', async (status, message) => {
      apiClient.startPlaybackSession.mockRejectedValue(refusal(status));

      renderWithQuery(<WatchPage />);

      expect(await screen.findByRole('alert')).toHaveTextContent(message);
      expect(push).not.toHaveBeenCalled();
    });
  });

  describe('movie detail', () => {
    it('shows the title, description and genres', async () => {
      renderWithQuery(<WatchPage />);
      await waitForPlayer();

      expect(
        await screen.findByRole('heading', { level: 1, name: 'Neon Drift' }),
      ).toBeInTheDocument();
      expect(
        screen.getByText('A courier outruns a corporate drone across a flooded megacity.'),
      ).toBeInTheDocument();
      expect(screen.getByText('sci-fi')).toBeInTheDocument();
    });

    it('shows the year, runtime and maturity badges', async () => {
      renderWithQuery(<WatchPage />);
      await waitForPlayer();

      await screen.findByRole('heading', { level: 1, name: 'Neon Drift' });
      expect(screen.getAllByText('2024').length).toBeGreaterThan(0);
      expect(screen.getAllByText('1h 58m').length).toBeGreaterThan(0);
      expect(screen.getAllByText('PG-13').length).toBeGreaterThan(0);
    });

    it('shows the 0-100 audience score as an audience score, not a match', async () => {
      expect(MOVIE.audience_score).toBe(87);
      renderWithQuery(<WatchPage />);
      await waitForPlayer();

      expect(await screen.findByText('87% audience score')).toBeInTheDocument();
      expect(screen.queryByText(/Match/)).toBeNull();
    });

    it('keeps a low audience score low', async () => {
      apiClient.getContentById.mockResolvedValue(
        makeBackendContent({ id: 'c-1', title: 'Neon Drift', audience_score: 1 }),
      );

      renderWithQuery(<WatchPage />);
      await waitForPlayer();

      expect(await screen.findByText('1% audience score')).toBeInTheDocument();
    });

    it('can be added to My List and shows that it is saved', async () => {
      renderWithQuery(<WatchPage />);
      await waitForPlayer();

      const button = await screen.findByRole('button', { name: 'Add to My List' });
      expect(button).toHaveAttribute('aria-pressed', 'false');
      fireEvent.click(button);

      expect(await screen.findByRole('button', { name: 'In My List' })).toHaveAttribute('aria-pressed', 'true');
    });

    it('omits the episode list for a movie', async () => {
      renderWithQuery(<WatchPage />);
      await waitForPlayer();
      await screen.findByRole('heading', { level: 1, name: 'Neon Drift' });

      expect(screen.queryByText(/^Episodes$/)).toBeNull();
      expect(apiClient.getSeasons).not.toHaveBeenCalled();
    });

    it('passes the resolved title to the player', async () => {
      renderWithQuery(<WatchPage />);
      await waitForPlayer();

      await waitFor(() => expect(screen.getByTestId('video-player')).toHaveTextContent('Neon Drift'));
    });
  });

  describe('series detail', () => {
    beforeEach(() => {
      apiClient.getContentById.mockResolvedValue(SHOW);
      apiClient.getSeasons.mockResolvedValue([makeBackendSeason()]);
    });

    it('titles a single season by its number and offers no season picker', async () => {
      renderWithQuery(<WatchPage />);
      await waitForPlayer();

      expect(
        await screen.findByRole('heading', { level: 2, name: 'Season 1' }),
      ).toBeInTheDocument();
      expect(screen.getByRole('button', { name: /Episode 1: Cold Start/ })).toBeInTheDocument();
      expect(screen.getByRole('button', { name: /Episode 2: Dead Reckoning/ })).toBeInTheDocument();
      expect(screen.queryByRole('combobox', { name: 'Season' })).toBeNull();
    });

    it('asks for an episode before one is chosen', async () => {
      sessionWithoutMedia();

      renderWithQuery(<WatchPage />);

      expect(await screen.findByRole('alert')).toHaveTextContent(
        'Choose an episode to start watching.',
      );
    });

    it('switches to a new session and names the season and episode', async () => {
      renderWithQuery(<WatchPage />);
      await waitForPlayer();
      await screen.findByRole('heading', { level: 2, name: 'Season 1' });

      fireEvent.click(screen.getByRole('button', { name: /Episode 2: Dead Reckoning/ }));

      expect(
        await screen.findByText('Season 1, episode 2'),
      ).toBeInTheDocument();
      expect(screen.getByRole('heading', { level: 1, name: 'Orbital Drift' })).toBeInTheDocument();
      await waitFor(() =>
        expect(apiClient.startPlaybackSession).toHaveBeenCalledWith(
          expect.objectContaining({ episode_id: 'ep-2' }),
        ),
      );
    });

    it('shows the starting state again while the new session is created', async () => {
      renderWithQuery(<WatchPage />);
      await waitForPlayer();
      await screen.findByRole('heading', { level: 2, name: 'Season 1' });

      let release: (() => void) | undefined;
      apiClient.startPlaybackSession.mockImplementationOnce(
        () => new Promise((resolve) => {
          release = () => resolve(makePlaybackSession({ id: 'sess-2', playback_url: PLAYBACK_PATH }));
        })
      );

      fireEvent.click(screen.getByRole('button', { name: /Episode 1: Cold Start/ }));

      // Without the re-entry guard the old video keeps playing the previous
      // episode while the new one is being negotiated.
      expect(await screen.findByText('Starting playback...')).toBeInTheDocument();
      release?.();
      await waitForPlayer();
    });

    it('joins every genre for the series', async () => {
      renderWithQuery(<WatchPage />);
      await waitForPlayer();

      expect(await screen.findByText('sci-fi, thriller')).toBeInTheDocument();
    });
  });

  describe('more to watch', () => {
    it('suggests other titles', async () => {
      renderWithQuery(<WatchPage />);
      await waitForPlayer();

      expect(await screen.findByRole('heading', { level: 2, name: 'More to watch' })).toBeInTheDocument();
      expect(similarHrefs()).toEqual(['/watch/c-9']);
    });

    it('never suggests the title already being watched', async () => {
      apiClient.getContentList.mockResolvedValue([SIMILAR, MOVIE]);

      renderWithQuery(<WatchPage />);
      await waitForPlayer();

      await screen.findByRole('heading', { level: 2, name: 'More to watch' });
      // Linking the current title into its own "More Like This" rail is a
      // dead end for the viewer.
      expect(similarHrefs()).toEqual(['/watch/c-9']);
    });

    it('omits the rail entirely when nothing else matches', async () => {
      apiClient.getContentList.mockResolvedValue([MOVIE]);

      renderWithQuery(<WatchPage />);
      await waitForPlayer();

      expect(screen.queryByRole('heading', { level: 2, name: 'More to watch' })).toBeNull();
    });
  });

  describe('my list', () => {
    const addButton = () => screen.findByRole('button', { name: /^(Add to|In) My List$/ });

    it('adds the title to the local watchlist', async () => {
      renderWithQuery(<WatchPage />);
      await waitForPlayer();

      fireEvent.click(await addButton());

      await waitFor(() =>
        expect(JSON.parse(localStorage.getItem(LIST_KEY) ?? '[]')).toEqual(['c-1']),
      );
    });

    it('removes a title that is already saved', async () => {
      localStorage.setItem(LIST_KEY, JSON.stringify(['c-1']));

      renderWithQuery(<WatchPage />);
      await waitForPlayer();

      const button = await addButton();
      expect(button).toHaveTextContent('In My List');
      fireEvent.click(button);

      await waitFor(() => expect(JSON.parse(localStorage.getItem(LIST_KEY) ?? '[]')).toEqual([]));
    });

    it('appends without dropping existing saves', async () => {
      localStorage.setItem(LIST_KEY, JSON.stringify(['c-9']));

      renderWithQuery(<WatchPage />);
      await waitForPlayer();

      fireEvent.click(await addButton());

      await waitFor(() =>
        expect(JSON.parse(localStorage.getItem(LIST_KEY) ?? '[]')).toEqual(['c-9', 'c-1']),
      );
    });

    it('does nothing for a signed-out viewer', async () => {
      useAuthStore.setState({ user: null, token: null, isAuthenticated: false });

      renderWithQuery(<WatchPage />);
      await waitFor(() => expect(push).toHaveBeenCalledWith('/login'));

      expect(localStorage.getItem(LIST_KEY)).toBeNull();
    });
  });

  describe('navigation', () => {
    it('offers a way back to browse', async () => {
      renderWithQuery(<WatchPage />);
      await waitForPlayer();

      expect(screen.getByRole('link', { name: /Back to Browse/ })).toHaveAttribute('href', '/browse');
    });
  });

  describe('failure paths', () => {
    it('still plays the stream when the content lookup fails', async () => {
      apiClient.getContentById.mockRejectedValue(new Error('content 500'));

      renderWithQuery(<WatchPage />);

      // A failed detail lookup must not block playback — the viewer gets the
      // stream, just without metadata.
      await waitForPlayer();
      expect(screen.queryByRole('heading', { level: 1 })).toBeNull();
      expect(screen.getByTestId('video-player')).toHaveAttribute('data-src', PLAYBACK_URL);
    });

    it('does not recover the metadata on its own after a failed lookup', async () => {
      apiClient.getContentById.mockRejectedValue(new Error('content 500'));

      renderWithQuery(<WatchPage />);
      await waitForPlayer();

      // Reported as a gap: the content query has no retry and nothing on the
      // page re-triggers it, so one transient content-service blip leaves the
      // viewer watching a titleless page until they navigate away and back.
      expect(screen.queryByRole('heading', { level: 1 })).toBeNull();
      expect(apiClient.getContentById).toHaveBeenCalledTimes(1);
    });
  });
});

describe('WatchPage seasons and autoplay', () => {
  const EP = (id: string, n: number, title: string) => makeBackendEpisode({ id, episode_number: n, title });
  const TWO_SEASONS = [
    makeBackendSeason({ id: 's-1', season_number: 1, episodes: [EP('ep-1', 1, 'Cold Start'), EP('ep-2', 2, 'Dead Reckoning')] }),
    makeBackendSeason({ id: 's-2', season_number: 2, episodes: [EP('ep-3', 1, 'Second Wind'), EP('ep-4', 2, 'Last Light')] }),
  ];

  beforeEach(() => {
    apiClient.getContentById.mockResolvedValue(SHOW);
    apiClient.getSeasons.mockResolvedValue(TWO_SEASONS);
  });

  const play = async (name: RegExp) => {
    await waitForPlayer();
    fireEvent.click(await screen.findByRole('button', { name }));
  };
  const finish = () => fireEvent.click(screen.getByRole('button', { name: 'finish playback' }));
  // The router mock hands out a new object per render, which re-runs the session
  // effect, so assert on which episodes were ever requested, not on call counts.
  const sessionEpisodes = () => [...new Set(apiClient.startPlaybackSession.mock.calls.map(([arg]) => arg.episode_id))];

  describe('season switching', () => {
    it('titles several seasons "Episodes" and offers a season picker', async () => {
      renderWithQuery(<WatchPage />);
      await waitForPlayer();

      expect(await screen.findByRole('heading', { level: 2, name: 'Episodes' })).toBeInTheDocument();
      const picker = screen.getByRole('combobox', { name: 'Season' });
      expect(within(picker).getAllByRole('option').map((o) => o.textContent)).toEqual(['Season 1', 'Season 2']);
    });

    it('shows the first season, then the chosen season’s episodes', async () => {
      renderWithQuery(<WatchPage />);
      await waitForPlayer();

      expect(await screen.findByRole('button', { name: /Episode 1: Cold Start/ })).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: /Second Wind/ })).toBeNull();

      fireEvent.change(screen.getByRole('combobox', { name: 'Season' }), { target: { value: '1' } });

      expect(await screen.findByRole('button', { name: /Episode 1: Second Wind/ })).toBeInTheDocument();
      expect(screen.queryByRole('button', { name: /Cold Start/ })).toBeNull();
    });

    it('starts the chosen season’s episode and labels it with that season', async () => {
      renderWithQuery(<WatchPage />);
      await waitForPlayer();
      fireEvent.change(await screen.findByRole('combobox', { name: 'Season' }), { target: { value: '1' } });
      fireEvent.click(await screen.findByRole('button', { name: /Episode 2: Last Light/ }));

      expect(await screen.findByText('Season 2, episode 2')).toBeInTheDocument();
      await waitFor(() => expect(sessionEpisodes()).toContain('ep-4'));
    });

    it('keeps the label of the season that is playing when the dropdown changes', async () => {
      renderWithQuery(<WatchPage />);
      await play(/Episode 2: Dead Reckoning/);
      expect(await screen.findByText('Season 1, episode 2')).toBeInTheDocument();

      fireEvent.change(await screen.findByRole('combobox', { name: 'Season' }), { target: { value: '1' } });

      expect(await screen.findByRole('button', { name: /Second Wind/ })).toBeInTheDocument();
      expect(screen.getByText('Season 1, episode 2')).toBeInTheDocument();
      expect(screen.queryByText('Season 2, episode 2')).toBeNull();
    });
  });

  describe('autoplay next episode', () => {
    beforeEach(() => {
      apiClient.getPreferences.mockResolvedValue({ autoplay_next_episode: true });
    });

    it('starts the next episode, by itself, when one ends', async () => {
      renderWithQuery(<WatchPage />);
      await play(/Episode 1: Cold Start/);
      await waitFor(() => expect(apiClient.getPreferences).toHaveBeenCalled());
      expect(screen.getByTestId('video-player')).toHaveAttribute('data-autoplay', 'false');

      await waitFor(() => expect(screen.getByRole('button', { name: 'finish playback' })).toBeInTheDocument());
      finish();

      await waitFor(() => expect(sessionEpisodes()).toEqual([undefined, 'ep-1', 'ep-2']));
      expect(await screen.findByText('Season 1, episode 2')).toBeInTheDocument();
      await waitForPlayer();
      expect(screen.getByTestId('video-player')).toHaveAttribute('data-autoplay', 'true');
    });

    it('carries on into the next season after the last episode of a season', async () => {
      renderWithQuery(<WatchPage />);
      await play(/Episode 2: Dead Reckoning/);
      await waitFor(() => expect(apiClient.getPreferences).toHaveBeenCalled());
      await screen.findByRole('button', { name: 'finish playback' });
      finish();

      expect(await screen.findByText('Season 2, episode 1')).toBeInTheDocument();
      await waitFor(() => expect(sessionEpisodes()).toContain('ep-3'));
    });

    it('stops after the last episode of the last season', async () => {
      renderWithQuery(<WatchPage />);
      await waitForPlayer();
      fireEvent.change(await screen.findByRole('combobox', { name: 'Season' }), { target: { value: '1' } });
      fireEvent.click(await screen.findByRole('button', { name: /Episode 2: Last Light/ }));
      await screen.findByText('Season 2, episode 2');
      await waitForPlayer();

      finish();

      await new Promise((r) => setTimeout(r, 50));
      expect(sessionEpisodes()).toEqual([undefined, 'ep-4']);
      expect(screen.getByText('Season 2, episode 2')).toBeInTheDocument();
    });

    it('does nothing when no episode has been chosen yet', async () => {
      renderWithQuery(<WatchPage />);
      await waitForPlayer();
      await waitFor(() => expect(apiClient.getPreferences).toHaveBeenCalled());

      finish();

      await new Promise((r) => setTimeout(r, 50));
      expect(sessionEpisodes()).toEqual([undefined]);
    });
  });

  it('does not start the next episode when the preference is off', async () => {
    apiClient.getPreferences.mockResolvedValue({ autoplay_next_episode: false });

    renderWithQuery(<WatchPage />);
    await play(/Episode 1: Cold Start/);
    await waitFor(() => expect(apiClient.getPreferences).toHaveBeenCalled());
    await screen.findByRole('button', { name: 'finish playback' });

    finish();

    await new Promise((r) => setTimeout(r, 50));
    expect(sessionEpisodes()).toEqual([undefined, 'ep-1']);
    expect(screen.getByText('Season 1, episode 1')).toBeInTheDocument();
  });

  it('does not autoplay an episode the viewer picked', async () => {
    apiClient.getPreferences.mockResolvedValue({ autoplay_next_episode: true });

    renderWithQuery(<WatchPage />);
    await play(/Episode 1: Cold Start/);
    await screen.findByText('Season 1, episode 1');
    await waitForPlayer();

    expect(screen.getByTestId('video-player')).toHaveAttribute('data-autoplay', 'false');
  });
});

describe('WatchPage when payment is needed', () => {
  beforeEach(() => {
    apiClient.getContentById.mockResolvedValue(SHOW);
    apiClient.getSeasons.mockResolvedValue([makeBackendSeason()]);
    apiClient.getSubscription.mockResolvedValue({ id: '', tier: 'avod', is_active: true });
  });

  it('tells an account without a plan that it needs one and plays nothing', async () => {
    apiClient.startPlaybackSession.mockRejectedValue(refusal(402));
    renderWithQuery(<WatchPage />);

    expect(await screen.findByRole('heading', { name: 'You need a plan to watch this' })).toBeInTheDocument();
    expect(await screen.findByText('You don’t have a plan yet.')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'See plans' })).toHaveAttribute('href', '/billing');
    expect(screen.queryByTestId('video-player')).toBeNull();
    for (const row of await screen.findAllByRole('button', { name: /Episode \d/ })) expect(row).toBeDisabled();
  });

  it('tells a subscriber that the title has to be bought', async () => {
    apiClient.startPlaybackSession.mockRejectedValue(refusal(402));
    apiClient.getSubscription.mockResolvedValue({ id: 's', tier: 'svod', is_active: true });
    renderWithQuery(<WatchPage />);

    expect(await screen.findByRole('heading', { name: 'You have to buy this title' })).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'See plans' })).toBeNull();
  });

  it('plays what streaming grants, such as a purchase, without a plan', async () => {
    apiClient.getContentById.mockResolvedValue(MOVIE);
    renderWithQuery(<WatchPage />);

    expect(await screen.findByTestId('video-player')).toHaveAttribute('data-src', PLAYBACK_URL);
    expect(screen.queryByText('You need a plan to watch this')).toBeNull();
    expect(apiClient.startPlaybackSession).toHaveBeenCalled();
    expect(apiClient.getSubscription).not.toHaveBeenCalled();
  });

  it('still explains the refusal when the plan cannot be read', async () => {
    apiClient.startPlaybackSession.mockRejectedValue(refusal(402));
    apiClient.getSubscription.mockRejectedValue({ response: { status: 500 } });
    renderWithQuery(<WatchPage />);

    expect(await screen.findByRole('alert')).toHaveTextContent('You need a plan, or to buy this title');
  });
});

describe('WatchPage when a request fails', () => {
  it('offers a retry for the episodes instead of saying there are none', async () => {
    apiClient.getContentById.mockResolvedValue(SHOW);
    apiClient.getSeasons.mockRejectedValue({ response: { status: 500 } });

    renderWithQuery(<WatchPage />);

    expect(await screen.findByText('We couldn’t load the episodes.')).toBeInTheDocument();
    expect(screen.queryByText('No episodes have been published yet.')).toBeNull();
    apiClient.getSeasons.mockResolvedValue([]);
    fireEvent.click(screen.getByRole('button', { name: 'Try again' }));
    expect(await screen.findByText('No episodes have been published yet.')).toBeInTheDocument();
  });
});

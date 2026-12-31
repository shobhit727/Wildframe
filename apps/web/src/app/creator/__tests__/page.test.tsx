// Tests for the creator dashboard page.
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { fireEvent, screen, waitFor } from '@testing-library/react';

import CreatorDashboardPage from '@/app/creator/page';
import { useAuthStore } from '@/stores/auth';
import { renderWithQuery, makeBackendContent, makeUser } from '@/__tests__/app-helpers';

const { apiClient } = vi.hoisted(() => ({
  apiClient: { getContentList: vi.fn() },
}));

vi.mock('@/api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/client')>();
  return { ...actual, apiClient };
});

vi.mock('next/navigation', () => ({
  useRouter: () => ({ push: vi.fn(), replace: vi.fn(), refresh: vi.fn() }),
  usePathname: () => '/creator',
  useSearchParams: () => new URLSearchParams(),
}));

vi.mock('sonner', () => ({
  toast: { success: vi.fn(), error: vi.fn(), info: vi.fn() },
}));

/** Structural query: see the note in the browse page test. */
function slateLinks(): string[] {
  return Array.from(document.querySelectorAll('a[href^="/watch/"]')).map((a) =>
    a.getAttribute('href') as string,
  );
}

const MOVIE = makeBackendContent({ id: 'm-1', title: 'Neon Drift', content_type: 'movie' });
const SHOW = makeBackendContent({
  id: 's-1',
  title: 'Orbital Drift',
  content_type: 'series',
  duration_minutes: 45,
});

beforeEach(() => {
  apiClient.getContentList.mockReset().mockResolvedValue([MOVIE, SHOW]);
  useAuthStore.setState({
    user: makeUser(),
    token: 'tok',
    isAuthenticated: true,
    isLoading: false,
  });
});

describe('CreatorDashboardPage (/creator)', () => {
  it('requests thirty published catalogue entries', async () => {
    renderWithQuery(<CreatorDashboardPage />);

    await waitFor(() =>
      expect(apiClient.getContentList).toHaveBeenCalledWith({ page_size: 30, status: 'published' }),
    );
  });

  it('works for a signed-out visitor too', async () => {
    useAuthStore.setState({ user: null, token: null, isAuthenticated: false });

    renderWithQuery(<CreatorDashboardPage />);

    expect(await screen.findByRole('heading', { level: 1, name: 'Published titles' })).toBeInTheDocument();
    await waitFor(() => expect(slateLinks()).toEqual(['/watch/m-1', '/watch/s-1']));
  });

  describe('summary', () => {
    it('counts films and series separately', async () => {
      renderWithQuery(<CreatorDashboardPage />);

      expect(await screen.findByText(/1 film and 1 series/)).toBeInTheDocument();
    });

    it('pluralises counts', async () => {
      apiClient.getContentList.mockResolvedValue([
        MOVIE,
        makeBackendContent({ id: 'm-2', content_type: 'movie' }),
        SHOW,
      ]);

      renderWithQuery(<CreatorDashboardPage />);

      expect(await screen.findByText(/2 films and 1 series/)).toBeInTheDocument();
    });

    it('counts an unexpected content_type as a film', async () => {
      apiClient.getContentList.mockResolvedValue([
        makeBackendContent({ id: 'x-1', content_type: 'episode' }),
      ]);

      renderWithQuery(<CreatorDashboardPage />);

      expect(await screen.findByText(/1 film and 0 series/)).toBeInTheDocument();
    });

    it('shows no summary while loading', () => {
      apiClient.getContentList.mockReturnValue(new Promise(() => {}));

      renderWithQuery(<CreatorDashboardPage />);

      expect(screen.queryByText(/newest titles/i)).toBeNull();
    });
  });

  describe('content grid', () => {
    it('links each entry to its watch page', async () => {
      renderWithQuery(<CreatorDashboardPage />);

      await waitFor(() => expect(slateLinks()).toEqual(['/watch/m-1', '/watch/s-1']));
    });

    it('labels each entry with its title and kind', async () => {
      renderWithQuery(<CreatorDashboardPage />);

      await waitFor(() => expect(slateLinks()).toHaveLength(2));
      const tile = document.querySelector('a[href="/watch/m-1"]');
      expect(tile?.textContent).toContain('Neon Drift');
      expect(tile?.textContent).toContain('Film');
      expect(document.querySelector('a[href="/watch/s-1"]')?.textContent).toContain('Series');
    });

    it('shows every title that was returned, not a preview', async () => {
      apiClient.getContentList.mockResolvedValue(
        Array.from({ length: 14 }, (_, i) =>
          makeBackendContent({ id: `c-${i}`, title: `Title ${i}` }),
        ),
      );

      renderWithQuery(<CreatorDashboardPage />);

      await waitFor(() => expect(slateLinks()).toHaveLength(14));
    });

    it('says so plainly when nothing is published', async () => {
      apiClient.getContentList.mockResolvedValue([]);

      renderWithQuery(<CreatorDashboardPage />);

      expect(await screen.findByText('Nothing published yet')).toBeInTheDocument();
      expect(screen.queryByText('The catalogue didn’t load')).toBeNull();
    });

    it('explains a failed load instead of showing an empty page, and retries', async () => {
      apiClient.getContentList.mockRejectedValue(new Error('gateway 502'));

      renderWithQuery(<CreatorDashboardPage />);

      expect(await screen.findByText('The catalogue didn’t load')).toBeInTheDocument();
      expect(screen.queryByText('Nothing published yet')).toBeNull();

      apiClient.getContentList.mockResolvedValue([MOVIE]);
      fireEvent.click(screen.getByRole('button', { name: 'Try again' }));

      await waitFor(() => expect(slateLinks()).toEqual(['/watch/m-1']));
      expect(screen.queryByText('The catalogue didn’t load')).toBeNull();
    });
  });

  it('does not promise features that do not exist', async () => {
    renderWithQuery(<CreatorDashboardPage />);

    await waitFor(() => expect(slateLinks()).toHaveLength(2));
    expect(screen.queryByText(/coming soon/i)).toBeNull();
    expect(screen.queryByRole('button', { name: /upload/i })).toBeNull();
  });
});

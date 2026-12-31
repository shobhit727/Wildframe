// Tests for the CatalogueStrip home-page strip: its loaded titles and its empty or error states.
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { screen, waitFor } from '@testing-library/react';

import { CatalogueStrip } from '@/components/browse/CatalogueStrip';
import { renderWithQuery, makeBackendContent } from '@/__tests__/app-helpers';

const { apiClient } = vi.hoisted(() => ({ apiClient: { getContentList: vi.fn() } }));

vi.mock('@/api/client', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/api/client')>();
  return { ...actual, apiClient };
});

beforeEach(() => {
  apiClient.getContentList.mockReset();
});

describe('CatalogueStrip', () => {
  it('asks for published titles only', async () => {
    apiClient.getContentList.mockResolvedValue([]);
    renderWithQuery(<CatalogueStrip />);
    await waitFor(() =>
      expect(apiClient.getContentList).toHaveBeenCalledWith({ page_size: 14, status: 'published' }),
    );
  });

  it('shows the catalogue as a row of links to the watch pages', async () => {
    apiClient.getContentList.mockResolvedValue([
      makeBackendContent({ id: 'a', title: 'Neon Drift' }),
      makeBackendContent({ id: 'b', title: 'Static Bloom' }),
    ]);
    const { container } = renderWithQuery(<CatalogueStrip />);

    expect(await screen.findByRole('heading', { name: 'On Wildframe now' })).toBeInTheDocument();
    expect(Array.from(container.querySelectorAll('a')).map((a) => a.getAttribute('href'))).toEqual([
      '/watch/a',
      '/watch/b',
    ]);
  });

  it('renders nothing when the catalogue is empty', async () => {
    apiClient.getContentList.mockResolvedValue([]);
    const { container } = renderWithQuery(<CatalogueStrip />);
    await waitFor(() => expect(apiClient.getContentList).toHaveBeenCalled());
    expect(container).toBeEmptyDOMElement();
  });

  it('renders nothing when the request fails', async () => {
    apiClient.getContentList.mockImplementation(async () => {
      throw new Error('gateway 502');
    });
    const { container, queryClient } = renderWithQuery(<CatalogueStrip />);
    await waitFor(() =>
      expect(queryClient.getQueryState(['landing-catalogue'])?.status).toBe('error'),
    );
    expect(container).toBeEmptyDOMElement();
  });
});

import { act, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';
import { apiClient } from '@/api/client';
import { UnavailableGate } from '@/components/common/UnavailableGate';

const path = vi.hoisted(() => ({ value: '/browse' }));
vi.mock('next/navigation', () => ({ usePathname: () => path.value }));

function answer(status: number, error: string) {
  // The interceptor under test sits on the client's own axios instance.
  const axios = (apiClient as unknown as { client: import('axios').AxiosInstance }).client;
  return act(() =>
    axios
      .get('/x', {
        adapter: (config) =>
          Promise.reject(
            Object.assign(new Error('refused'), {
              config,
              response: { status, data: { detail: { error } } },
            }),
          ),
      })
      .catch(() => undefined),
  );
}

const gate = () => (
  <UnavailableGate>
    <p>page</p>
  </UnavailableGate>
);
const HEADING = 'Wildframe is not available there yet';

describe('a country Wildframe is not open in', () => {
  it('replaces the page with a notice that links to account management', async () => {
    path.value = '/browse';
    render(gate());
    await answer(451, 'country_not_available');
    expect(screen.getByRole('heading').textContent).toBe(HEADING);
    expect(screen.getByRole('link').getAttribute('href')).toBe('/account');
    expect(screen.queryByText('page')).toBeNull();
  });

  it.each(['/login', '/account', '/billing'])('leaves %s usable', async (account) => {
    path.value = account;
    render(gate());
    await answer(451, 'country_not_available');
    expect(screen.getByText('page')).toBeTruthy();
    expect(screen.queryByText(HEADING)).toBeNull();
  });

  it.each([
    [451, 'something_else'],
    [403, 'country_not_available'],
  ])('ignores %i %s', async (status, error) => {
    path.value = '/browse';
    render(gate());
    await answer(status, error);
    expect(screen.getByText('page')).toBeTruthy();
  });
});

'use client';

import { useQuery } from '@tanstack/react-query';
import { apiClient, normalizeContent } from '@/api/client';
import { Row } from './Row';

/** What is on Wildframe now, from the public catalogue. Absent while empty or unreachable. */
export function CatalogueStrip() {
  const { data } = useQuery({
    queryKey: ['landing-catalogue'],
    queryFn: () => apiClient.getContentList({ page_size: 14, status: 'published' }),
    staleTime: 60_000,
    retry: false,
  });
  if (!data?.length) return null;
  return (
    <div className="pb-8 pt-16 sm:pt-24">
      <Row title="On Wildframe now" items={data.map(normalizeContent)} />
    </div>
  );
}

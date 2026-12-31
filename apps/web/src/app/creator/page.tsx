/**
 * Creator page: the published catalogue. Publishing is not part of the web
 * client, so the page offers only what it can do.
 */
'use client';

import { useQuery } from '@tanstack/react-query';
import { apiClient, normalizeContent } from '@/api/client';
import { MediaCard } from '@/components/browse/MediaCard';
import { EmptyState } from '@/components/common/EmptyState';
import { ContentGridSkeleton, POSTER_GRID } from '@/components/common/Skeleton';
import { Navbar } from '@/components/layout/Navbar';
import { Content } from '@/types';

/**
 * The creator page. It lists the published titles, with counts of films and series.
 * It is read-only: the web client cannot publish titles yet.
 */
export default function CreatorDashboardPage() {
  const contentQuery = useQuery({
    queryKey: ['creator', 'content'],
    queryFn: () => apiClient.getContentList({ page_size: 30, status: 'published' }),
    staleTime: 30_000,
  });

  const content: Content[] = (contentQuery.data ?? []).map(normalizeContent);
  const films = content.filter((item) => item.type === 'movie').length;
  const series = content.filter((item) => item.type === 'show').length;
  const count = (n: number, one: string, many: string) => `${n} ${n === 1 ? one : many}`;

  return (
    <div className="min-h-screen bg-night text-white">
      <Navbar />
      <main className="wf-gutter pb-20 pt-28">
        <h1 className="wf-display text-4xl text-white sm:text-5xl">Published titles</h1>
        {content.length > 0 && (
          <p className="mt-4 text-lg text-muted">
            The newest titles in the catalogue: {count(films, 'film', 'films')} and {count(series, 'series', 'series')}.
          </p>
        )}

        <div className="mt-10">
          {contentQuery.isLoading ? (
            <ContentGridSkeleton count={12} />
          ) : contentQuery.isError ? (
            <EmptyState
              title="The catalogue didn’t load"
              action={
                <button type="button" className="wf-btn wf-btn-primary" onClick={() => contentQuery.refetch()}>
                  Try again
                </button>
              }
            >
              Wildframe couldn’t reach the server. Check your connection and try again.
            </EmptyState>
          ) : content.length === 0 ? (
            <EmptyState title="Nothing published yet">Titles appear here as soon as they go live.</EmptyState>
          ) : (
            <div className={POSTER_GRID}>
              {content.map((item) => (
                <MediaCard key={item.id} content={item} showCaption />
              ))}
            </div>
          )}
        </div>
      </main>
    </div>
  );
}

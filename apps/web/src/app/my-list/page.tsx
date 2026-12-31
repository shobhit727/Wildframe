'use client';

/*
 * The /my-list page with two tabs: "Continue watching" (playback sessions from the
 * streaming service) and "My List" (a watchlist kept in this browser's local storage,
 * because there is no backend watchlist yet). Only signed-in viewers see it.
 */
import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { apiClient, normalizeContent } from '@/api/client';
import { MediaCard } from '@/components/browse/MediaCard';
import { ContentGridSkeleton, POSTER_GRID, STILL_GRID } from '@/components/common/Skeleton';
import { HomeShell } from '@/components/layout/HomeShell';
import { useIsAuthenticated, useUser } from '@/hooks';
import { Content } from '@/types';
import { readMyList, removeFromMyList } from '@/utils/myList';
import { EmptyState } from '@/components/common/EmptyState';
import { CloseIcon } from '@/components/common/icons';
import { LoadError } from '@/components/common/LoadError';
import { isLoadFailure } from '@/utils/loadFailure';
import Link from 'next/link';
import { toast } from 'sonner';


/**
 * The My List page. It shows the titles the viewer is watching and the titles they
 * saved, and can remove a saved title. Removing only changes the browser copy of the list.
 */
export default function MyListPage() {
  const isAuthenticated = useIsAuthenticated();
  const user = useUser();
  const [activeTab, setActiveTab] = useState<'history' | 'watchlist'>('history');
  const [listVersion, setListVersion] = useState(0);

  // Continue Watching — real playback sessions from streaming-service
  const { data: historyData, isLoading: historyLoading, error: historyError, refetch: refetchHistory } = useQuery({
    queryKey: ['watch-history', user?.id],
    queryFn: () => (user ? apiClient.getWatchHistory(user.id) : Promise.resolve([])),
    enabled: isAuthenticated && !!user,
  });

  // My List — local watchlist (no backend watchlist endpoint yet)
  const cached = readMyList(user?.id);
  const { data: myListData, isLoading: myListLoading, error: myListError, refetch: refetchMyList } = useQuery({
    queryKey: ['my-list', user?.id, cached.join(','), listVersion],
    queryFn: async () => {
      const ids = readMyList(user?.id);
      // A title that is gone (404) is skipped. If nothing resolves for any
      // other reason, the list has not been read and must not look empty.
      let failure: unknown;
      const items = await Promise.all(
        ids.map(async (id) => {
          try {
            return await apiClient.getContentById(id);
          } catch (error) {
            if (isLoadFailure(error)) failure = error;
            return null;
          }
        })
      );
      if (failure && items.every((item) => item === null)) throw failure;
      return items.filter((item): item is Awaited<ReturnType<typeof apiClient.getContentById>> => item !== null);
    },
    enabled: isAuthenticated && !!user && cached.length > 0,
  });

  const continueWatching = useMemo(
    () =>
      (historyData || [])
        .filter((h) => h.content)
        .sort((a, b) => (b.session.last_activity_at ?? '').localeCompare(a.session.last_activity_at ?? ''))
        // Each playback opens a new session; the newest one speaks for the title.
        .filter((h, i, all) => all.findIndex((other) => other.content!.id === h.content!.id) === i)
        .map((h) => {
          const content = normalizeContent(h.content!);
          // The session's own duration is 0 until the backend records it.
          const seconds = h.session.total_duration_seconds || (content.duration ?? 0) * 60;
          return { content, progress: seconds > 0 ? (h.session.current_position_seconds / seconds) * 100 : 0 };
        }),
    [historyData]
  );

  const myList: Content[] = useMemo(() => (myListData || []).map(normalizeContent), [myListData]);

  const removeFromList = (id: string) => {
    if (!user) return;
    removeFromMyList(user.id, id);
    toast.success('Removed from My List');
    setListVersion((v) => v + 1);
  };

  const tabs = [
    { id: 'history' as const, label: 'Continue watching', count: continueWatching.length },
    { id: 'watchlist' as const, label: 'My List', count: myList.length },
  ];

  const browseLink = (
    <Link href="/browse" className="wf-btn wf-btn-primary">
      Browse titles
    </Link>
  );

  return (
    <HomeShell>
      <div className="wf-gutter pb-20 pt-28">
        <h1 className="wf-display text-4xl text-white sm:text-5xl">My List</h1>

        <div className="mb-8 mt-8 flex gap-8 border-b border-dark-700">
          {tabs.map((tab) => (
            <button
              key={tab.id}
              type="button"
              aria-pressed={activeTab === tab.id}
              onClick={() => setActiveTab(tab.id)}
              className={`-mb-px border-b-[3px] pb-3 pt-1 text-base font-semibold transition-colors ${
                activeTab === tab.id
                  ? 'border-brand text-white'
                  : 'border-transparent text-muted hover:text-white'
              }`}
            >
              {tab.label}
              {tab.count > 0 && (
                <>
                  {' '}
                  <span className="font-normal text-muted">({tab.count})</span>
                </>
              )}
            </button>
          ))}
        </div>

        {activeTab === 'history' ? (
          historyLoading ? (
            <ContentGridSkeleton count={8} wide />
          ) : historyError && !historyData ? (
            <LoadError what="what you were watching" onRetry={() => refetchHistory()} />
          ) : continueWatching.length > 0 ? (
            <div className={STILL_GRID}>
              {continueWatching.map(({ content, progress }) => (
                <MediaCard
                  key={content.id}
                  content={content}
                  variant="backdrop"
                  showProgress={Math.min(progress, 95)}
                  showCaption
                />
              ))}
            </div>
          ) : (
            <EmptyState title="Nothing in progress" action={browseLink}>
              Start watching a title and it will show up here.
            </EmptyState>
          )
        ) : myListLoading ? (
          <ContentGridSkeleton count={12} />
        ) : myListError && !myListData ? (
          <LoadError what="your list" onRetry={() => refetchMyList()} />
        ) : myList.length > 0 ? (
          <>
            <div className={POSTER_GRID}>
              {myList.map((item) => (
                <div key={item.id} className="relative">
                  <MediaCard content={item} showCaption />
                  <button
                    type="button"
                    onClick={() => removeFromList(item.id)}
                    className="absolute right-2 top-2 grid h-9 w-9 place-items-center rounded-full bg-black/75 text-white transition-colors hover:bg-black"
                    aria-label={`Remove ${item.title} from My List`}
                  >
                    <CloseIcon className="h-4 w-4" />
                  </button>
                </div>
              ))}
            </div>
            <p className="mt-10 text-sm text-muted">This list is saved in this browser only.</p>
          </>
        ) : (
          <EmptyState title="Your list is empty" action={browseLink}>
            Choose “Add to My List” on any title to save it here.
          </EmptyState>
        )}
      </div>
    </HomeShell>
  );
}

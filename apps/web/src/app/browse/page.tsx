'use client';

/*
 * The /browse page, the home screen for signed-in viewers. It loads films, series,
 * trending titles and recommendations, groups films and series by genre, and shows
 * search results when the search box has at least two characters. Nothing loads
 * until the viewer is signed in.
 */
import { useMemo, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { apiClient, normalizeContent } from '@/api/client';
import { HomeShell } from '@/components/layout/HomeShell';
import { HeroBanner } from '@/components/browse/HeroBanner';
import { Row } from '@/components/browse/Row';
import { MediaCard } from '@/components/browse/MediaCard';
import { EmptyState } from '@/components/common/EmptyState';
import { HeroSkeleton, RowSkeleton, ContentGridSkeleton, POSTER_GRID } from '@/components/common/Skeleton';
import { useIsAuthenticated, useUser } from '@/hooks';
import { Content } from '@/types';
import { genreLabel } from '@/utils/contentMeta';

/**
 * The browse (home) page. It runs one query per kind of list and draws the
 * hero banner, the rows, the genre rows, or the search results and error states.
 */
export default function BrowsePage() {
  const isAuthenticated = useIsAuthenticated();
  const user = useUser();
  const [searchQuery, setSearchQuery] = useState('');

  const { data: moviesData, isLoading: moviesLoading, isError: moviesError, refetch: refetchMovies } = useQuery({
    queryKey: ['movies'],
    queryFn: () => apiClient.getContentList({ content_type: 'movie', page_size: 30, status: 'published' }),
    enabled: isAuthenticated,
  });

  const { data: showsData, isLoading: showsLoading, isError: showsError, refetch: refetchShows } = useQuery({
    queryKey: ['shows'],
    queryFn: () => apiClient.getContentList({ content_type: 'series', page_size: 30, status: 'published' }),
    enabled: isAuthenticated,
  });

  const { data: trendingData, isLoading: trendingLoading } = useQuery({
    queryKey: ['trending'],
    queryFn: () => apiClient.getTrending(),
    enabled: isAuthenticated,
  });

  const { data: recommendedData, isLoading: recommendedLoading } = useQuery({
    queryKey: ['recommendations', user?.id],
    queryFn: () => (user ? apiClient.getRecommendations(user.id, 20) : Promise.resolve([])),
    enabled: isAuthenticated && !!user,
  });

  const { data: searchData, isLoading: searchLoading } = useQuery({
    queryKey: ['search', searchQuery],
    queryFn: () => apiClient.searchContent(searchQuery),
    enabled: isAuthenticated && searchQuery.length >= 2,
  });

  const movies: Content[] = useMemo(
    () => (moviesData || []).map(normalizeContent),
    [moviesData]
  );
  const shows: Content[] = useMemo(() => (showsData || []).map(normalizeContent), [showsData]);
  const trending: Content[] = useMemo(() => (trendingData || []).map(normalizeContent), [trendingData]);
  const recommended: Content[] = useMemo(() => (recommendedData || []).map(normalizeContent), [recommendedData]);
  const searchResults: Content[] = useMemo(() => (searchData || []).map(normalizeContent), [searchData]);

  // Groups films and series under their genre names. A title can appear under several genres.
  const genreRows: Record<string, Content[]> = useMemo(() => {
    const rows: Record<string, Content[]> = {};
    for (const item of [...movies, ...shows]) {
      const genre = genreLabel(item);
      if (!genre) continue;
      if (!rows[genre]) rows[genre] = [];
      rows[genre].push(item);
    }
    return rows;
  }, [movies, shows]);

  const isSearchActive = searchQuery.length >= 2;

  const loadFailed = moviesError && showsError;
  const catalogueEmpty =
    !moviesLoading && !showsLoading && !trendingLoading && !loadFailed &&
    movies.length + shows.length + trending.length === 0;

  return (
    <HomeShell onSearchChange={setSearchQuery}>
      {isSearchActive ? (
        <div className="wf-gutter pb-16 pt-28">
          <h1 className="wf-heading mb-8 text-3xl text-white sm:text-4xl">
            Results for &ldquo;{searchQuery}&rdquo;
          </h1>
          {searchLoading ? (
            <ContentGridSkeleton count={12} />
          ) : searchResults.length > 0 ? (
            <div className={POSTER_GRID}>
              {searchResults.map((item: Content) => (
                <MediaCard key={item.id} content={item} showCaption />
              ))}
            </div>
          ) : (
            <EmptyState title="No titles match">
              Check the spelling, or search for a genre such as comedy.
            </EmptyState>
          )}
        </div>
      ) : loadFailed ? (
        <div className="wf-gutter pt-28">
          <EmptyState
            title="The catalogue didn’t load"
            action={
              <button
                type="button"
                className="wf-btn wf-btn-primary"
                onClick={() => {
                  refetchMovies();
                  refetchShows();
                }}
              >
                Try again
              </button>
            }
          >
            Wildframe couldn’t reach the server. Check your connection and try again.
          </EmptyState>
        </div>
      ) : catalogueEmpty ? (
        <div className="wf-gutter pt-28">
          <EmptyState title="Nothing to watch yet">
            Films and series appear here as soon as they are published.
          </EmptyState>
        </div>
      ) : (
        <>
          {trendingLoading ? (
            <HeroSkeleton />
          ) : trending.length > 0 ? (
            <HeroBanner items={trending} />
          ) : (
            <h1 className="wf-gutter wf-display pt-32 text-5xl text-white sm:text-7xl">Browse</h1>
          )}

          <div className="space-y-12 pb-20 pt-12">
            <Row title="Trending" items={trending} variant="backdrop" />

            {user && (recommendedLoading ? (
              <RowSkeleton />
            ) : recommended.length > 0 ? (
              <Row title="Recommended for you" items={recommended} />
            ) : null)}

            {moviesLoading ? <RowSkeleton /> : <Row title="Films" items={movies} />}
            {showsLoading ? <RowSkeleton /> : <Row title="Series" items={shows} variant="backdrop" />}

            {Object.entries(genreRows)
              .filter(([, items]) => items.length >= 3)
              .sort(([a], [b]) => a.localeCompare(b))
              .map(([genre, items]) => (
                <Row key={genre} title={genre} items={items} />
              ))}
          </div>
        </>
      )}
    </HomeShell>
  );
}

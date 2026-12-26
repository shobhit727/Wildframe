'use client';

import { useEffect, useMemo, useState } from 'react';
import { useParams, useRouter } from 'next/navigation';
import { useQuery } from '@tanstack/react-query';
import { apiClient, normalizeContent, API_BASE_URL, DEMO_HLS_URL } from '@/api/client';
import { useIsAuthenticated, useUser } from '@/hooks';
import { Row } from '@/components/browse/Row';
import { Loading } from '@/components/common/Loading';
import { TitleArt } from '@/components/cast/TitleArt';
import { ArrowLeftIcon, CheckIcon, PlusIcon } from '@/components/common/icons';
import { audienceScore, formatDuration, releaseYear } from '@/utils/contentMeta';
import { readMyList, toggleMyList as toggleSaved } from '@/utils/myList';
import { Content } from '@/types';
import { toast } from 'sonner';
import dynamic from 'next/dynamic';
import Link from 'next/link';
import { LoadError } from '@/components/common/LoadError';
import { hasPaidPlan, noPlanText } from '@/utils/billing';

// Dynamically import VideoPlayer to avoid SSR issues with hls.js/dashjs
const VideoPlayer = dynamic(
  () => import('@/components/player/VideoPlayer').then((mod) => mod.VideoPlayer),
  { ssr: false }
);

/** What to tell the viewer when streaming-service refuses to start playback. */
function refusalMessage(error: unknown): string {
  const status = (error as { response?: { status?: number } })?.response?.status;
  if (status === 402) return 'You need a plan, or to buy this title, to watch it.';
  if (status === 404) return 'This title is not available.';
  if (status === 451) return 'This title is not available in your country.';
  return 'Playback is not available right now. Please try again.';
}

export default function WatchPage() {
  const params = useParams();
  const user = useUser();
  return <WatchContent key={`${params.id}:${user?.id ?? ''}`} contentId={params.id as string} />;
}

function WatchContent({ contentId }: { contentId: string }) {
  const isAuthenticated = useIsAuthenticated();
  const user = useUser();
  const router = useRouter();
  const [sessionId, setSessionId] = useState<string>('');
  const [selectedEpisode, setSelectedEpisode] = useState<{ id: string; number: number; season: number } | null>(null);
  // Set when an episode follows another by itself, so that it also starts by itself.
  const [continuing, setContinuing] = useState(false);
  const [streamUrl, setStreamUrl] = useState<string | null>(null);
  const [problem, setProblem] = useState<{ message: string; plans: boolean } | null>(null);
  // Identifies the playback request a resolved session belongs to. The spinner
  // is derived from it during render, so switching episode/content/user starts a
  // new session without the effect writing state synchronously.
  const sessionKey = `${contentId}:${selectedEpisode?.id ?? ''}:${user?.id ?? ''}`;
  const [startedKey, setStartedKey] = useState<string | null>(null);
  const isStarting = startedKey !== sessionKey;
  const [inMyList, setInMyList] = useState(() => readMyList(user?.id).includes(contentId));

  // Fetch content details
  const { data: contentData, isError: contentFailed, refetch: refetchContent } = useQuery({
    queryKey: ['content', contentId],
    queryFn: () => apiClient.getContentById(contentId),
    enabled: isAuthenticated && !!contentId,
  });

  const { data: seasonsData, isError: seasonsFailed, refetch: refetchSeasons } = useQuery({
    queryKey: ['seasons', contentId],
    queryFn: () => apiClient.getSeasons(contentId),
    enabled: isAuthenticated && !!contentData && contentData.content_type === 'series',
  });

  const { data: similarData } = useQuery({
    queryKey: ['similar', contentId],
    queryFn: () => apiClient.getContentList({ page_size: 12, status: 'published' }),
    enabled: isAuthenticated,
  });

  const content = useMemo<Content | null>(() => (contentData ? normalizeContent(contentData) : null), [contentData]);

  const [seasonIndex, setSeasonIndex] = useState(0);
  const activeSeason = seasonsData?.[seasonIndex] ?? null;

  useEffect(() => {
    if (!isAuthenticated) {
      router.push('/login');
    }
  }, [isAuthenticated, router]);

  // Start a real playback session against streaming-service.
  const userId = user?.id;
  useEffect(() => {
    if (!isAuthenticated || !userId || !contentId) return;

    let cancelled = false;

    const startSession = async () => {
      try {
        const session = await apiClient.startPlaybackSession({
          user_id: userId,
          content_id: contentId,
          episode_id: selectedEpisode?.id,
          device_id: 'web-player',
        });
        if (cancelled) return;

        // The demo stream stands in for missing media while developing, never
        // in a build that viewers use.
        const url = session.playback_url
          ? `${API_BASE_URL}/streaming${session.playback_url}`
          : process.env.NODE_ENV === 'development'
            ? DEMO_HLS_URL
            : null;
        setStreamUrl(url);
        setProblem(null);
        setSessionId(session.id);
        setStartedKey(sessionKey);
      } catch (error) {
        if (cancelled) return;
        setStreamUrl(null);
        setProblem({
          message: refusalMessage(error),
          plans: (error as { response?: { status?: number } })?.response?.status === 402,
        });
        setStartedKey(sessionKey);
      }
    };

    startSession();

    return () => {
      cancelled = true;
    };
  }, [contentId, selectedEpisode?.id, userId, isAuthenticated, sessionKey]);

  // streaming-service decides who may play: a purchase counts as well as a plan,
  // and it keeps letting recent viewers in through a short billing outage. The
  // plan is read only to word a refusal.
  const needsPayment = !isStarting && !!problem?.plans;
  const { data: subscription } = useQuery({
    queryKey: ['billing-subscription', user?.id],
    queryFn: () => apiClient.getSubscription(user!.id),
    enabled: needsPayment && !!user,
  });
  const hasPlan = hasPaidPlan(subscription);

  // Titles that share a genre come first; the rest of the catalogue fills in.
  const similarContent: Content[] = useMemo(() => {
    const others = (similarData || []).filter((c) => c.id !== contentId).map(normalizeContent);
    const shares = (c: Content) => (c.genres ?? []).some((g) => content?.genres?.includes(g));
    return [...others.filter(shares), ...others.filter((c) => !shares(c))].slice(0, 12);
  }, [similarData, contentId, content]);

  const selectEpisode = (episodeId: string, number: number, season: number, follows = false) => {
    // sessionKey changes with the episode, which flips isStarting back on.
    setSelectedEpisode({ id: episodeId, number, season });
    setContinuing(follows);
    setSessionId('');
  };

  const { data: preferences } = useQuery({
    queryKey: ['preferences', user?.id],
    queryFn: () => apiClient.getPreferences(user!.id),
    enabled: isAuthenticated && !!user,
  });

  const playNextEpisode = () => {
    if (!preferences?.autoplay_next_episode || !selectedEpisode) return;
    const episodes = (seasonsData ?? []).flatMap((season) =>
      (season.episodes ?? []).map((episode) => ({ episode, season: season.season_number })),
    );
    const next = episodes[episodes.findIndex(({ episode }) => episode.id === selectedEpisode.id) + 1];
    if (next) selectEpisode(next.episode.id, next.episode.episode_number, next.season, true);
  };

  const toggleMyList = () => {
    if (!user) return;
    try {
      const saved = toggleSaved(user.id, contentId);
      toast.success(saved ? 'Added to My List' : 'Removed from My List');
      setInMyList(saved);
    } catch {
      toast.error('Could not update My List');
    }
  };

  if (!isAuthenticated) {
    return (
      <div className="wf-gutter flex min-h-screen flex-col items-start justify-center bg-night">
        <h1 className="wf-display text-4xl text-white sm:text-5xl">Sign in to watch</h1>
        <p className="mt-4 text-lg text-muted">Sign in to start playback and access this title.</p>
        <Link href="/login" className="wf-btn wf-btn-primary mt-8">
          Sign in
        </Link>
      </div>
    );
  }

  if (isStarting) return <Loading label="Starting playback..." />;

  const facts = content
    ? [
        content.type === 'movie' ? 'Film' : 'Series',
        releaseYear(content),
        content.type === 'movie' ? formatDuration(content.duration) : '',
        content.maturityRating ?? '',
        audienceScore(content),
      ].filter(Boolean)
    : [];

  return (
    <main className="min-h-screen bg-night text-white">
      <div className="wf-gutter flex h-[72px] items-center">
        <Link href="/browse" className="wf-btn -ml-3 !px-3 text-dark-100 hover:text-white">
          <ArrowLeftIcon />
          Back to Browse
        </Link>
      </div>

      {!needsPayment ? (
        <>
          {/* The picture is as wide as the page, but never taller than the window. */}
          <div className="bg-black">
            <div className="mx-auto aspect-video w-full max-w-[calc((100vh-10rem)*16/9)]">
              {streamUrl ? (
                <VideoPlayer contentId={contentId} sessionId={sessionId} src={streamUrl} title={content?.title} autoPlay={continuing} onEnded={playNextEpisode} />
              ) : (
                <div role="alert" className="wf-gutter flex h-full flex-col items-center justify-center gap-4 text-center">
                  <p className="text-lg text-dark-100">
                    {problem?.message ??
                      (contentData?.content_type === 'series' && !selectedEpisode
                        ? 'Choose an episode to start watching.'
                        : 'This title is not available to play yet.')}
                  </p>
                </div>
              )}
            </div>
          </div>
          {streamUrl === DEMO_HLS_URL && (
            <p className="wf-gutter bg-dark-900 py-3 text-sm text-dark-100" role="note">
              This title’s video isn’t available yet, so a test video is playing in its place.
            </p>
          )}
        </>
      ) : (
        <div className="bg-dark-900">
          <div role="alert" className="wf-gutter py-12 sm:py-16">
            <h2 className="wf-heading text-2xl text-white sm:text-3xl">
              {hasPlan ? 'You have to buy this title' : 'You need a plan to watch this'}
            </h2>
            <p className="mt-3 text-lg text-muted">
              {hasPlan
                ? 'Your plan does not include it.'
                : subscription
                  ? noPlanText(subscription)
                  : problem?.message}
            </p>
            {!hasPlan && (
              <Link href="/billing" className="wf-btn wf-btn-primary mt-6">
                See plans
              </Link>
            )}
          </div>
        </div>
      )}

      <div className="wf-gutter pb-20 pt-10">
        {contentFailed && !content && <LoadError what="this title" onRetry={() => refetchContent()} />}

        {content && (
          <div className="flex flex-col gap-6 lg:flex-row lg:items-start lg:justify-between">
            <div className="min-w-0 max-w-3xl">
              <h1 className="wf-display text-3xl text-white [overflow-wrap:anywhere] sm:text-5xl">{content.title}</h1>
              {selectedEpisode && content.type === 'show' && (
                <p className="mt-2 text-lg text-dark-100">
                  Season {selectedEpisode.season}, episode {selectedEpisode.number}
                </p>
              )}
              <p className="mt-4 flex flex-wrap gap-x-4 gap-y-1 font-medium text-dark-100">
                {facts.map((fact) => (
                  <span key={fact}>{fact}</span>
                ))}
              </p>
              {content.description && (
                <p className="mt-4 max-w-2xl text-lg leading-relaxed text-dark-100">{content.description}</p>
              )}
              {!!content.genres?.length && <p className="mt-3 text-muted">{content.genres.join(', ')}</p>}
            </div>
            <button
              type="button"
              onClick={toggleMyList}
              aria-pressed={inMyList}
              className="wf-btn wf-btn-quiet shrink-0 self-start"
            >
              {inMyList ? <CheckIcon className="h-4 w-4" /> : <PlusIcon className="h-4 w-4" />}
              {inMyList ? 'In My List' : 'Add to My List'}
            </button>
          </div>
        )}

        {contentData?.content_type === 'series' && (
          <section className="mt-14">
            <div className="flex flex-wrap items-center justify-between gap-4">
              <h2 className="wf-heading text-2xl text-white">
                {seasonsData?.length === 1 && activeSeason ? `Season ${activeSeason.season_number}` : 'Episodes'}
              </h2>
              {seasonsData && seasonsData.length > 1 && (
                <select
                  aria-label="Season"
                  value={seasonIndex}
                  onChange={(e) => setSeasonIndex(Number(e.target.value))}
                  className="wf-input !w-auto !pr-10"
                >
                  {seasonsData.map((season, i) => (
                    <option key={season.id} value={i}>
                      Season {season.season_number}
                    </option>
                  ))}
                </select>
              )}
            </div>
            {seasonsFailed && !seasonsData ? (
              <LoadError what="the episodes" onRetry={() => refetchSeasons()} />
            ) : activeSeason?.episodes?.length ? (
              <ol className="mt-5 divide-y divide-dark-700 border-y border-dark-700">
                {activeSeason.episodes.map((ep) => {
                  const playing = !needsPayment && selectedEpisode?.id === ep.id;
                  return (
                    <li key={ep.id}>
                      <button
                        type="button"
                        onClick={() => selectEpisode(ep.id, ep.episode_number, activeSeason.season_number)}
                        aria-current={playing}
                        disabled={needsPayment}
                        className="group flex w-full items-center gap-4 py-4 text-left sm:gap-6"
                      >
                        <span className="relative aspect-video w-28 shrink-0 overflow-hidden bg-dark-900 sm:w-40">
                          <TitleArt seed={ep.id} title="" genre={content?.genre} variant="backdrop" lettering={false} />
                        </span>
                        <span className="min-w-0 flex-1">
                          <span className="block font-semibold text-white group-hover:text-brand-400 sm:text-lg">
                            Episode {ep.episode_number}: {ep.title}
                          </span>
                          <span className="mt-0.5 flex gap-x-3 text-sm text-muted">
                            {playing && <span className="text-brand-400">Now playing</span>}
                            <span>{formatDuration(ep.duration_minutes)}</span>
                            {ep.release_date && <span>{new Date(ep.release_date).getFullYear()}</span>}
                          </span>
                        </span>
                      </button>
                    </li>
                  );
                })}
              </ol>
            ) : seasonsData ? (
              <p className="mt-3 text-muted">No episodes have been published yet.</p>
            ) : (
              <p className="mt-3 text-muted">Loading episodes...</p>
            )}
          </section>
        )}
      </div>

      {similarContent.length > 0 && (
        <div className="pb-20">
          <Row title="More to watch" items={similarContent} />
        </div>
      )}
    </main>
  );
}

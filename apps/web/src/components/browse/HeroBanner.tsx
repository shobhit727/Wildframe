'use client';

/*
 * The large featured banner at the top of the browse page. It shows up to five
 * trending titles one at a time, each with its own colours and a drawn character
 * (used when the title has no picture). The viewer picks a title with the small
 * figures at the bottom. It can also add the title to My List.
 */
import Link from 'next/link';
import { useMemo, useRef, useState, type CSSProperties } from 'react';
import { toast } from 'sonner';
import { Content } from '@/types';
import { FigureDrawing } from '@/components/cast/Character';
import { figureFor, inksFor, measure } from '@/components/cast/TitleArt';
import { painted } from '@/components/cast/inks';
import { useDrawing } from '@/components/cast/useDrawing';
import { CheckIcon, PlayIcon, PlusIcon } from '@/components/common/icons';
import { audienceScore, formatDuration, genreLabel, releaseYear } from '@/utils/contentMeta';
import { readMyList, toggleMyList } from '@/utils/myList';
import { useUser } from '@/hooks';

interface HeroBannerProps {
  items: Content[];
}

/**
 * The featured title takes the whole screen in its own ink, with its lead on
 * stage. The leads of the other featured titles queue on the floor, and the
 * viewer calls the next one up; the picture never changes by itself.
 */
export function HeroBanner({ items }: HeroBannerProps) {
  const user = useUser();
  const [activeIndex, setActiveIndex] = useState(0);
  const [, refresh] = useState(0);
  const [failed, setFailed] = useState<string | null>(null);
  const stage = useRef<HTMLElement>(null);
  const tick = useDrawing(items.length > 0, stage);

  const featured = useMemo(() => items.slice(0, 5), [items]);
  // Kept between drawings, so that only the figures that move are redrawn.
  const cast = useMemo(
    () =>
      featured.map((item) => {
        const seed = `${item.id}:${item.title}`;
        const inks = inksFor(seed);
        return { inks, figure: figureFor(seed, item.genre), colours: painted(inks) };
      }),
    [featured],
  );
  const active = featured[activeIndex] ?? featured[0];
  if (!active) return null;

  const saved = readMyList(user?.id).includes(active.id);
  const facts = [
    active.type === 'movie' ? 'Film' : 'Series',
    releaseYear(active),
    formatDuration(active.duration),
    genreLabel(active),
    audienceScore(active),
  ].filter(Boolean);

  const toggleSaved = () => {
    if (!user) return;
    try {
      toast.success(toggleMyList(user.id, active.id) ? 'Added to My List' : 'Removed from My List');
      refresh((v) => v + 1);
    } catch {
      toast.error('Could not update My List');
    }
  };

  // Step 1: find the drawn character and colours for the title on screen.
  const lead = cast[featured.indexOf(active)];
  const { inks } = lead;
  // Step 2: pick the text sizes and button styles from the colours and the title length.
  const picture = active.backdrop && failed !== active.backdrop ? active.backdrop : null;
  // Sized by the longest word, so it neither breaks nor runs under the lead.
  const longest = Math.max(...active.title.split(/\s+/).map(measure), 2.2);
  // A long title wraps to several lines: cap it by window height too, so the
  // buttons stay above the floor band.
  const tall = active.title.length > 22 ? '10.5vh' : '15vh';
  const dark = inks.type === '#ffffff';
  const button = dark ? 'wf-btn wf-btn-primary' : 'wf-btn bg-ink text-white hover:bg-dark-900';
  const quiet = inks.ground === '#1d1250' ? 'wf-btn wf-btn-quiet' : dark ? 'wf-btn bg-ink/30 text-white hover:bg-ink/45' : 'wf-btn bg-ink/15 text-ink hover:bg-ink/25';

  return (
    <section
      ref={stage}
      aria-label="Featured"
      className="relative isolate flex min-h-[48rem] flex-col overflow-hidden pt-24 lg:min-h-screen"
      style={{ background: inks.ground, color: inks.type }}
    >
      <div className="absolute inset-x-0 bottom-0 -z-10 h-[9.5rem] sm:h-[11rem]" style={{ background: inks.floor }} />

      {picture ? (
        <img
          src={picture}
          alt=""
          onError={() => setFailed(picture)}
          className="mb-8 h-64 w-full object-cover sm:h-96 lg:absolute lg:bottom-[11rem] lg:right-0 lg:top-[72px] lg:mb-0 lg:h-auto lg:w-2/5"
        />
      ) : (
        <svg
          viewBox="-130 -215 260 225"
          aria-hidden="true"
          className="pointer-events-none absolute bottom-[6.5rem] right-[-14%] -z-10 h-[17rem] sm:bottom-[7rem] sm:right-[-6%] sm:h-[26rem] lg:right-[1%] lg:h-[min(74vh,44vw)]"
        >
          <FigureDrawing figure={lead.figure} index={tick % 12} colours={lead.colours} />
        </svg>
      )}

      <div className="wf-gutter lg:my-auto lg:pb-32">
        <h1 
          className="wf-display text-[length:min(3.6rem,var(--phone))] !leading-[0.95] [overflow-wrap:anywhere] sm:max-w-[54vw] sm:text-[length:min(8rem,var(--wide),var(--tall))]"
          style={{ '--phone': `${(86 / longest).toFixed(2)}vw`, '--wide': `${Math.min(8.6, 50 / longest).toFixed(2)}vw`, '--tall': tall } as CSSProperties}
        >
          {active.title}
        </h1>
        <p className="mt-5 flex flex-wrap gap-x-5 gap-y-1 text-lg font-semibold">
          {facts.map((fact) => (
            <span key={fact}>{fact}</span>
          ))}
        </p>
        {active.description && (
          <p className="mt-3 line-clamp-3 max-w-[30rem] text-lg leading-relaxed max-sm:max-w-[17rem] max-sm:text-base">{active.description}</p>
        )}
        <div className="mt-7 flex flex-wrap gap-3 max-sm:flex-col max-sm:items-start">
          <Link href={`/watch/${active.id}`} className={button}>
            <PlayIcon className="h-4 w-4" />
            Play
          </Link>
          <button type="button" onClick={toggleSaved} aria-pressed={saved} className={quiet}>
            {saved ? <CheckIcon className="h-4 w-4" /> : <PlusIcon className="h-4 w-4" />}
            {saved ? 'In My List' : 'Add to My List'}
          </button>
        </div>
      </div>

      {featured.length > 1 && (
        <ul className="wf-gutter absolute inset-x-0 bottom-3 flex items-end gap-1 sm:gap-3">
          {featured.map((item, i) => {
            const current = item.id === active.id;
            return (
              <li key={item.id} className="min-w-0 flex-1 sm:flex-none">
                <button
                  type="button"
                  onClick={() => setActiveIndex(i)}
                  aria-label={`Show ${item.title}`}
                  aria-current={current}
                  className={`block w-full border-b-4 pb-1 transition-transform duration-150 hover:-translate-y-2 sm:w-28 ${
                    current ? 'border-white' : 'border-transparent'
                  }`}
                >
                  <svg viewBox="-125 -235 250 245" className="h-20 w-full sm:h-28" aria-hidden="true">
                    <FigureDrawing
                      figure={cast[i].figure}
                      index={current ? tick % 12 : 0}
                      colours={cast[i].colours}
                    />
                  </svg>
                </button>
              </li>
            );
          })}
        </ul>
      )}
    </section>
  );
}

'use client';

/*
 * A horizontal row of title tiles with a heading and scroll arrows (arrows show on
 * wide screens only). Used on the browse, my-list and watch pages. Renders nothing
 * when the list is empty.
 */
import { useRef, useState, useEffect } from 'react';
import { Content } from '@/types';
import { MediaCard } from './MediaCard';
import { ChevronLeftIcon, ChevronRightIcon } from '@/components/common/icons';

interface RowProps {
  title: string;
  items: Content[];
  variant?: 'poster' | 'backdrop';
  showProgress?: Record<string, number>; // contentId -> progress percentage
}

/**
 * A titled, scrollable row of MediaCard tiles. It tracks whether it can scroll
 * left or right so the arrows are shown only when they do something.
 */
export function Row({ title, items, variant = 'poster', showProgress }: RowProps) {
  const scrollRef = useRef<HTMLDivElement>(null);
  const [canScrollLeft, setCanScrollLeft] = useState(false);
  const [canScrollRight, setCanScrollRight] = useState(false);

  // Arrow state mirrors the DOM scroll box, so it is only ever written
  // from a callback (frame/scroll/resize) — a write in the effect body would
  // trigger a cascading render.
  const syncChevrons = () => {
    const el = scrollRef.current;
    if (!el) return;
    setCanScrollLeft(el.scrollLeft > 10);
    setCanScrollRight(el.scrollLeft < el.scrollWidth - el.clientWidth - 10);
  };

  useEffect(() => {
    const el = scrollRef.current;
    if (!el) return;
    // Measure once the first layout is done, so the chevrons are correct
    // before any scroll/resize event fires.
    const frame = requestAnimationFrame(syncChevrons);
    el.addEventListener('scroll', syncChevrons, { passive: true });
    window.addEventListener('resize', syncChevrons);
    return () => {
      cancelAnimationFrame(frame);
      el.removeEventListener('scroll', syncChevrons);
      window.removeEventListener('resize', syncChevrons);
    };
  }, [items]);

  const scroll = (direction: 'left' | 'right') => {
    const el = scrollRef.current;
    if (!el) return;
    const amount = el.clientWidth * 0.8;
    el.scrollBy({ left: direction === 'left' ? -amount : amount, behavior: 'smooth' });
  };

  if (items.length === 0) return null;

  const arrow =
    'grid h-9 w-9 place-items-center rounded bg-white/10 text-white transition-colors hover:bg-white/20 disabled:opacity-30';

  return (
    <section>
      <div className="wf-gutter mb-4 flex items-center justify-between gap-4">
        <h2 className="wf-display text-2xl text-white sm:text-3xl">{title}</h2>
        {(canScrollLeft || canScrollRight) && (
          <div className="hidden gap-2 sm:flex">
            <button
              type="button"
              onClick={() => scroll('left')}
              disabled={!canScrollLeft}
              className={arrow}
              aria-label={`Scroll ${title} left`}
            >
              <ChevronLeftIcon className="h-4 w-4" />
            </button>
            <button
              type="button"
              onClick={() => scroll('right')}
              disabled={!canScrollRight}
              className={arrow}
              aria-label={`Scroll ${title} right`}
            >
              <ChevronRightIcon className="h-4 w-4" />
            </button>
          </div>
        )}
      </div>

      <div ref={scrollRef} className="wf-row wf-gutter flex scroll-px-[clamp(1.25rem,4vw,4rem)] overflow-x-auto py-1.5">
        {items.map((item) => (
          <div
            key={item.id}
            className={`shrink-0 ${
              variant === 'poster' ? 'w-[160px] sm:w-[200px] lg:w-[232px]' : 'w-[280px] sm:w-[360px] lg:w-[440px]'
            }`}
          >
            <MediaCard content={item} variant={variant} showProgress={showProgress?.[item.id]} />
          </div>
        ))}
      </div>
    </section>
  );
}

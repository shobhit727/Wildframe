'use client';

/*
 * One title tile in a browse row or grid: artwork, an optional watch-progress bar,
 * and a caption. The tile links to the title's watch page. The artwork animates
 * only while the pointer or keyboard focus is on the tile.
 */
import Link from 'next/link';
import { useState } from 'react';
import { Content } from '@/types';
import { Artwork } from '@/components/common/Artwork';
import { formatDuration, genreLabel, releaseYear } from '@/utils/contentMeta';

interface MediaCardProps {
  content: Content;
  variant?: 'poster' | 'backdrop';
  showProgress?: number; // 0-100 watch progress
  /** Lead the caption with the title, for grids where titles are compared. */
  showCaption?: boolean;
}

/**
 * A single title tile. It links to the watch page, shows the progress bar when a
 * percentage is given, and shows the title as a caption only when showCaption is set.
 */
export function MediaCard({ content, variant = 'poster', showProgress, showCaption = false }: MediaCardProps) {
  // The artwork moves while it is pointed at or focused.
  const [live, setLive] = useState(false);
  const isPoster = variant === 'poster';
  const kind = content.type === 'movie' ? 'Film' : 'Series';
  const facts = [releaseYear(content), formatDuration(content.duration), genreLabel(content)].filter(Boolean);

  return (
    <Link
      href={`/watch/${content.id}`}
      className="group relative block"
      onPointerEnter={() => setLive(true)}
      onPointerLeave={() => setLive(false)}
      onFocus={() => setLive(true)}
      onBlur={() => setLive(false)}
    >
      <div className={`relative overflow-hidden bg-dark-900 ${isPoster ? 'aspect-[2/3]' : 'aspect-video'}`}>
        <Artwork content={content} variant={variant} playing={live} done={showProgress} />
        {showProgress !== undefined && showProgress > 0 && (
          <div className="absolute inset-x-0 bottom-0 h-2 bg-black/60">
            <div className="h-full bg-white" style={{ width: `${Math.min(showProgress, 100)}%` }} />
          </div>
        )}
      </div>

      <div className="px-1 pb-1 pt-2.5 text-sm leading-snug">
        <h3 className={showCaption ? 'truncate font-semibold text-white group-hover:text-brand-400' : 'sr-only'}>{content.title}</h3>
        <p className="flex min-w-0 gap-x-2.5 text-muted">
          <span>{kind}</span>
          {facts.slice(0, 2).map((fact) => (
            <span key={fact} className="truncate">{fact}</span>
          ))}
        </p>
      </div>
    </Link>
  );
}

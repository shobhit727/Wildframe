'use client';

import { useState } from 'react';
import { Content } from '@/types';
import { TitleArt } from '@/components/cast/TitleArt';

/** A title's own artwork, or its lead character when it has none or it fails. */
export function Artwork({
  content,
  variant = 'poster',
  lettering = true,
  playing = false,
  done,
}: {
  content: Content;
  variant?: 'poster' | 'backdrop';
  lettering?: boolean;
  playing?: boolean;
  /** Percentage watched; generated artwork is painted in that far. */
  done?: number;
}) {
  const src = variant === 'poster' ? content.poster : content.backdrop;
  const [failed, setFailed] = useState<string | null>(null);

  if (src && failed !== src) {
    return (
      <img
        src={src}
        alt=""
        loading="lazy"
        onError={() => setFailed(src)}
        className="absolute inset-0 h-full w-full object-cover"
      />
    );
  }
  return (
    <TitleArt
      seed={`${content.id}:${content.title}`}
      title={content.title}
      genre={content.genre}
      variant={variant}
      lettering={lettering}
      playing={playing}
      done={done}
    />
  );
}

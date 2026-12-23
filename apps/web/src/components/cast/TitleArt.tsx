'use client';

import { memo, useId, useMemo } from 'react';
import { FigureDrawing } from './Character';
import { hash } from './draw';
import { castFigure, heightOf, type Action } from './figures';
import { INK_SETS, lineOnly, painted, type Inks } from './inks';
import { useDrawing } from './useDrawing';

interface TitleArtProps {
  /** Fixes the drawing: the same seed always gives the same artwork. */
  seed: string;
  title: string;
  genre?: string;
  variant?: 'poster' | 'backdrop';
  lettering?: boolean;
  playing?: boolean;
  /** Percentage painted in, left to right; the rest is line only. */
  done?: number;
}

/** What a genre has its lead doing. Others leave it to the drawing. */
const DOING: Record<string, Action> = {
  action: 'run', thriller: 'run', adventure: 'walk', drama: 'slouch', documentary: 'walk',
  comedy: 'dance', music: 'dance', horror: 'prowl', fantasy: 'flap',
};

export const inksFor = (seed: string): Inks => INK_SETS[hash(`${seed}/inks`) % INK_SETS.length];
export const figureFor = (seed: string, genre?: string) => castFigure(seed, DOING[genre?.toLowerCase() ?? '']);

/** Advance widths of the title face for ASCII 32-126, in hundredths of an em. */
const WIDTHS = [
  20, 31, 50, 92, 89, 89, 77, 29, 36, 36, 48, 57, 27, 49, 27, 50, 92, 59, 84, 88,
  92, 88, 86, 78, 88, 86, 27, 27, 55, 62, 55, 76, 86, 94, 89, 94, 89, 87, 86, 92,
  92, 66, 88, 92, 80, 109, 92, 97, 89, 97, 88, 92, 94, 92, 90, 110, 88, 94, 86, 36,
  50, 36, 62, 53, 60, 74, 74, 71, 73, 72, 47, 74, 70, 35, 32, 75, 32, 110, 70, 74,
  73, 73, 58, 71, 51, 70, 70, 88, 68, 70, 67, 35, 25, 35, 80,
];
export const measure = (text: string) => [...text].reduce((sum, ch) => sum + (WIDTHS[ch.charCodeAt(0) - 32] ?? (ch.charCodeAt(0) >= 0x1100 ? 100 : 72)), 0) / 100;

/** Break into at most `max` lines so that the longest line is as short as it can be. */
function breakTitle(title: string, max: number): string[] {
  const words = title.trim().split(/\s+/).filter(Boolean);
  let best = [words.join(' ')];
  const widest = (lines: string[]) => Math.max(...lines.map(measure));
  const walk = (from: number, lines: string[]) => {
    if (from === words.length) {
      if (widest(lines) < widest(best) - 0.4) best = lines;
      return;
    }
    if (lines.length === max) return;
    for (let to = from + 1; to <= words.length; to++) {
      // An ampersand never stands on a line of its own.
      if (to === from + 1 && words[from].length === 1 && words.length > 2) continue;
      walk(to, [...lines, words.slice(from, to).join(' ')]);
    }
  };
  if (words.length > 1 && words.length < 9) walk(0, []);
  // Too many words to try every break: fill lines of roughly equal length.
  if (words.length >= 9) {
    const target = (measure(best[0]) / max) * 1.12;
    best = words.reduce<string[]>((lines, word) => {
      const last = lines[lines.length - 1];
      const fits = last !== undefined && (lines.length === max || measure(`${last} ${word}`) <= target);
      return fits ? [...lines.slice(0, -1), `${last} ${word}`] : [...lines, word];
    }, []);
  }
  return best;
}

/**
 * Artwork for a title that has none of its own: its lead character, on its own
 * ink, under its name. Hidden from assistive technology, because the name is
 * always present as text beside it.
 */
export const TitleArt = memo(function TitleArt({
  seed, title, genre, variant = 'poster', lettering = true, playing = false, done,
}: TitleArtProps) {
  const id = useId();
  const poster = variant === 'poster';
  const [w, h] = poster ? [200, 300] : [320, 180];
  const inks = inksFor(seed);
  const colours = useMemo(() => painted(inks), [inks]);
  const figure = useMemo(() => figureFor(seed, genre), [seed, genre]);
  const index = useDrawing(playing) % 12;
  const pick = hash(`${seed}/frame`);

  const margin = poster ? 13 : 14;
  const room = poster ? w - margin * 2 : w * 0.46;
  const lines = lettering ? breakTitle(title, poster ? 4 : 3) : [];
  const cap = poster ? 58 : 46;
  // Each line fills the measure, so short words shout.
  const sizes = lines.map((line) => Math.min(cap, room / measure(line)));
  const blockHeight = sizes.reduce((sum, size) => sum + size * 0.92, 0);

  // A close-up is cropped by the bottom edge; a full figure stands on the
  // floor. Either way the head stays clear of the lettering.
  const long = figure.action === 'prowl' || figure.action === 'flap';
  const tall = heightOf(figure);
  const top = poster ? margin + blockHeight + 4 : 8;
  // Only where the crop still leaves the whole face in the picture.
  const close = pick % 3 === 0 && !long && (h - top) / 1.55 >= (poster ? 122 : 100);
  const foot = h - (poster ? 18 : 12);
  const scale = close ? (poster ? 1.55 : 1.4) : Math.min(poster ? (long ? 0.8 : 1.25) : 0.8, (foot - top) / tall);
  const x = poster ? (long ? w * 0.45 : w * (0.46 + (pick % 5) * 0.03)) : lettering ? w * 0.78 : w * 0.56;
  const y = close ? top + tall * scale : foot;
  const floor = h - (poster ? 46 : 32);

  const scene = (line: boolean) => (
    <>
      <rect width={w} height={h} fill={line ? '#130c33' : inks.ground} />
      <rect y={floor} width={w} height={h} fill={line ? '#130c33' : inks.floor} />
      <g fill={line ? '#a9d0ff' : inks.type} fontFamily='"Dela Gothic One", Archivo, sans-serif'>
        {lines.map((text, i) => {
          const above = sizes.slice(0, i).reduce((sum, size) => sum + size * 0.92, 0);
          return (
            <text key={i} x={margin} y={margin + above + sizes[i] * 0.78} fontSize={sizes[i].toFixed(2)}>
              {text}
            </text>
          );
        })}
      </g>
      <g transform={`translate(${x.toFixed(1)} ${y.toFixed(1)}) scale(${scale.toFixed(3)})`}>
        <FigureDrawing figure={figure} index={index} colours={line ? LINE : colours} />
      </g>
    </>
  );

  return (
    <svg viewBox={`0 0 ${w} ${h}`} preserveAspectRatio="xMidYMid slice" className="absolute inset-0 h-full w-full select-none" aria-hidden="true">
      {done === undefined ? (
        scene(false)
      ) : (
        <>
          {scene(true)}
          <clipPath id={id}><rect width={(w * Math.max(0, Math.min(100, done))) / 100} height={h} /></clipPath>
          <g clipPath={`url(#${id})`}>{scene(false)}</g>
        </>
      )}
    </svg>
  );
});

const LINE = lineOnly('#a9d0ff', '#130c33');

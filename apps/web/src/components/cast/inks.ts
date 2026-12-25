/**
 * The house inks: flat blue and violet, nothing blended. Red appears only
 * inside a mouth. Each set names the ground a title stands on, the floor under
 * it, and what the figure is painted with.
 */
import type { Paint } from './figures';

export const INK = '#0f0928';

export interface Inks {
  ground: string;
  floor: string;
  /** Lettering that reads on the ground. */
  type: string;
  skin: string;
  cloth: string;
  accent: string;
}

export const COBALT: Inks = { ground: '#3f39f5', floor: '#1d1250', type: '#ffffff', skin: '#c5a6ff', cloth: '#8a3ffc', accent: '#a9d0ff' };
export const VIOLET: Inks = { ground: '#8a3ffc', floor: '#1d1250', type: '#ffffff', skin: '#a9d0ff', cloth: '#3f39f5', accent: '#ffffff' };

export const INK_SETS: readonly Inks[] = [
  COBALT,
  { ground: '#c5a6ff', floor: '#8a3ffc', type: INK, skin: '#5a54ff', cloth: '#a9d0ff', accent: '#ffffff' },
  VIOLET,
  { ground: '#a9d0ff', floor: '#3f39f5', type: INK, skin: '#9a55ff', cloth: '#3f39f5', accent: '#c5a6ff' },
  { ground: '#1d1250', floor: '#8a3ffc', type: '#ffffff', skin: '#a9d0ff', cloth: '#8a3ffc', accent: '#c5a6ff' },
  { ground: '#ffffff', floor: '#a9d0ff', type: '#3f39f5', skin: '#8a3ffc', cloth: '#3f39f5', accent: '#a9d0ff' },
];

export type Colours = Record<Paint, string>;

/** Finished: every part in its own ink. */
export const painted = (inks: Inks): Colours => ({
  ink: INK, skin: inks.skin, cloth: inks.cloth, accent: inks.accent, white: '#ffffff', red: '#ff4a5f',
});

/** Not finished yet: the line alone, on whatever paper it was drawn on. */
export const lineOnly = (line: string, paper: string): Colours => ({
  ink: line, skin: paper, cloth: paper, accent: paper, white: paper, red: paper,
});

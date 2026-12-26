import { Content } from '@/types';

/** "1h 38m", "42m", or an empty string when the length is unknown. */
export function formatDuration(minutes: number): string {
  if (!minutes || minutes < 1) return '';
  const h = Math.floor(minutes / 60);
  const m = minutes % 60;
  if (h === 0) return `${m}m`;
  return m === 0 ? `${h}h` : `${h}h ${m}m`;
}

export function releaseYear(content: Content): string {
  return content.releaseDate?.split('-')[0] ?? '';
}

/** Percentage of the audience score, or an empty string when nobody has scored it. */
export function audienceScore(content: Content): string {
  return content.matchPercentage > 0 ? `${Math.round(content.matchPercentage)}% audience score` : '';
}

/** The normaliser files titles without a genre under "Other"; that is not a genre to show. */
export function genreLabel(content: Content): string {
  return content.genre && content.genre !== 'Other' ? content.genre : '';
}

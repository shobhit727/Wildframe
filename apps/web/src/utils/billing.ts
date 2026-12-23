import type { Subscription } from '@/types';

/** "May 18, 2033", or null when there is no usable date. */
export function formatAccessEnd(iso: string | null | undefined): string | null {
  if (!iso) return null;
  // billing-service stores UTC; a timestamp without an offset is still UTC.
  const date = new Date(/(Z|[+-]\d\d:?\d\d)$/.test(iso) ? iso : `${iso}Z`);
  if (Number.isNaN(date.getTime())) return null;
  return date.toLocaleDateString('en-US', { month: 'long', day: 'numeric', year: 'numeric' });
}

/** A paid plan that has been cancelled and is running out its paid period. */
export function isCancellationPending(sub: Subscription | null | undefined): boolean {
  return !!sub?.cancel_at_period_end && sub.tier !== 'avod';
}

export function pendingCancellationText(endsAt: string | null | undefined): string {
  const date = formatAccessEnd(endsAt);
  return date
    ? `Premium until ${date}. You won’t be charged again.`
    : 'Premium ends with the period you have paid for. You won’t be charged again.';
}

export const NOT_CANCELLED_MESSAGE =
  'Your plan was NOT cancelled and you are still being charged for Premium. Try again, and contact support if it keeps failing.';

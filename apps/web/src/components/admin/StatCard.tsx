/**
 * StatCard: one figure from the stats API, with an optional line of context.
 * It takes no trend: the API reports current totals only, so there is nothing
 * to compare them with.
 */
import { ReactNode } from 'react';
import Link from 'next/link';

interface StatCardProps {
  label: string;
  value: ReactNode;
  hint?: string;
  /** Where the figure can be acted on. */
  href?: string;
}

/** Shows one total as a box. With href it becomes a link to the page where the figure can be acted on. */
export function StatCard({ label, value, hint, href }: StatCardProps) {
  const body = (
    <>
      <p className="text-sm font-medium text-dark-100">{label}</p>
      <p className="wf-display mt-2 text-4xl tabular-nums text-white">{value}</p>
      {hint && <p className="mt-2 text-sm text-muted">{hint}</p>}
    </>
  );
  const box = 'block rounded-xl bg-zinc-900 p-5';
  return href ? (
    <Link href={href} className={`${box} transition-colors hover:bg-zinc-800`}>{body}</Link>
  ) : (
    <div className={box}>{body}</div>
  );
}

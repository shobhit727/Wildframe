import { ReactNode } from 'react';
import { Character } from '@/components/cast/Character';
import { lineOnly } from '@/components/cast/inks';

/** Says what is missing and what to do about it, beside someone not yet painted in. */
export function EmptyState({
  title,
  children,
  action,
  level = 3,
}: {
  title: string;
  children: ReactNode;
  action?: ReactNode;
  /** 1 when this is all there is on the page. */
  level?: 1 | 3;
}) {
  const Heading = level === 1 ? 'h1' : 'h3';
  return (
    <div className="flex flex-col items-start gap-8 py-8 sm:flex-row sm:items-end sm:gap-12">
      <Character name={title} action="slouch" colours={ROUGH} className="h-56 w-auto shrink-0 sm:order-2 sm:h-72" />
      <div className="max-w-lg sm:pb-6">
        <Heading className="wf-display text-3xl text-white sm:text-4xl">{title}</Heading>
        <p className="mt-3 text-lg leading-relaxed text-muted">{children}</p>
        {action && <div className="mt-6">{action}</div>}
      </div>
    </div>
  );
}

const ROUGH = lineOnly('#a9d0ff', '#130c33');

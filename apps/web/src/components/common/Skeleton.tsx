'use client';

export function ContentSkeleton({ wide = false }: { wide?: boolean }) {
  return (
    <div>
      <div className={`shimmer w-full ${wide ? 'aspect-video' : 'aspect-[2/3]'}`} />
      <div className="shimmer mt-3 h-3.5 w-3/5 rounded" />
    </div>
  );
}

/** Column rhythm shared by every grid of titles and its skeleton. */
export const POSTER_GRID = 'grid grid-cols-2 gap-y-6 sm:grid-cols-3 lg:grid-cols-4 xl:grid-cols-5 2xl:grid-cols-6';
export const STILL_GRID = 'grid grid-cols-1 gap-y-6 min-[560px]:grid-cols-2 lg:grid-cols-3';

export function ContentGridSkeleton({ count = 6, wide = false }: { count?: number; wide?: boolean }) {
  return (
    <div className={wide ? STILL_GRID : POSTER_GRID}>
      {Array.from({ length: count }).map((_, i) => (
        <ContentSkeleton key={i} wide={wide} />
      ))}
    </div>
  );
}

/** Loading placeholder for one horizontal row of titles: a heading bar and eight tiles. */
export function RowSkeleton() {
  return (
    <section className="wf-gutter overflow-hidden">
      <div className="shimmer mb-4 h-6 w-44 rounded" />
      <div className="flex">
        {Array.from({ length: 8 }).map((_, i) => (
          <div key={i} className="w-[160px] shrink-0 sm:w-[200px] lg:w-[232px]">
            <ContentSkeleton />
          </div>
        ))}
      </div>
    </section>
  );
}

export function HeroSkeleton() {
  return (
    <div className="shimmer min-h-[42rem] lg:min-h-screen" />
  );
}

export function ProfileSkeleton() {
  return (
    <div className="space-y-6">
      <div className="shimmer h-10 w-48 rounded" />
      <div className="shimmer h-64 w-full rounded-xl" />
    </div>
  );
}

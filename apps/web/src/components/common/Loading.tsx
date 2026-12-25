import { Character } from '@/components/cast/Character';

/** Full-page wait: someone running to fetch it. */
export function Loading({ label }: { label: string }) {
  return (
    <div className="flex min-h-screen flex-col items-center justify-center gap-4 bg-night" role="status">
      <Character name="runner" action="run" className="h-40 w-auto" />
      <p className="text-base text-muted">{label}</p>
    </div>
  );
}

'use client';

import { setPaused, useMotion } from './useDrawing';

/**
 * Stops and restarts the moving characters. Shown only while some are on the
 * page, and not at all under reduced motion, where they never move.
 */
export function MotionToggle() {
  const { moving, paused } = useMotion();
  if (!moving) return null;
  const label = paused ? 'Play animation' : 'Pause animation';
  return (
    <button
      type="button"
      onClick={() => setPaused(!paused)}
      aria-label={label}
      title={label}
      className="fixed bottom-3 right-3 z-40 grid h-11 w-11 place-items-center rounded-full border-2 border-white bg-ink text-white motion-reduce:hidden"
    >
      <svg viewBox="0 0 16 16" className="h-4 w-4" fill="currentColor" aria-hidden="true">
        {paused ? <path d="M4 2l10 6-10 6z" /> : <path d="M3 2h4v12H3zM9 2h4v12H9z" />}
      </svg>
    </button>
  );
}

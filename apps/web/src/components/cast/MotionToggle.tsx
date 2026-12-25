'use client';

import { setPaused, useMotion } from './useDrawing';

/** Pause or play every drawing. Hidden under reduced motion, where none move. */
export function PauseButton({ className }: { className: string }) {
  const { paused } = useMotion();
  const label = paused ? 'Play animation' : 'Pause animation';
  return (
    <button
      type="button"
      onClick={() => setPaused(!paused)}
      aria-label={label}
      title={label}
      className={`${className} z-40 grid h-11 w-11 place-items-center rounded-full border-2 border-white bg-ink text-white motion-reduce:hidden`}
    >
      <svg viewBox="0 0 16 16" className="h-4 w-4" fill="currentColor" aria-hidden="true">
        {paused ? <path d="M4 2l10 6-10 6z" /> : <path d="M3 2h4v12H3zM9 2h4v12H9z" />}
      </svg>
    </button>
  );
}

/**
 * The page-wide control, fixed in the corner. Shown only while moving characters
 * without a button of their own are on screen.
 */
export function MotionToggle() {
  const { moving } = useMotion();
  return moving ? <PauseButton className="fixed bottom-3 right-3" /> : null;
}

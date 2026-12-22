'use client';

import { useEffect, useState } from 'react';

const REDUCED = '(prefers-reduced-motion: reduce)';

/**
 * Counts drawings at twelve a second while `playing`. It holds still for
 * visitors who ask for less motion, and while the tab is hidden.
 */
export function useDrawing(playing: boolean): number {
  const [count, setCount] = useState(0);
  useEffect(() => {
    if (!playing) return;
    if (typeof window.matchMedia === 'function' && window.matchMedia(REDUCED).matches) return;
    const timer = setInterval(() => {
      if (!document.hidden) setCount((c) => c + 1);
    }, 1000 / 12);
    return () => clearInterval(timer);
  }, [playing]);
  return count;
}

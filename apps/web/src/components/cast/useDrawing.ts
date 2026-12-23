'use client';

import { useEffect, useState, type RefObject } from 'react';

const REDUCED = '(prefers-reduced-motion: reduce)';

/**
 * Counts drawings at twelve a second while `playing`. It holds still for
 * visitors who ask for less motion, while the tab is hidden, and while `stage`
 * is out of view or not displayed.
 */
export function useDrawing(playing: boolean, stage?: RefObject<Element | null>): number {
  const [count, setCount] = useState(0);
  useEffect(() => {
    if (!playing) return;
    const reduced = typeof window.matchMedia === 'function' ? window.matchMedia(REDUCED) : null;
    let inView = true;
    let observer: IntersectionObserver | undefined;
    if (stage?.current && typeof IntersectionObserver === 'function') {
      observer = new IntersectionObserver(([entry]) => {
        inView = entry.isIntersecting;
      });
      observer.observe(stage.current);
    }
    const timer = setInterval(() => {
      if (inView && !document.hidden && !reduced?.matches) setCount((c) => c + 1);
    }, 1000 / 12);
    return () => {
      clearInterval(timer);
      observer?.disconnect();
    };
  }, [playing, stage]);
  return count;
}

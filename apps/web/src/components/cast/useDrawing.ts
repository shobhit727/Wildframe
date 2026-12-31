'use client';

/*
 * The "drawing" motion for the animated characters on the site, and the one
 * page-wide pause switch that stops them. The pause choice is saved in the browser's
 * localStorage. Motion stops by itself for visitors with reduced-motion settings,
 * hidden tabs, and figures that are scrolled out of view.
 */
import { useEffect, useState, useSyncExternalStore, type RefObject } from 'react';

const REDUCED = '(prefers-reduced-motion: reduce)';
const KEY = 'wf-motion-paused';

const listeners = new Set<() => void>();
const changed = () => listeners.forEach((listener) => listener());
const subscribe = (listener: () => void) => {
  listeners.add(listener);
  return () => void listeners.delete(listener);
};

let moving = 0;
let paused: boolean | undefined;

/** The viewer's choice, remembered in this browser where storage allows it. */
function isPaused(): boolean {
  if (paused === undefined) {
    try {
      paused = window.localStorage.getItem(KEY) === '1';
    } catch {
      paused = false;
    }
  }
  return paused;
}

/** Sets the page-wide pause, saves it in localStorage if possible, and tells every listener. */
export function setPaused(value: boolean) {
  paused = value;
  try {
    window.localStorage.setItem(KEY, value ? '1' : '0');
  } catch {
    // Without storage the choice lasts until the page is left.
  }
  changed();
}

/** For the pause control: is anything on the page set to move, and is it held? */
export function useMotion() {
  return {
    moving: useSyncExternalStore(subscribe, () => moving > 0, () => false),
    paused: useSyncExternalStore(subscribe, isPaused, () => false),
  };
}

/**
 * Counts drawings at twelve a second while `playing`. It holds still for
 * visitors who ask for less motion or press pause, while the tab is hidden, and
 * while `stage` is out of view or not displayed. A drawing with `ownControl`
 * carries its own pause button and does not call up the page-wide one.
 */
export function useDrawing(playing: boolean, stage?: RefObject<Element | null>, ownControl = false): number {
  const [count, setCount] = useState(0);
  const held = useSyncExternalStore(subscribe, isPaused, () => false);
  useEffect(() => {
    if (!playing || ownControl) return;
    // Counted only while on screen, so that no control shows for a hidden figure.
    let counted = false;
    const count = (seen: boolean) => {
      if (seen === counted) return;
      counted = seen;
      moving += seen ? 1 : -1;
      changed();
    };
    let observer: IntersectionObserver | undefined;
    if (stage?.current && typeof IntersectionObserver === 'function') {
      observer = new IntersectionObserver(([entry]) => count(entry.isIntersecting));
      observer.observe(stage.current);
    } else count(true);
    return () => {
      observer?.disconnect();
      count(false);
    };
  }, [playing, stage, ownControl]);
  useEffect(() => {
    if (!playing || held) return;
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
  }, [playing, held, stage]);
  return count;
}

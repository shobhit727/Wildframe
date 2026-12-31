// Tests for the cast drawings: which figure a title gets, the drawing clock, and the shared pause switch.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, renderHook, screen } from '@testing-library/react';

import { castFigure, drawing, DRAWINGS } from '@/components/cast/figures';
import { hash, random } from '@/components/cast/draw';
import { setPaused, useDrawing } from '@/components/cast/useDrawing';
import { MotionToggle } from '@/components/cast/MotionToggle';
import { TitleArt } from '@/components/cast/TitleArt';

describe('castFigure and drawing', () => {
  it('gives the same figure and the same marks for the same seed', () => {
    expect(castFigure('Neon Drift')).toEqual(castFigure('Neon Drift'));
    for (let i = 0; i < DRAWINGS; i++) {
      expect(drawing(castFigure('Neon Drift'), i)).toEqual(drawing(castFigure('Neon Drift'), i));
    }
  });

  it('gives different artwork for different seeds', () => {
    const seeds = ['Neon Drift', 'Orbital Drift', 'Static Bloom', 'Solar Winter', 'Night Shift'];
    const outputs = new Set(seeds.map((s) => JSON.stringify(drawing(castFigure(s), 0))));
    expect(outputs.size).toBe(seeds.length);
  });

  it('honours an explicit action and otherwise picks one deterministically', () => {
    expect(castFigure('x', 'run').action).toBe('run');
    expect(castFigure('y').action).toBe(castFigure('y').action);
  });

  it('draws a different picture from one frame to the next', () => {
    const figure = castFigure('Neon Drift');
    expect(JSON.stringify(drawing(figure, 0))).not.toBe(JSON.stringify(drawing(figure, 1)));
  });

  it('wraps frame indexes, including negative ones', () => {
    const figure = castFigure('Neon Drift');
    expect(drawing(figure, DRAWINGS + 2)).toEqual(drawing(figure, 2));
    expect(drawing(figure, -1)).toEqual(drawing(figure, DRAWINGS - 1));
  });
});

describe('draw helpers', () => {
  it('hash and random are repeatable and sensitive to their input', () => {
    expect(hash('a')).toBe(hash('a'));
    expect(hash('a')).not.toBe(hash('b'));
    const [a, b] = [random(1), random(1)];
    expect([a(), a(), a()]).toEqual([b(), b(), b()]);
    expect(random(1)()).not.toBe(random(2)());
  });
});

describe('TitleArt', () => {
  const html = (seed: string, title = 'Neon Drift') =>
    render(<TitleArt seed={seed} title={title} />).container.innerHTML;

  it('renders the same artwork for the same seed', () => {
    expect(html('c-1:Neon Drift')).toBe(html('c-1:Neon Drift'));
  });

  it('renders different artwork for different seeds', () => {
    expect(html('c-1:Neon Drift')).not.toBe(html('c-2:Neon Drift'));
  });

  it('is hidden from assistive technology', () => {
    const { container } = render(<TitleArt seed="s" title="Neon Drift" />);
    expect(container.querySelector('svg')).toHaveAttribute('aria-hidden', 'true');
  });

  it('puts the title in the picture only when lettering is on', () => {
    const on = render(<TitleArt seed="s" title="Neon Drift" />).container;
    expect(on.textContent).toContain('Neon');
    const off = render(<TitleArt seed="s" title="Neon Drift" lettering={false} />).container;
    expect(off.querySelectorAll('text')).toHaveLength(0);
  });

  it('wraps a title of nine or more words over several lines, keeping every word', () => {
    const title = 'The Very Long And Rather Winding Tale Of Nine Words';
    const { container } = render(<TitleArt seed="s" title={title} />);
    const lines = Array.from(container.querySelectorAll('text')).map((t) => t.textContent ?? '');
    expect(lines.length).toBeGreaterThan(1);
    expect(lines.length).toBeLessThanOrEqual(4);
    expect(lines.join(' ')).toBe(title);
  });

  it('paints only part of the artwork when told how much has been watched', () => {
    const full = render(<TitleArt seed="s" title="T" />).container;
    expect(full.querySelector('clipPath')).toBeNull();
    const half = render(<TitleArt seed="s" title="T" done={50} />).container;
    expect(half.querySelector('clipPath rect')).toHaveAttribute('width', '100');
  });
});

describe('useDrawing', () => {
  let reduced: { matches: boolean };
  let intersect: ((entries: { isIntersecting: boolean }[]) => void) | undefined;

  beforeEach(() => {
    vi.useFakeTimers();
    reduced = { matches: false };
    vi.stubGlobal('matchMedia', () => reduced);
    intersect = undefined;
    vi.stubGlobal(
      'IntersectionObserver',
      class {
        constructor(cb: (entries: { isIntersecting: boolean }[]) => void) {
          intersect = cb;
        }
        observe() {}
        disconnect() {}
      },
    );
  });
  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  const tick = (ms: number) => act(() => void vi.advanceTimersByTime(ms));

  it('counts drawings at about twelve a second while playing', () => {
    const { result } = renderHook(() => useDrawing(true));
    tick(1000);
    expect(result.current).toBeGreaterThanOrEqual(11);
    expect(result.current).toBeLessThanOrEqual(13);
  });

  it('stays still when not playing', () => {
    const { result } = renderHook(() => useDrawing(false));
    tick(2000);
    expect(result.current).toBe(0);
  });

  it('stays still under reduced motion', () => {
    reduced.matches = true;
    const { result } = renderHook(() => useDrawing(true));
    tick(2000);
    expect(result.current).toBe(0);
  });

  it('stops when reduced motion is switched on part-way, and resumes when it is off', () => {
    const { result } = renderHook(() => useDrawing(true));
    tick(500);
    const moving = result.current;
    expect(moving).toBeGreaterThan(0);

    reduced.matches = true;
    tick(1000);
    expect(result.current).toBe(moving);

    reduced.matches = false;
    tick(500);
    expect(result.current).toBeGreaterThan(moving);
  });

  it('stops while its stage is out of view and resumes when it returns', () => {
    const stage = { current: document.createElement('div') };
    const { result } = renderHook(() => useDrawing(true, stage));
    tick(500);
    const seen = result.current;
    expect(seen).toBeGreaterThan(0);

    act(() => intersect?.([{ isIntersecting: false }]));
    tick(1000);
    expect(result.current).toBe(seen);

    act(() => intersect?.([{ isIntersecting: true }]));
    tick(500);
    expect(result.current).toBeGreaterThan(seen);
  });

  it('stops counting after it unmounts', () => {
    const { result, unmount } = renderHook(() => useDrawing(true));
    tick(500);
    unmount();
    const last = result.current;
    tick(1000);
    expect(result.current).toBe(last);
  });
});

describe('pause control', () => {
  afterEach(() => {
    act(() => setPaused(false));
    vi.useRealTimers();
  });

  it('shows only while something moves, and holds it when pressed', () => {
    vi.useFakeTimers();
    expect(render(<MotionToggle />).container.querySelector('button')).toBeNull();
    const { result } = renderHook(() => useDrawing(true));

    fireEvent.click(screen.getByRole('button', { name: 'Pause animation' }));
    const held = result.current;
    act(() => void vi.advanceTimersByTime(2000));

    expect(result.current).toBe(held);
    fireEvent.click(screen.getByRole('button', { name: 'Play animation' }));
    act(() => void vi.advanceTimersByTime(500));
    expect(result.current).toBeGreaterThan(held);
  });
});

describe('pause control and hidden figures', () => {
  afterEach(() => vi.unstubAllGlobals());

  it('does not show for a figure that is not on screen', () => {
    vi.stubGlobal(
      'IntersectionObserver',
      class {
        constructor(private cb: (entries: { isIntersecting: boolean }[]) => void) {}
        observe() {
          this.cb([{ isIntersecting: false }]);
        }
        disconnect() {}
      },
    );
    const stage = { current: document.createElement('div') };
    render(<MotionToggle />);
    renderHook(() => useDrawing(true, stage));

    expect(screen.queryByRole('button')).toBeNull();
  });
});

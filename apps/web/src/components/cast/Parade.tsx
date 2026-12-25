'use client';

import { useEffect, useMemo, useRef } from 'react';
import { castFigure, drawing, type Mark } from './figures';
import { COBALT, INK, INK_SETS, lineOnly, painted } from './inks';
import { useDrawing } from './useDrawing';
import { PauseButton } from './MotionToggle';

const HEIGHT = 300;
const FLOOR = 268;
const SPACING = 236;
/** Ground covered per drawing, matched to the stride so feet do not slide. */
const STEP = 9;

const NAMES = ['wade', 'three', 'grit', 't13', 'pip', 't4', 'moth', 't17', 'odd', 't9'];

const shapes = new WeakMap<Mark[], Path2D[]>();
const shapesOf = (marks: Mark[]) => {
  let kept = shapes.get(marks);
  if (!kept) shapes.set(marks, (kept = marks.map((mark) => new Path2D(mark.d))));
  return kept;
};

/**
 * The cast walks through the three stages of a cartoon: blue rough, inked
 * line, finished paint. Each figure changes as it crosses from one sheet to
 * the next.
 */
export function Parade({ width = 1440, className = '' }: { width?: number; className?: string }) {
  const stage = useRef<HTMLCanvasElement>(null);
  const tick = useDrawing(true, stage, true);
  const count = Math.ceil(width / SPACING) + 2;
  const loop = count * SPACING;
  const cast = useMemo(
    () =>
      Array.from({ length: count }, (_, i) => ({
        figure: castFigure(NAMES[i % NAMES.length], i % 4 === 3 ? 'prowl' : 'walk'),
        colours: painted({ ...INK_SETS[[2, 1, 4, 3][i % 4]], skin: ['#c5a6ff', '#a9d0ff', '#ffffff', '#9a55ff'][i % 4] }),
      })),
    [count],
  );

  const third = width / 3;
  const sheets = [
    { paper: '#cfe4ff', floor: '#cfe4ff', colours: lineOnly('#5b8dff', '#cfe4ff') },
    { paper: '#ffffff', floor: '#ffffff', colours: lineOnly(INK, '#ffffff') },
    { paper: COBALT.ground, floor: COBALT.floor, colours: null },
  ];

  // Painted on a canvas: the same paths as SVG elements cost the main thread
  // several times as much to restyle and repaint twelve times a second.
  useEffect(() => {
    const canvas = stage.current;
    const context = canvas?.getContext('2d');
    if (!canvas || !context) return;
    const paint = () => {
      const pixels = Math.round(canvas.clientWidth * Math.min(2, window.devicePixelRatio || 1));
      if (!pixels) return;
      if (canvas.width !== pixels) {
        canvas.width = pixels;
        canvas.height = Math.round((pixels * HEIGHT) / width);
      }
      const scale = pixels / width;
      sheets.forEach((sheet, s) => {
        const left = s * third;
        context.save();
        context.setTransform(scale, 0, 0, scale, 0, 0);
        context.beginPath();
        context.rect(left, 0, third + 0.5, HEIGHT);
        context.clip();
        context.fillStyle = sheet.paper;
        context.fillRect(left, 0, third + 0.5, HEIGHT);
        context.fillStyle = sheet.floor;
        context.fillRect(left, FLOOR - 14, third + 0.5, HEIGHT);
        if (s < 2) {
          context.fillStyle = s ? INK : '#5b8dff';
          context.fillRect(left, FLOOR - 1, third, 2.5);
        }
        cast.forEach((member, i) => {
          const x = ((i * SPACING + tick * STEP) % loop) - SPACING * 0.75;
          if (x < left - 150 || x > left + third + 150) return;
          const marks = drawing(member.figure, (tick + i * 5) % 12);
          const colours = sheet.colours ?? member.colours;
          context.setTransform(scale, 0, 0, scale, x * scale, FLOOR * scale);
          shapesOf(marks).forEach((shape, m) => {
            context.fillStyle = colours[marks[m].paint];
            context.fill(shape);
          });
        });
        context.restore();
      });
    };
    paint();
    window.addEventListener('resize', paint);
    return () => window.removeEventListener('resize', paint);
  });

  return (
    <div className={`relative ${className}`}>
      <canvas ref={stage} className="block w-full" style={{ aspectRatio: `${width} / ${HEIGHT}` }} aria-hidden="true" />
      <PauseButton className="absolute bottom-3 right-3" />
    </div>
  );
}

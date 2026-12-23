'use client';

import { useId, useMemo, useRef } from 'react';
import { FigureDrawing } from './Character';
import { castFigure } from './figures';
import { COBALT, INK, INK_SETS, lineOnly, painted } from './inks';
import { useDrawing } from './useDrawing';

const HEIGHT = 300;
const FLOOR = 268;
const SPACING = 236;
/** Ground covered per drawing, matched to the stride so feet do not slide. */
const STEP = 9;

const NAMES = ['wade', 'three', 'grit', 't13', 'pip', 't4', 'moth', 't17', 'odd', 't9'];

/**
 * The cast walks through the three stages of a cartoon: blue rough, inked
 * line, finished paint. Each figure changes as it crosses from one sheet to
 * the next.
 */
export function Parade({ width = 1440, className = '' }: { width?: number; className?: string }) {
  const id = useId();
  const stage = useRef<SVGSVGElement>(null);
  const tick = useDrawing(true, stage);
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

  return (
    <svg ref={stage} viewBox={`0 0 ${width} ${HEIGHT}`} className={`block w-full ${className}`} aria-hidden="true">
      {sheets.map((sheet, s) => (
        <g key={s} clipPath={`url(#${id}-${s})`}>
          <clipPath id={`${id}-${s}`}>
            <rect x={s * third} y="0" width={third + 0.5} height={HEIGHT} />
          </clipPath>
          <rect x={s * third} width={third + 0.5} height={HEIGHT} fill={sheet.paper} />
          <rect x={s * third} y={FLOOR - 14} width={third + 0.5} height={HEIGHT} fill={sheet.floor} />
          {s < 2 && <rect x={s * third} y={FLOOR - 1} width={third} height="2.5" fill={s ? INK : '#5b8dff'} />}
          {cast.map((member, i) => {
            const x = ((i * SPACING + tick * STEP) % loop) - SPACING * 0.75;
            if (x < s * third - 150 || x > (s + 1) * third + 150) return null;
            return (
              <g key={i} transform={`translate(${x} ${FLOOR})`}>
                <FigureDrawing figure={member.figure} index={(tick + i * 5) % 12} colours={sheet.colours ?? member.colours} />
              </g>
            );
          })}
        </g>
      ))}
    </svg>
  );
}

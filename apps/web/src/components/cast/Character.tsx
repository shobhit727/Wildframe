'use client';

import { memo, useMemo, useRef } from 'react';
import { castFigure, drawing, type Action, type Figure } from './figures';
import { VIOLET, painted, type Colours } from './inks';
import { useDrawing } from './useDrawing';

/** One drawing of a figure, for use inside an <svg>. */
export const FigureDrawing = memo(function FigureDrawing({ figure, index, colours }: { figure: Figure; index: number; colours: Colours }) {
  const marks = useMemo(() => drawing(figure, index), [figure, index]);
  return (
    <>
      {marks.map((mark, i) => (
        <path key={i} d={mark.d} fill={colours[mark.paint]} />
      ))}
    </>
  );
});

const DEFAULT = painted(VIOLET);

/** A single member of the cast, alone on the page. Decorative: the text beside it carries the meaning. */
export function Character({
  name,
  action,
  colours = DEFAULT,
  playing = true,
  viewBox,
  className = '',
}: {
  name: string;
  action?: Action;
  colours?: Colours;
  playing?: boolean;
  viewBox?: string;
  className?: string;
}) {
  const figure = useMemo(() => castFigure(name, action), [name, action]);
  const stage = useRef<SVGSVGElement>(null);
  const index = useDrawing(playing, stage) % 12;
  return (
    <svg ref={stage} viewBox={viewBox ?? (action === 'prowl' ? '-120 -165 255 175' : '-120 -225 240 235')} className={className} aria-hidden="true">
      <FigureDrawing figure={figure} index={index} colours={colours} />
    </svg>
  );
}

/**
 * FilterBar — search input + slot for extra controls (status filter, etc).
 */
import clsx from 'clsx';
import { ReactNode } from 'react';
import { SearchIcon } from './icons';

interface FilterBarProps {
  value: string;
  onChange: (v: string) => void;
  placeholder?: string;
  left?: ReactNode;
  right?: ReactNode;
}

/** A search box with optional controls on its left and right (for example a status filter). */
export function FilterBar({
  value,
  onChange,
  placeholder = 'Search…',
  left,
  right,
}: FilterBarProps) {
  return (
    <div className="flex flex-col gap-3 sm:flex-row sm:items-center sm:justify-between">
      <div className="flex flex-1 flex-col gap-3 sm:flex-row sm:items-center">
        <div className="relative w-full sm:max-w-xs sm:flex-1">
          <SearchIcon className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-muted" />
          <input
            type="text"
            value={value}
            onChange={(e) => onChange(e.target.value)}
            placeholder={placeholder}
            className={clsx(
              'w-full rounded-lg border border-white/10 bg-zinc-900/60 py-2 pl-9 pr-3 text-sm text-white',
              'placeholder:text-muted focus:border-brand focus:outline-none focus:ring-2 focus:ring-brand/40',
            )}
          />
        </div>
        {left}
      </div>
      {right}
    </div>
  );
}

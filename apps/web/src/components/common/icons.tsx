/** Line icons shared by the viewer pages. Decorative: label the control. */
import { SVGProps } from 'react';

function icon(path: string) {
  return function Icon({ className = 'h-5 w-5', ...rest }: SVGProps<SVGSVGElement>) {
    return (
      <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth={2} strokeLinecap="round" strokeLinejoin="round" aria-hidden="true" className={`shrink-0 ${className}`} {...rest}>
        <path d={path} />
      </svg>
    );
  };
}

export const SearchIcon = icon('M20 20l-4.2-4.2M18 11a7 7 0 1 1-14 0 7 7 0 0 1 14 0z');
export const CloseIcon = icon('M6 6l12 12M18 6L6 18');
export const PlusIcon = icon('M12 5v14M5 12h14');
export const CheckIcon = icon('M5 12.5l4.5 4.5L19 7.5');
export const ChevronLeftIcon = icon('M15 5l-7 7 7 7');
export const ChevronRightIcon = icon('M9 5l7 7-7 7');
export const ChevronDownIcon = icon('M5 9l7 7 7-7');
export const ArrowLeftIcon = icon('M11 6l-6 6 6 6M5 12h14');

export function PlayIcon({ className = 'h-5 w-5' }: { className?: string }) {
  return (
    <svg viewBox="0 0 24 24" fill="currentColor" aria-hidden="true" className={`shrink-0 ${className}`}>
      <path d="M7 4.8v14.4a1 1 0 0 0 1.5.87l12-7.2a1 1 0 0 0 0-1.74l-12-7.2A1 1 0 0 0 7 4.8z" />
    </svg>
  );
}

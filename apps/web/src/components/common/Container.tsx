'use client';

/*
 * A centred page wrapper: it limits the width to the largest layout size and adds
 * side padding. Pages use it so their content lines up the same way everywhere.
 */
import { clsx } from 'clsx';

interface ContainerProps {
  children: React.ReactNode;
  className?: string;
}

export function Container({ children, className }: ContainerProps) {
  return <div className={clsx('max-w-7xl mx-auto px-4', className)}>{children}</div>;
}

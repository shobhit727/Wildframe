/*
 * Barrel file for the admin console: re-exports the admin tables, forms, dialogs,
 * drawers and icons so the admin pages can import them from one place.
 */
export { StatusBadge, statusTone } from './StatusBadge';
export { StatCard } from './StatCard';
export { Skeleton, StatCardSkeleton, TableRowSkeleton } from './Skeleton';
export { EmptyState } from './EmptyState';
export { DataTable, sortRows, paginate } from './DataTable';
export type { Column, SortState } from './DataTable';
export { FilterBar } from './FilterBar';
export { ActionDrawer } from './ActionDrawer';
export { ConfirmDialog } from './ConfirmDialog';
export { AdminButton } from './Button';
export { Input, Textarea, Select, Label, Field } from './fields';
export * as Icons from './icons';

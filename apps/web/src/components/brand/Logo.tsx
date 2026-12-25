/**
 * The name, set in the title face. The drawn logo is the owner's own work and
 * will take this component's place; until then nothing stands in for it.
 */
export function Logo({ className = '' }: { className?: string }) {
  return <span className={`wf-display select-none text-white ${className}`}>Wildframe</span>;
}

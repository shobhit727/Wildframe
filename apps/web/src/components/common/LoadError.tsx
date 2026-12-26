/** A failed request says so and offers another go; it never reads as "there is nothing". */
export function LoadError({ what, onRetry }: { what: string; onRetry: () => void }) {
  return (
    <div role="alert" className="mt-3">
      <p className="text-lg text-red-400">We couldn’t load {what}.</p>
      <button type="button" onClick={onRetry} className="wf-btn wf-btn-quiet mt-4">
        Try again
      </button>
    </div>
  );
}

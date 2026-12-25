/** True when a lookup failed for a reason other than "there is no such record" (404). */
export function isLoadFailure(error: unknown): boolean {
  return !!error && (error as { response?: { status?: number } }).response?.status !== 404;
}

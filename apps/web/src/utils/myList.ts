/**
 * My List, kept in this browser per account: no service stores it yet.
 */
const keyFor = (userId: string) => `wildframe_my_list:${userId}`;

export function readMyList(userId?: string): string[] {
  if (typeof window === 'undefined' || !userId) return [];
  try {
    const list: unknown = JSON.parse(localStorage.getItem(keyFor(userId)) || '[]');
    return Array.isArray(list) ? list.filter((id): id is string => typeof id === 'string') : [];
  } catch {
    return [];
  }
}

export function removeFromMyList(userId: string, contentId: string): void {
  localStorage.setItem(keyFor(userId), JSON.stringify(readMyList(userId).filter((id) => id !== contentId)));
}

/** Add or remove a title. Returns whether it is on the list afterwards. Throws when storage is unavailable. */
export function toggleMyList(userId: string, contentId: string): boolean {
  const list = readMyList(userId);
  const saved = list.includes(contentId);
  localStorage.setItem(
    keyFor(userId),
    JSON.stringify(saved ? list.filter((id) => id !== contentId) : [...list, contentId]),
  );
  return !saved;
}

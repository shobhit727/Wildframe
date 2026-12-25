import type { AdminUser } from '@/types/admin';

/**
 * Who a moderation record is about. The admin service sends only the account ID;
 * a name or email is shown when a response carries one.
 */
export function accountLabel(u: Partial<AdminUser> & Pick<AdminUser, 'user_id'>): string {
  return [u.first_name, u.last_name].filter(Boolean).join(' ') || u.email || u.user_id;
}

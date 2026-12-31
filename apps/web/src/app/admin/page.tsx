/**
 * Admin dashboard: the totals the stats API reports, and recent moderation records.
 * Every figure here comes from the API; nothing is estimated or drawn for show.
 */
'use client';

import Link from 'next/link';
import { useQuery } from '@tanstack/react-query';
import { StatCard, StatCardSkeleton, StatusBadge, EmptyState, AdminButton, Icons } from '@/components/admin';
import { getSystemStats } from '@/api/admin';
import type { AdminUser } from '@/types/admin';
import { useUsers } from '@/hooks/admin';
import { accountLabel } from '@/utils/adminIdentity';

const formatNumber = (n: number) => new Intl.NumberFormat('en-US').format(n);

/** Shows an uptime in hours up to 48, then in whole days. */
function formatUptime(hours: number): string {
  if (hours < 48) return `${Math.round(hours)}h`;
  return `${Math.floor(hours / 24)}d`;
}

/**
 * The admin home page. It shows the system totals from the stats API and a short list of the
 * newest users, with a button to reload the figures.
 */
export default function AdminDashboardPage() {
  const stats = useQuery({
    queryKey: ['admin', 'stats'],
    queryFn: getSystemStats,
    staleTime: 30_000,
  });
  const recentUsers = useUsers({ limit: 6 });
  const s = stats.data;

  return (
    <div className="space-y-8">
      <div className="flex flex-wrap items-center justify-between gap-4">
        <h1 className="wf-display text-3xl text-white sm:text-4xl">Dashboard</h1>
        <AdminButton variant="secondary" onClick={() => stats.refetch()} disabled={stats.isFetching}>
          <Icons.RefreshIcon className={stats.isFetching ? 'animate-spin' : ''} />
          {stats.isFetching ? 'Refreshing' : 'Refresh data'}
        </AdminButton>
      </div>

      {stats.isError && !s ? (
        <EmptyState
          title="The figures didn’t load"
          description="The admin service did not answer. Refresh to try again."
        />
      ) : (
          <section aria-label="Totals" className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
            {!s ? (
              <><StatCardSkeleton /><StatCardSkeleton /><StatCardSkeleton /><StatCardSkeleton /></>
            ) : (
              <>
                <StatCard label="Open flags" value={formatNumber(s.flagged_content)} hint="Titles waiting for review" href="/admin/flags" />
                <StatCard label="Active alerts" value={formatNumber(s.active_alerts)} hint="Not yet acknowledged" href="/admin/alerts" />
                <StatCard label="Restricted accounts" value={formatNumber(s.suspended_users)} hint="Suspended or banned" href="/admin/users" />
                <StatCard label="Uptime" value={formatUptime(s.system_uptime_hours)} hint="Admin service, since its last restart" />
                {s.total_users !== null && (
                  <StatCard
                    label="Total users"
                    value={formatNumber(s.total_users)}
                    hint={s.active_users !== null ? `${formatNumber(s.active_users)} active` : undefined}
                    href="/admin/users"
                  />
                )}
              </>
            )}
          </section>
      )}

      <section className="rounded-xl bg-zinc-900 p-5 sm:p-6">
        <div className="mb-3 flex items-center justify-between">
          <h2 className="wf-heading text-xl text-white">Recently moderated accounts</h2>
          <Link href="/admin/users" className="inline-flex min-h-8 items-center text-sm font-semibold text-brand-400 underline-offset-4 hover:underline">
            View moderated accounts
          </Link>
        </div>
        {recentUsers.isLoading ? (
          <div className="space-y-3">{Array.from({ length: 5 }).map((_, i) => <div key={i} className="shimmer h-12 rounded-lg" />)}</div>
        ) : recentUsers.data && recentUsers.data.length > 0 ? (
          <ul className="divide-y divide-dark-700">
            {(recentUsers.data as AdminUser[]).map((u) => (
              <li key={u.user_id} className="flex items-center gap-4 py-3">
                <div className="min-w-0 flex-1">
                  <p className="truncate font-medium text-white">{accountLabel(u)}</p>
                  {u.email && accountLabel(u) !== u.email && (
                    <p className="truncate text-sm text-muted">{u.email}</p>
                  )}
                </div>
                <StatusBadge status={u.status} />
                {u.created_at && (
                  <span className="hidden text-sm tabular-nums text-muted sm:block">{new Date(u.created_at).toLocaleDateString()}</span>
                )}
              </li>
            ))}
          </ul>
        ) : (
          <EmptyState icon={<Icons.UsersIcon />} title="No moderated accounts" description="Accounts appear here once an admin suspends, bans or reactivates them." />
        )}
      </section>
    </div>
  );
}

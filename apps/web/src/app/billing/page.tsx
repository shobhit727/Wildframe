'use client';

import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { apiClient } from '@/api/client';
import { HomeShell } from '@/components/layout/HomeShell';
import { useIsAuthenticated, useUser } from '@/hooks';
import { useRouter } from 'next/navigation';
import { useEffect } from 'react';
import { toast } from 'sonner';
import { PLANS, PlanId, planName } from '@/constants/plans';
import { Subscription } from '@/types';

export default function BillingPage() {
  const isAuthenticated = useIsAuthenticated();
  const user = useUser();
  const router = useRouter();
  const queryClient = useQueryClient();

  useEffect(() => {
    if (!isAuthenticated) router.push('/login');
  }, [isAuthenticated, router]);

  const { data: subscription } = useQuery({
    queryKey: ['billing-subscription', user?.id],
    queryFn: () => (user ? apiClient.getSubscription(user.id) : Promise.reject(new Error('no user'))),
    enabled: isAuthenticated && !!user,
  });

  const subscribeMutation = useMutation({
    mutationFn: (tier: PlanId) => apiClient.subscribe(user!.id, tier),
    onSuccess: (result, tier) => {
      // A paid plan starts at the payment provider, and only its webhook
      // switches the plan, so nothing has changed yet at this point.
      if (result.status === 'checkout_required') {
        if (result.checkout_url) window.location.assign(result.checkout_url);
        else toast.error('Could not open the payment page');
        return;
      }
      toast.success(`Your plan is now ${planName(tier)}`);
      queryClient.invalidateQueries({ queryKey: ['billing-subscription'] });
    },
    onError: () => toast.error('Could not update your plan'),
  });

  const cancelMutation = useMutation({
    mutationFn: () => apiClient.cancelSubscription(user!.id),
    onSuccess: () => {
      toast.success('Subscription cancelled');
      queryClient.invalidateQueries({ queryKey: ['billing-subscription'] });
    },
    onError: () => toast.error('Could not cancel the subscription'),
  });

  const current: Subscription | null = subscription ?? null;

  return (
    <HomeShell>
      <div className="wf-gutter pb-20 pt-28">
        <h1 className="wf-display text-4xl text-white sm:text-5xl">Choose your plan</h1>
        <p className="mt-4 text-lg text-muted">
          {current?.tier
            ? <>You are on the <span className="font-semibold text-white">{planName(current.tier)}</span> plan.</>
            : 'Pick the plan that fits how you watch.'}
        </p>

        <ul className="mt-10 max-w-5xl divide-y divide-dark-700 border-y border-dark-700">
          {PLANS.map((plan) => {
            const isCurrent = current?.tier === plan.id;
            const isPending = subscribeMutation.isPending && subscribeMutation.variables === plan.id;
            return (
              <li
                key={plan.id}
                className="grid gap-x-8 gap-y-4 py-7 md:grid-cols-[minmax(0,1fr)_minmax(0,1.3fr)_12rem] md:items-center"
              >
                <div>
                  <h2 className="wf-heading text-2xl text-white">{plan.name}</h2>
                  <p className="mt-1 text-lg text-dark-100">
                    {plan.price}
                    {plan.period && <span className="text-muted"> {plan.period}</span>}
                  </p>
                </div>
                <p className="max-w-md text-base leading-relaxed text-muted">{plan.summary}</p>
                <button
                  type="button"
                  onClick={() => subscribeMutation.mutate(plan.id)}
                  disabled={isCurrent || subscribeMutation.isPending}
                  className={`wf-btn w-full ${isCurrent || plan.id !== 'svod' ? 'wf-btn-quiet' : 'wf-btn-primary'}`}
                >
                  {isCurrent ? 'Current plan' : isPending ? plan.id === 'svod' ? 'Opening payment...' : 'Updating...' : `Choose ${plan.name}`}
                </button>
              </li>
            );
          })}
        </ul>

        {current?.tier && current.tier !== 'avod' && (
          <div className="mt-10 max-w-2xl">
            <h2 className="wf-heading text-xl text-white">Cancel {planName(current.tier)}</h2>
            <p className="mt-2 text-base leading-relaxed text-muted">
              You move to the free plan as soon as you cancel.
            </p>
            <button
              type="button"
              onClick={() => cancelMutation.mutate()}
              disabled={cancelMutation.isPending}
              className="wf-btn mt-4 border border-red-400 text-red-400 hover:bg-red-400/10"
            >
              {cancelMutation.isPending ? 'Cancelling...' : 'Cancel subscription'}
            </button>
          </div>
        )}
      </div>
    </HomeShell>
  );
}

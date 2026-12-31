'use client';

/*
 * The /billing page: lists the plans the viewer can choose, shows the current one,
 * and starts a subscription, a cancellation or a resume. A paid plan is started at
 * the payment provider (Stripe checkout); the plan only changes after the provider's
 * webhook has been handled on the server, so this page never assumes a change.
 */
import { isLoadFailure } from '@/utils/loadFailure';
import { useQuery, useMutation, useQueryClient } from '@tanstack/react-query';
import { apiClient } from '@/api/client';
import { HomeShell } from '@/components/layout/HomeShell';
import { useIsAuthenticated, useUser } from '@/hooks';
import { useRouter } from 'next/navigation';
import { useEffect, useRef, useState } from 'react';
import { toast } from 'sonner';
import { PlanId, offeredPlans, planName } from '@/constants/plans';
import { freePlanOffered } from '@/constants/freePlan';
import { Subscription, SubscriptionChange } from '@/types';
import {
  NOT_CANCELLED_MESSAGE,
  formatAccessEnd,
  hasPaidPlan,
  noPlanText,
  isCancellationPending,
  pendingCancellationText,
} from '@/utils/billing';

/**
 * The plan and billing page. It sends a logged-out visitor to /login, then lets a
 * signed-in viewer subscribe, keep, resume or cancel a plan. Every change goes
 * through the billing API; the page shows the server's answer, not a guess.
 */
export default function BillingPage() {
  const isAuthenticated = useIsAuthenticated();
  const user = useUser();
  const router = useRouter();
  const queryClient = useQueryClient();

  useEffect(() => {
    if (!isAuthenticated) router.push('/login');
  }, [isAuthenticated, router]);

  const { data: subscription, error: subscriptionError } = useQuery({
    queryKey: ['billing-subscription', user?.id],
    queryFn: () => (user ? apiClient.getSubscription(user.id) : Promise.reject(new Error('no user'))),
    enabled: isAuthenticated && !!user,
  });

  // A failed cancel or resume stays on screen: a passing toast is not enough
  // when the viewer is still being charged, or is about to lose the plan.
  const [problem, setProblem] = useState<string | null>(null);
  const statusOf = (error: unknown) => (error as { response?: { status?: number } })?.response?.status;
  const refresh = () => queryClient.invalidateQueries({ queryKey: ['billing-subscription'] });

  // One request at a time. The lock is a ref so that a second click in the same
  // frame is refused too, and it is kept while the browser leaves for checkout.
  const lock = useRef(false);
  const [leaving, setLeaving] = useState(false);
  useEffect(() => {
    // Back from checkout out of the page cache: the buttons work again.
    const restored = (event: PageTransitionEvent) => {
      if (!event.persisted) return;
      lock.current = false;
      setLeaving(false);
    };
    window.addEventListener('pageshow', restored);
    return () => window.removeEventListener('pageshow', restored);
  }, []);

  // Shows the right message for the server's answer, then reloads the plan data.
  // A checkout answer sends the browser away to the payment page and stops there.
  const report = (result: SubscriptionChange, tier: PlanId) => {
    switch (result.status) {
      case 'checkout_required':
        // A paid plan starts at the payment provider, and only its webhook
        // switches the plan, so nothing has changed yet at this point.
        if (result.checkout_url) {
          setLeaving(true);
          window.location.assign(result.checkout_url);
        } else toast.error('Could not open the payment page');
        return;
      case 'cancellation_pending':
        toast.success(pendingCancellationText(result.access_ends_at));
        break;
      case 'cancelled':
        toast.success('Subscription cancelled');
        break;
      case 'not_subscribed':
        toast.info('You have no paid subscription to cancel.');
        break;
      case 'resumed':
        toast.success('You’re keeping Premium. It renews as before.');
        break;
      case 'subscribed':
        toast.success(`Your plan is now ${planName(tier)}`);
        break;
      default:
        // Say nothing the answer did not say.
        toast.info('Your plan below shows where things stand.');
    }
    refresh();
  };

  const subscribeMutation = useMutation({
    mutationFn: (tier: PlanId) => apiClient.subscribe(user!.id, tier),
    onMutate: () => setProblem(null),
    onSuccess: (result, tier) => {
      report(result, tier);
      lock.current = result.status === 'checkout_required' && !!result.checkout_url;
    },
    onError: (error, tier) => {
      lock.current = false;
      const status = statusOf(error);
      const current = queryClient.getQueryData<Subscription>(['billing-subscription', user?.id]);
      if (status === 409) {
        toast.info('You already have Premium. No second payment was started.');
        refresh();
      } else if (status === 502 && tier === 'avod' && current?.tier && current.tier !== 'avod') {
        setProblem(NOT_CANCELLED_MESSAGE);
      } else if (status === 502 && tier === 'svod' && isCancellationPending(current)) {
        const date = formatAccessEnd(current?.access_ends_at);
        setProblem(
          `Premium was not resumed. It still ends ${date ? `on ${date}` : 'with the period you have paid for'}. Try again.`,
        );
      } else {
        toast.error('Could not update your plan');
      }
    },
  });

  const cancelMutation = useMutation({
    mutationFn: () => apiClient.cancelSubscription(user!.id),
    onMutate: () => setProblem(null),
    onSuccess: (result) => {
      lock.current = false;
      report(result, 'avod');
    },
    onError: (error) => {
      lock.current = false;
      if (statusOf(error) === 502) setProblem(NOT_CANCELLED_MESSAGE);
      else toast.error('Could not cancel the subscription');
    },
  });

  const current: Subscription | null = subscription ?? null;
  const pending = isCancellationPending(current);
  const free = freePlanOffered();
  // Nothing can be bought or cancelled until the current plan is known.
  const ready = !!current && !subscriptionError;
  const busy = leaving || subscribeMutation.isPending || cancelMutation.isPending;
  const choose = (tier: PlanId) => {
    if (lock.current) return;
    lock.current = true;
    subscribeMutation.mutate(tier);
  };
  const cancel = () => {
    if (lock.current) return;
    lock.current = true;
    cancelMutation.mutate();
  };

  return (
    <HomeShell>
      <div className="wf-gutter pb-20 pt-28">
        <h1 className="wf-display text-4xl text-white sm:text-5xl">Choose your plan</h1>
        <p className="mt-4 text-lg text-muted">
          {!current?.tier
            ? 'Pick the plan that fits how you watch.'
            : !free && !hasPaidPlan(current)
              ? noPlanText(current)
              : <>You are on the <span className="font-semibold text-white">{planName(current.tier)}</span> plan.</>}
        </p>

        {isLoadFailure(subscriptionError) && (
          <p role="alert" className="mt-4 text-lg text-red-400">
            We couldn’t load your current plan. Reload the page before changing it.
          </p>
        )}

        {problem && (
          <p role="alert" className="mt-4 max-w-2xl text-lg text-red-400">
            {problem}
          </p>
        )}

        {pending && (
          <div className="mt-6 max-w-2xl">
            <p role="status" className="text-lg text-white">
              {pendingCancellationText(current?.access_ends_at)}
            </p>
            <button
              type="button"
              onClick={() => choose('svod')}
              disabled={!ready || busy}
              className="wf-btn wf-btn-primary mt-4"
            >
              {subscribeMutation.isPending ? 'Updating...' : 'Keep Premium'}
            </button>
          </div>
        )}

        <ul className="mt-10 max-w-5xl divide-y divide-dark-700 border-y border-dark-700">
          {offeredPlans().map((plan) => {
            const isCurrent = current?.tier === plan.id && (free || current.is_active);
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
                  onClick={() => choose(plan.id)}
                  disabled={!ready || busy || isCurrent || (pending && plan.id === 'avod')}
                  className={`wf-btn w-full ${isCurrent || plan.id !== 'svod' ? 'wf-btn-quiet' : 'wf-btn-primary'}`}
                >
                  {pending && plan.id === 'avod' ? 'Starts after Premium' : isCurrent ? 'Current plan' : isPending || (leaving && plan.id === 'svod') ? plan.id === 'svod' ? 'Opening payment...' : 'Updating...' : `Choose ${plan.name}`}
                </button>
              </li>
            );
          })}
        </ul>

        {current?.tier && current.tier !== 'avod' && !pending && (
          <div className="mt-10 max-w-2xl">
            <h2 className="wf-heading text-xl text-white">Cancel {planName(current.tier)}</h2>
            {(free || current.cancel_at_period_end !== undefined) && (
              <p className="mt-2 text-base leading-relaxed text-muted">
                {current.cancel_at_period_end === undefined
                  ? 'You move to the free plan as soon as you cancel.'
                  : 'You keep Premium until the end of the period you have paid for.'}
              </p>
            )}
            <button
              type="button"
              onClick={cancel}
              disabled={!ready || busy}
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

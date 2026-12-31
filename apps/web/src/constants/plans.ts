import { freePlanOffered } from './freePlan';

/**
 * The plans a viewer can choose. Only list what the services actually do:
 * price and advertising. billing-service also knows `tvod` (pay per title), but
 * nothing in the web client can buy a title yet, so it is not offered.
 */
export type PlanId = 'avod' | 'svod' | 'tvod';

export interface Plan {
  id: PlanId;
  name: string;
  price: string;
  period?: string;
  summary: string;
}

// The plan names, prices and descriptions shown on the site. The text here is what visitors read;
// the billing service decides what is actually charged.
export const PLANS: readonly Plan[] = [
  {
    id: 'avod',
    name: 'Free',
    price: '$0',
    summary: 'Watch with ads. Creators earn a share of the ad revenue.',
  },
  {
    id: 'svod',
    name: 'Premium',
    price: '$7.99',
    period: 'a month',
    summary: 'Watch without ads. At least 55% of net subscription revenue goes to creators.',
  },
];

/** The plans a viewer can choose now; the free one stays in PLANS for when it is offered. */
export const offeredPlans = () => PLANS.filter((plan) => plan.id !== 'avod' || freePlanOffered());

export function planName(id?: string | null): string {
  if (id === 'tvod') return 'Pay per title';
  return PLANS.find((plan) => plan.id === id)?.name ?? '';
}

import { useQuery } from '@tanstack/react-query';
import { apiClient } from '@/api/client';

/** Whether billing offers the free plan. False until it says so. */
export function useFreePlan(): boolean {
  const { data } = useQuery({ queryKey: ['billing-offer'], queryFn: () => apiClient.getOffer() });
  return data?.free_plan_enabled === true;
}

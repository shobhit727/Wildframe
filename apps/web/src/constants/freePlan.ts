/**
 * Whether the free plan with ads is offered. The server setting
 * FREE_PLAN_ENABLED decides. The web does not read it yet and treats it as off:
 * billing-service returns it from GET /api/v1/billing/offer to a signed-in
 * account, and these pages include signed-out ones. Every free-plan text and
 * screen is behind this function.
 */
export function freePlanOffered(): boolean {
  return false;
}

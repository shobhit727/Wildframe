/**
 * Whether the free plan with ads is offered. The server setting
 * FREE_PLAN_ENABLED decides, and no API returns it yet, so the web treats it as
 * off. When one does, read its answer here: every free-plan text and screen is
 * behind this function.
 */
export function freePlanOffered(): boolean {
  return false;
}

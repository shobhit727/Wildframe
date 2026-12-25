import Link from 'next/link';
import { EmptyState } from '@/components/common/EmptyState';
import { HomeShell } from '@/components/layout/HomeShell';

/** Where the payment provider returns a viewer who backed out (billing-service STRIPE_CANCEL_URL). */
export default function CheckoutCancelledPage() {
  return (
    <HomeShell>
      <div className="wf-gutter pb-20 pt-28">
        <EmptyState
          title="You left before paying"
          level={1}
          action={
            <Link href="/billing" className="wf-btn wf-btn-primary">
              Back to plans
            </Link>
          }
        >
          Nothing was charged and your plan has not changed.
        </EmptyState>
      </div>
    </HomeShell>
  );
}

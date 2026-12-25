import Link from 'next/link';
import { EmptyState } from '@/components/common/EmptyState';
import { HomeShell } from '@/components/layout/HomeShell';

/** Where the payment provider returns a viewer who has paid (billing-service STRIPE_SUCCESS_URL). */
export default function CheckoutSuccessPage() {
  return (
    <HomeShell>
      <div className="wf-gutter pb-20 pt-28">
        <EmptyState
          title="Thanks for paying"
          level={1}
          action={
            <Link href="/billing" className="wf-btn wf-btn-primary">
              See your plan
            </Link>
          }
        >
          Your plan changes as soon as the payment is confirmed, which can take a minute.
        </EmptyState>
      </div>
    </HomeShell>
  );
}

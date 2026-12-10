import { Link } from 'react-router';
import { useMeta } from '../../../api/public.ts';
import { useHead } from '../../../lib/head.tsx';
import { LegalShell, SupportLink } from './LegalShell.tsx';

export default function RefundsPage() {
  const { brand, supportEmail, paymentProcessor: processor } = useMeta();
  useHead(`Cancellation & refund policy · ${brand}`);
  return (
    <LegalShell title="Cancellation & refund policy">
      <p>Payments are processed by {processor}, our Merchant of Record.</p>
      <h2>Cancellation</h2>
      <p>
        You can cancel a subscription at any time from the <Link to="/dashboard/billing">billing page</Link>. You keep
        access until the end of the period you paid for, and you are not charged again.
      </p>
      <h2>Refunds</h2>
      <ul>
        <li>
          <b>14-day guarantee:</b> if the Service doesn&apos;t work for you, request a full refund of your first payment
          for a new subscription within 14 days.
        </li>
        <li>
          <b>Renewals:</b> renewal payments are not refunded, but you can cancel at any time and keep access until the
          end of the paid period.
        </li>
        <li>
          <b>Downgrades:</b> plan changes are prorated automatically.
        </li>
      </ul>
      <p>
        To request a refund, email <SupportLink email={supportEmail} /> from your account email, or contact {processor}{' '}
        through the link on your receipt. Approved refunds go back to the original payment method within 5–10 business
        days.
      </p>
      <h2>Service delivery</h2>
      <p>
        {brand} is an online software service. Nothing is shipped physically. Your plan is active immediately after
        payment, and you can use it from your dashboard and your AI client straight away. If access isn&apos;t active
        within 1 hour of payment, email <SupportLink email={supportEmail} />.
      </p>
    </LegalShell>
  );
}

import { Link } from 'react-router';
import { useMeta } from '../../../api/public.ts';
import { useHead } from '../../../lib/head.tsx';
import { LegalShell, SupportLink } from './LegalShell.tsx';

export default function ContactPage() {
  const { brand, supportEmail, phone, legalName, address } = useMeta();
  useHead(`Contact · ${brand}`);
  return (
    <LegalShell title="Contact us">
      <p>Questions about {brand}, your account, billing or a refund? We&apos;re happy to help.</p>
      <h2>Email</h2>
      <p>
        <SupportLink email={supportEmail} />. We reply within 1–2 business days.
      </p>
      {phone && (
        <>
          <h2>Phone</h2>
          <p>
            <a href={`tel:${phone.replace(/[^\d+]/g, '')}`}>{phone}</a>
          </p>
        </>
      )}
      <h2>Business details</h2>
      <p>
        {legalName || brand}
        {address && (
          <>
            <br />
            {address}
          </>
        )}
      </p>
      <h2>Helpful links</h2>
      <ul>
        <li>
          <Link to="/pricing">Pricing</Link>
        </li>
        <li>
          <Link to="/refunds">Cancellation &amp; refund policy</Link>
        </li>
        <li>
          <Link to="/terms">Terms of service</Link>
        </li>
        <li>
          <Link to="/privacy">Privacy policy</Link>
        </li>
        <li>
          <Link to="/data-deletion">Delete your data</Link>
        </li>
      </ul>
    </LegalShell>
  );
}

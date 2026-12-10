import { Link } from 'react-router';
import { useMeta } from '../../../api/public.ts';
import { useHead } from '../../../lib/head.tsx';
import { entity, LegalShell, SupportLink } from './LegalShell.tsx';

export default function TermsPage() {
  const meta = useMeta();
  const { brand, supportEmail, paymentProcessor: processor, billing } = meta;
  useHead(`Terms of service · ${brand}`);
  return (
    <LegalShell title="Terms of service">
      <p>
        These terms are an agreement between you and {entity(meta)} (&quot;{brand}&quot;, &quot;we&quot;) for use of the{' '}
        {brand} website and MCP server (the &quot;Service&quot;). By creating an account you accept them.
      </p>
      <h2>The Service</h2>
      <p>
        {brand} lets AI assistants you choose call tools that read and change your accounts on the platforms you
        connect (Meta, Google Ads and the others listed on our home page). You are responsible for the AI clients you
        connect, the instructions you give them, and every change you approve. Ad spend and platform fees are billed by
        each platform directly to you; we are not responsible for ad spend, campaign results or platform decisions.
      </p>
      <h2>Your account</h2>
      <p>
        Keep your credentials and private MCP link secret. You must have authority to manage the accounts you connect
        and must comply with the advertising, API and data policies of each platform you connect.
      </p>
      <h2>Plans and payment</h2>
      <p>
        Paid plans are billed in advance, monthly or yearly, in US dollars. Our order process is conducted by our online
        reseller {processor}, which is the Merchant of Record for all orders and handles billing, taxes and refunds.{' '}
        {billing.oneTime
          ? 'Plans are paid once for the period you choose and do not renew automatically.'
          : 'Subscriptions renew automatically until cancelled.'}{' '}
        Plan limits (tool calls per month, ad accounts) are described on the <Link to="/pricing">pricing page</Link>.
        Refunds follow our <Link to="/refunds">refund policy</Link>.
      </p>
      <h2>Acceptable use</h2>
      <p>
        Do not use the Service to break the law, violate platform policies, attempt to access accounts you are not
        authorised for, overload or reverse-engineer the Service, or resell it without our permission.
      </p>
      <h2>Availability</h2>
      <p>
        We work to keep the Service available but provide it &quot;as is&quot;, without warranties of any kind. Meta and
        Google may change or limit their APIs at any time, which can affect features.
      </p>
      <h2>Liability</h2>
      <p>
        To the extent allowed by law, our total liability for any claim is limited to the fees you paid us in the 12
        months before the claim, and we are not liable for indirect or consequential losses, including lost profits or
        ad spend.
      </p>
      <h2>Termination</h2>
      <p>
        You can stop using the Service and delete your account at any time. We may suspend accounts that violate these
        terms.
      </p>
      <h2>Changes</h2>
      <p>We may update these terms and will notify you of material changes by email or in the dashboard.</p>
      <h2>Contact</h2>
      <p>
        <SupportLink email={supportEmail} />
      </p>
    </LegalShell>
  );
}

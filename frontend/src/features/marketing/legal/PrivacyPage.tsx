import { Link } from 'react-router';
import { useMeta } from '../../../api/public.ts';
import { useHead } from '../../../lib/head.tsx';
import { entity, LegalShell, SupportLink } from './LegalShell.tsx';

export default function PrivacyPage() {
  const meta = useMeta();
  const { brand, supportEmail, paymentProcessor: processor, publicUrl } = meta;
  useHead(`Privacy policy · ${brand}`);
  return (
    <LegalShell title="Privacy policy">
      <p>
        This policy explains how {entity(meta)} (&quot;{brand}&quot;, &quot;we&quot;) handles personal data when you use{' '}
        {publicUrl} and the {brand} MCP server (the &quot;Service&quot;).
      </p>
      <h2>Data we collect</h2>
      <ul>
        <li>
          <b>Account data:</b> your email address and a hashed password.
        </li>
        <li>
          <b>Connected platform data:</b> when you connect a platform (Meta, Google Ads or any other we support), we
          receive an access token or API key (and, where the platform issues one, a refresh token), your platform user
          ID and name or email, and the list of accounts you granted. We access account data only when your AI client
          calls a tool.
        </li>
        <li>
          <b>Usage data:</b> for each tool call, the tool name, arguments, a truncated response, the platform API
          requests made, duration, outcome, and the AI client&apos;s name and user agent.
        </li>
        <li>
          <b>Billing data:</b> {processor} processes payments as Merchant of Record. We receive your plan, subscription
          status and {processor} customer ID, not card details.
        </li>
      </ul>
      <h2>How we use it</h2>
      <ul>
        <li>To provide the Service: run the tools your AI client requests against the ad accounts you enabled.</li>
        <li>To show you your call log and usage, enforce plan limits, and bill you.</li>
        <li>To secure the Service, debug problems and respond to support requests.</li>
      </ul>
      <p>
        We do not sell personal data, use it for advertising, or use it to train AI models. Data obtained through Meta
        and Google APIs is used only to provide the features you request, in line with the Meta Platform Terms and the
        Google API Services User Data Policy, including its Limited Use requirements. Data from every other platform you connect is used the same way, in line with that platform&apos;s API terms.
      </p>
      <h2>Sharing</h2>
      <p>
        We share data only with service providers that help run the Service (hosting, database, {processor} for
        payments), with the platforms you connect when executing your requests, and when required by law. Tool results are
        returned to the AI client you connected, which processes them under its own privacy policy.
      </p>
      <h2>Retention</h2>
      <p>
        Call logs are kept for your plan&apos;s retention period (7 days to 1 year) and deleted after at most 400 days.
        Platform tokens are deleted when you disconnect. Account data is deleted when you delete your account.
      </p>
      <h2>Your rights</h2>
      <p>
        You can access, export, correct or delete your data. Delete your account from the billing page, or email{' '}
        <SupportLink email={supportEmail} />. See also our <Link to="/data-deletion">data deletion instructions</Link>.
      </p>
      <h2>Security</h2>
      <p>
        See our <Link to="/security">security page</Link>.
      </p>
      <h2>Contact</h2>
      <p>
        {entity(meta)} · <SupportLink email={supportEmail} />
      </p>
    </LegalShell>
  );
}

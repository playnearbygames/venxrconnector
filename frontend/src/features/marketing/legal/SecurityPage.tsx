import { useMeta } from '../../../api/public.ts';
import { useHead } from '../../../lib/head.tsx';
import { ProsePage, SupportLink } from './LegalShell.tsx';

export default function SecurityPage() {
  const { brand, supportEmail, paymentProcessor } = useMeta();
  useHead(`Security · ${brand}`);
  return (
    <ProsePage>
      <h1>Security</h1>
      <p>{brand} sits between your AI assistant and your ad, analytics and commerce accounts. Here is how we protect that position.</p>
      <h2>Credentials</h2>
      <ul>
        <li>
          Tokens and API keys for every connected platform are encrypted at rest with AES-256-GCM. They are only
          decrypted in memory to make an API request.
        </li>
        <li>
          Platform credentials are never sent to your AI client or to the model provider. The AI only sees tool results.
        </li>
        <li>
          Private MCP links are stored as SHA-256 hashes for lookup. OAuth access tokens expire after one hour and
          refresh tokens rotate on every use.
        </li>
        <li>Passwords are hashed with scrypt.</li>
      </ul>
      <h2>Access control</h2>
      <ul>
        <li>On every platform, you choose which accounts the AI may use; calls to any other account are blocked and logged.</li>
        <li>Tools that change accounts carry MCP &quot;destructive&quot; and &quot;write&quot; hints, so clients ask for confirmation.</li>
        <li>You can disconnect a platform, rotate your link, or revoke an individual AI app at any time.</li>
      </ul>
      <h2>Transparency</h2>
      <ul>
        <li>
          Every tool call is logged with its arguments, a truncated response and the upstream API calls, with secrets
          redacted, so you can audit exactly what happened.
        </li>
      </ul>
      <h2>Infrastructure</h2>
      <ul>
        <li>
          All traffic uses TLS. Tool services run on a private network interface and are not reachable from the
          internet.
        </li>
        <li>Payments are handled by {paymentProcessor}; card data never touches our servers.</li>
      </ul>
      <h2>Data</h2>
      <ul>
        <li>We don&apos;t sell your data or use it to train AI models.</li>
        <li>
          You can delete your account and all associated data from the billing page, or ask us at{' '}
          <SupportLink email={supportEmail} />.
        </li>
      </ul>
      <h2>Reporting a vulnerability</h2>
      <p>
        Email <SupportLink email={supportEmail} />. We respond within two business days.
      </p>
    </ProsePage>
  );
}

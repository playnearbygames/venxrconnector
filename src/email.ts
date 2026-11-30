import { config } from './config.js';
import { esc } from './views.js';

/**
 * Transactional email (password reset, email verification).
 *
 * Sends through Resend's HTTP API when RESEND_API_KEY is set (resend.com: verify your domain, then use an
 * address on it as EMAIL_FROM). Without a key, the email is printed to the server log instead, so every flow
 * still works in development: copy the link from the log.
 */

export interface Email {
  to: string;
  subject: string;
  /** Short plain paragraphs; the HTML version is built from them. */
  lines: string[];
  button?: { label: string; url: string };
  footer?: string;
}

export const emailConfigured = () => Boolean(config.email.resendApiKey && config.email.from);

function render(e: Email) {
  const brand = esc(config.company.name);
  const html = `<!doctype html><html><body style="margin:0;background:#f6f6f6;font-family:-apple-system,Segoe UI,Inter,Arial,sans-serif;color:#111">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0"><tr><td align="center" style="padding:32px 16px">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" style="max-width:520px;background:#fff;border:1px solid #e6e6e6;border-radius:12px">
      <tr><td style="padding:28px 28px 8px;font-size:18px;font-weight:700">${brand}</td></tr>
      <tr><td style="padding:8px 28px 4px;font-size:15px;line-height:1.6">${e.lines.map((l) => `<p style="margin:0 0 12px">${esc(l)}</p>`).join('')}</td></tr>
      ${e.button ? `<tr><td style="padding:4px 28px 20px"><a href="${esc(e.button.url)}" style="display:inline-block;background:#111;color:#fff;text-decoration:none;font-weight:600;padding:11px 18px;border-radius:9px">${esc(e.button.label)}</a>
        <p style="margin:14px 0 0;font-size:12px;color:#666;word-break:break-all">Or paste this link into your browser: ${esc(e.button.url)}</p></td></tr>` : ''}
      <tr><td style="padding:0 28px 26px;font-size:12px;color:#777;line-height:1.5">${esc(e.footer ?? `You're receiving this because of activity on your ${config.company.name} account.`)}</td></tr>
    </table></td></tr></table></body></html>`;
  const text = [...e.lines, ...(e.button ? ['', `${e.button.label}: ${e.button.url}`] : []), '', e.footer ?? ''].join('\n');
  return { html, text };
}

export async function sendEmail(e: Email): Promise<void> {
  const { html, text } = render(e);
  if (!emailConfigured()) {
    console.log(`[email] (not sent: set RESEND_API_KEY and EMAIL_FROM)\n  to: ${e.to}\n  subject: ${e.subject}\n  ${text.replace(/\n/g, '\n  ')}`);
    return;
  }
  const res = await fetch('https://api.resend.com/emails', {
    method: 'POST',
    headers: { authorization: `Bearer ${config.email.resendApiKey}`, 'content-type': 'application/json' },
    body: JSON.stringify({ from: config.email.from, to: [e.to], subject: e.subject, html, text, reply_to: config.company.supportEmail }),
    signal: AbortSignal.timeout(15_000),
  });
  if (!res.ok) {
    const body = await res.text().catch(() => '');
    throw new Error(`Email failed (${res.status}): ${body.slice(0, 200)}`);
  }
}

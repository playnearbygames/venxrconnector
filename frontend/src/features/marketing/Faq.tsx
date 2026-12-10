import type { ReactNode } from 'react';

export type FaqItem = [question: string, answer: ReactNode];

export function Faq({ items }: { items: FaqItem[] }) {
  return (
    <div className="faq">
      {items.map(([q, a]) => (
        <details key={q}>
          <summary>{q}</summary>
          <p>{a}</p>
        </details>
      ))}
    </div>
  );
}

export const FAQ_GENERAL: FaqItem[] = [
  [
    'What is MCP?',
    'The Model Context Protocol is the open standard AI assistants use to call external tools. Claude, ChatGPT, Cursor and many others support it, so one connection works everywhere.',
  ],
  [
    'Can the AI spend my money without asking?',
    'Tools that change an account are marked as changes, and Claude and ChatGPT ask for your approval before running them. New campaigns are created paused unless you say otherwise. You can also limit which ad accounts the AI may touch.',
  ],
  [
    'Which platforms and accounts are supported?',
    'Meta (personal, Business Manager and agency client ad accounts) and Google Ads (including client accounts under manager (MCC) accounts), plus ad platforms such as Display & Video 360, LinkedIn Ads and Microsoft Ads, and analytics, app attribution, brand safety, commerce and SEO tools. The home page lists every platform and its tools.',
  ],
  [
    'What counts as a tool call?',
    'Each time your AI runs one of our tools, for example "get campaign insights", that is one call. A typical question uses 1 to 5 calls. Calls refused before they run (a plan limit, a platform that is not connected) do not count.',
  ],
  [
    'Do you store my ad data?',
    'We store the tool calls you make (arguments and a truncated response) so you can audit them in your call log, for the retention period of your plan. We never sell data or use it to train models.',
  ],
  [
    'Can I cancel anytime?',
    'Yes. Cancel from the billing page and keep your plan until the end of the period you paid for.',
  ],
];

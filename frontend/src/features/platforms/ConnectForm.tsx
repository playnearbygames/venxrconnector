import { useState, type FormEvent } from 'react';
import { errorMessage } from '../../api/client.ts';
import { useConnectByForm, type FormConnect } from '../../api/platforms.ts';
import type { ConnectorPlatform } from '../../api/types.ts';
import { Button } from '../../components/Button.tsx';
import { Field, PasswordField } from '../../components/Field.tsx';
import { useNotify } from '../../lib/notify.ts';

/**
 * Connecting a platform that has no sign-in page for outside apps: a pasted API token, or (Shopify) the store's
 * address and its own app's client ID and secret. The server checks it by listing the accounts before saving.
 */
export function ConnectForm({ p, onDone }: { p: ConnectorPlatform; onDone: () => void }) {
  const connect = useConnectByForm(p.key);
  const notify = useNotify();
  const [values, setValues] = useState<FormConnect>({});
  const id = (f: string) => `${p.key}-${f}`;
  const bind = (f: keyof FormConnect) => ({
    value: values[f] ?? '',
    onChange: (e: { target: { value: string } }) => setValues((v) => ({ ...v, [f]: e.target.value })),
    autoComplete: 'off',
    required: true,
  });

  const submit = (e: FormEvent) => {
    e.preventDefault();
    connect.mutate(values, {
      onSuccess: ({ message }) => {
        notify.ok(message);
        onDone();
      },
      onError: (err) => notify.err(errorMessage(err)),
    });
  };

  return (
    <form className="connect-form" onSubmit={submit}>
      {p.setupHint && <p className="small muted">{p.setupHint}</p>}
      {p.connect === 'shopify' ? (
        <>
          <Field id={id('shop')} label="Store address" placeholder="your-store.myshopify.com" {...bind('shop')} />
          <Field id={id('client-id')} label="App client ID" {...bind('clientId')} />
          <PasswordField id={id('client-secret')} label="App client secret" {...bind('clientSecret')} />
        </>
      ) : (
        <PasswordField id={id('token')} label={p.tokenLabel} {...bind('token')} />
      )}
      <div className="actions">
        <Button type="submit" size="sm" disabled={connect.isPending}>
          {connect.isPending ? 'Checking…' : `Connect ${p.name}`}
        </Button>
        <Button variant="ghost" size="sm" onClick={onDone}>
          Cancel
        </Button>
      </div>
      <p className="small faint">Stored encrypted. We check it by listing your {p.accountWord}s before saving.</p>
    </form>
  );
}

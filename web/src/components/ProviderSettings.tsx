import { useEffect, useMemo, useRef, useState } from 'react';
import { api } from '@/lib/api';
import { useQuery } from '@/lib/useApi';
import { Button, Card, ErrorNote } from '@/components/ui';

export function ProviderSettings({ workspaceId, canManage }: { workspaceId: string; canManage: boolean }) {
  // Remount on tenant changes: never carry a typed credential into another workspace.
  return <ProviderForm key={workspaceId} workspaceId={workspaceId} canManage={canManage} />;
}

function ProviderForm({ workspaceId, canManage }: { workspaceId: string; canManage: boolean }) {
  const status = useQuery(() => api.providerKeys(workspaceId), [workspaceId]);
  // The API already leaves the deployment-selected LLM vendors off this list, so the
  // dropdown following it verbatim is what keeps openai/anthropic/openai_compatible from
  // reappearing here without a second place that has to remember to exclude them.
  const providers = useMemo(() => status.data?.map((row) => row.provider) ?? [], [status.data]);
  const [provider, setProvider] = useState('');
  const [apiKey, setApiKey] = useState('');
  const [secret, setSecret] = useState('');
  const [busy, setBusy] = useState(false);
  const submitting = useRef(false);
  const [message, setMessage] = useState('');

  // Sync to a valid selection once the list loads, and again if the current one ever
  // drops off it, rather than leaving the form pointed at something no longer offered.
  useEffect(() => {
    if (providers.length && !providers.includes(provider)) setProvider(providers[0]);
  }, [providers, provider]);

  async function save(event: React.FormEvent) {
    event.preventDefault();
    if (!canManage || submitting.current) return;
    submitting.current = true;
    setBusy(true);
    setMessage('');
    try {
      status.setData(await api.saveProviderKey(workspaceId, provider, apiKey, secret));
      setApiKey('');
      setSecret('');
      setMessage('Key saved. New designs and node executions use it automatically.');
    } catch {
      // Upstream errors must never reflect credential input into the page.
      setMessage('Could not save the key. Check your permissions and try again.');
    } finally {
      submitting.current = false;
      setBusy(false);
    }
  }

  return <Card className="space-y-4 p-5">
    <h2 className="font-semibold">Provider keys</h2>
    <p className="text-sm">Optional: use deployment-provided services, or add your own keys for this workspace.
      Tomba needs both a key and secret. Key presence does not verify vendor plan access.
      Existing platform credit metering still applies. The LLM provider and model remain deployment-selected.</p>
    {status.error && <ErrorNote onRetry={() => void status.refetch()}>Could not load provider status.</ErrorNote>}
    <ul className="space-y-1 text-sm" aria-label="Provider availability">
      {status.data?.map((row) => <li key={row.provider}>{row.provider}: {row.configured ? row.source : 'not configured'}</li>)}
    </ul>
    {canManage ? <form onSubmit={(event) => void save(event)} className="space-y-3">
      <label className="block">Provider
        <select className="input" value={provider} disabled={busy} onChange={(event) => {
          setProvider(event.target.value); setApiKey(''); setSecret(''); setMessage('');
        }}>{providers.map((name) => <option key={name} value={name}>{name}</option>)}</select>
      </label>
      <label className="block">API key
        <input className="input" type="password" autoComplete="new-password" value={apiKey}
          required disabled={busy} onChange={(event) => setApiKey(event.target.value)} />
      </label>
      {provider === 'tomba' && <label className="block">Tomba secret
        <input className="input" type="password" autoComplete="new-password" value={secret}
          required disabled={busy} onChange={(event) => setSecret(event.target.value)} />
      </label>}
      <Button type="submit" disabled={busy || !provider || !apiKey.trim() || (provider === 'tomba' && !secret.trim())}>
        {busy ? 'Saving…' : 'Save key'}
      </Button>
    </form> : <p>Only workspace owners and admins can add provider keys.</p>}
    {message && <p role="status">{message}</p>}
  </Card>;
}

/**
 * The consent screen: an MCP client (Claude, Codex, anything) is asking to work in this
 * person's Okom.
 *
 * The API redirected the client's browser here with a signed request in the query string.
 * We show who is asking, where the code will be sent, and the three scopes in plain words;
 * the person trims the scopes, optionally pins the grant to one workspace, and approves or
 * declines. The decision goes back to the API, which mints the code and tells us where to
 * send the browser. Nothing here touches the token itself.
 */
import { useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import { AlertTriangle } from 'lucide-react';
import { api, type AgentScope, type ConsentPreview } from '@/lib/api';
import { errorMessage } from '@/lib/useApi';
import { Eyebrow, Logo } from '@/components/Brand';
import { Button, ErrorNote, FullPageSpinner, Select, Toggle } from '@/components/ui';

const SCOPE_LABEL: Record<AgentScope, string> = {
  'okom:read': 'Read',
  'okom:write': 'Plan and run',
  'okom:send': 'Send',
};

export default function ConnectAuthorize() {
  const [params] = useSearchParams();
  const signed = params.get('request') ?? '';
  const [preview, setPreview] = useState<ConsentPreview | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [granted, setGranted] = useState<AgentScope[]>([]);
  const [workspaceId, setWorkspaceId] = useState('');
  const [busy, setBusy] = useState<'approve' | 'decline' | null>(null);

  useEffect(() => {
    let cancelled = false;
    if (!signed) {
      setError('This page needs to be opened by an app asking to connect.');
      return;
    }
    api
      .consentPreview(signed)
      .then((data) => {
        if (cancelled) return;
        setPreview(data);
        setGranted(data.scopes);
      })
      .catch((err) => {
        if (!cancelled) setError(errorMessage(err, 'That connection request is not valid'));
      });
    return () => {
      cancelled = true;
    };
  }, [signed]);

  async function decide(approve: boolean) {
    setBusy(approve ? 'approve' : 'decline');
    try {
      const { redirect_to } = await api.consentDecide({
        request: signed,
        approve,
        scopes: approve ? granted : undefined,
        workspace_id: workspaceId || null,
      });
      window.location.assign(redirect_to);
    } catch (err) {
      setError(errorMessage(err, 'Could not record your answer'));
      setBusy(null);
    }
  }

  function toggle(scope: AgentScope, on: boolean) {
    setGranted((current) => {
      const next = current.filter((s) => s !== scope);
      return on ? [...next, scope] : next;
    });
  }

  if (error) {
    return (
      <Frame>
        <ErrorNote>{error}</ErrorNote>
      </Frame>
    );
  }
  if (!preview) return <FullPageSpinner label="Reading the request" />;

  const client = preview.client_name || 'An MCP client';
  const workspaceOptions = [
    { value: '', label: 'Every workspace I belong to' },
    ...preview.workspaces.map((w) => ({ value: w.id, label: `Only ${w.name}` })),
  ];

  return (
    <Frame>
      <Eyebrow n="01">connect an agent</Eyebrow>
      <h1 className="h-sub mt-2 text-ink">
        {client} <span className="serif-italic text-ink-muted">is asking to work in your Okom.</span>
      </h1>
      <p className="mt-3 text-sm leading-relaxed text-ink-muted">
        Approve, and it can act as you inside the limits below. Every action it takes is logged
        in Settings › Connections, where you can disconnect it at any time.
      </p>

      <div className="mt-6 rounded-2xl border border-line bg-surface p-4 font-mono text-xs text-ink-muted">
        <div>
          <span className="text-ink-subtle">sends the code to </span>
          <span className="text-ink">{preview.redirect_host}</span>
        </div>
        {preview.is_loopback && (
          <div className="mt-2 flex items-start gap-2 text-ink">
            <AlertTriangle size={14} className="mt-0.5 shrink-0" />
            <span>
              That is a program on your own computer. Only approve if you just told an app on
              this machine to connect to Okom.
            </span>
          </div>
        )}
      </div>

      <div className="mt-6 space-y-3">
        {preview.scopes.map((scope) => (
          <Toggle
            key={scope}
            checked={granted.includes(scope)}
            disabled={scope === 'okom:read'}
            onChange={(on) => toggle(scope, on)}
            label={SCOPE_LABEL[scope]}
            description={preview.scope_descriptions[scope]}
          />
        ))}
      </div>

      {preview.workspaces.length > 1 && (
        <div className="mt-5">
          <label className="label">Where it may work</label>
          <Select value={workspaceId} onChange={setWorkspaceId} options={workspaceOptions} aria-label="Workspace" />
        </div>
      )}

      <div className="mt-8 flex flex-wrap items-center justify-end gap-3">
        <Button onClick={() => void decide(false)} loading={busy === 'decline'} disabled={busy !== null}>
          Decline
        </Button>
        <Button
          variant="primary"
          onClick={() => void decide(true)}
          loading={busy === 'approve'}
          disabled={busy !== null || granted.length === 0}
        >
          Approve
        </Button>
      </div>
    </Frame>
  );
}

function Frame({ children }: { children: React.ReactNode }) {
  return (
    <div className="min-h-screen bg-canvas px-5 py-10 sm:px-8">
      <div className="mx-auto max-w-lg">
        <Logo />
        <div className="mt-8 rounded-3xl border-[1.5px] border-ink bg-surface p-6 sm:p-8">{children}</div>
      </div>
    </div>
  );
}

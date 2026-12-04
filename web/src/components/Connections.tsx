/**
 * Settings › Connections: where a person lets an agent work in their Okom.
 *
 * Four things, top to bottom: how to connect (the URL and one line per client), the
 * agents that are connected right now (OAuth grants, each with a Revoke), personal
 * access tokens for CLIs and scripts (shown once, then only by prefix), and what agents
 * did in this workspace lately. The last one is the product promise applied to the
 * customer's own Claude: every agent shows its work.
 */
import { useState } from 'react';
import { Check, Copy, KeyRound, Plug, ScrollText, ShieldOff } from 'lucide-react';
import {
  api,
  type AgentAction,
  type AgentConnection,
  type AgentScope,
  type PersonalToken,
} from '@/lib/api';
import { errorMessage, useQuery } from '@/lib/useApi';
import { useWorkspaces } from '@/context/WorkspaceContext';
import { dateTime, num, relativeTime } from '@/lib/format';
import {
  Badge,
  Button,
  Card,
  EmptyState,
  ErrorNote,
  Field,
  Modal,
  Select,
  Skeleton,
  Toggle,
  cx,
  useToast,
} from '@/components/ui';

const SCOPES: AgentScope[] = ['okom:read', 'okom:write', 'okom:send'];

const SCOPE_LABEL: Record<AgentScope, string> = {
  'okom:read': 'Read',
  'okom:write': 'Plan and run',
  'okom:send': 'Send',
};

const EXPIRY = [
  { value: '30', label: '30 days' },
  { value: '90', label: '90 days' },
  { value: '365', label: 'One year' },
  { value: '', label: 'Never' },
];

function useCopy() {
  const [copied, setCopied] = useState<string | null>(null);
  async function copy(key: string, text: string) {
    try {
      await navigator.clipboard.writeText(text);
      setCopied(key);
      window.setTimeout(() => setCopied((current) => (current === key ? null : current)), 1600);
    } catch {
      /* The browser refused the clipboard; the text is on screen to select. */
    }
  }
  return { copied, copy };
}

function CopyLine({ id, text, copied, onCopy }: { id: string; text: string; copied: string | null; onCopy: (k: string, t: string) => void }) {
  return (
    <div className="flex items-center gap-2 rounded-xl border border-line bg-surface-hover px-3 py-2">
      <code className="min-w-0 flex-1 overflow-x-auto whitespace-nowrap font-mono text-xs text-ink">{text}</code>
      <button
        type="button"
        onClick={() => void onCopy(id, text)}
        className="shrink-0 rounded-full p-1.5 text-ink-muted hover:bg-surface hover:text-ink"
        aria-label={copied === id ? 'Copied' : 'Copy'}
      >
        {copied === id ? <Check size={14} /> : <Copy size={14} />}
      </button>
    </div>
  );
}

function ScopeBadges({ scopes }: { scopes: AgentScope[] }) {
  return (
    <span className="flex flex-wrap gap-1">
      {SCOPES.map((scope) => (
        <Badge key={scope} tone={scopes.includes(scope) ? (scope === 'okom:send' ? 'brand' : 'neutral') : 'neutral'}>
          <span className={cx(!scopes.includes(scope) && 'line-through opacity-50')}>{SCOPE_LABEL[scope]}</span>
        </Badge>
      ))}
    </span>
  );
}

export function ConnectionsPanel({ workspaceId }: { workspaceId: string }) {
  return (
    <section className="space-y-6">
      <ConnectHowTo />
      <ConnectedAgents />
      <PersonalTokens workspaceId={workspaceId} />
      <RecentActions workspaceId={workspaceId} />
    </section>
  );
}

function ConnectHowTo() {
  const info = useQuery(() => api.connectInfo(), []);
  const { copied, copy } = useCopy();
  if (info.initial) return <Skeleton className="h-40 rounded-2xl" />;
  if (info.error) return <ErrorNote onRetry={() => void info.refetch()}>{info.error}</ErrorNote>;
  const url = info.data?.mcp_url ?? '';

  return (
    <Card className="space-y-4 p-5">
      <div className="flex items-start gap-3">
        <Plug size={18} className="mt-0.5 shrink-0 text-ink" />
        <div className="min-w-0 flex-1">
          <h2 className="font-semibold text-ink">Connect an agent</h2>
          <p className="mt-1 text-sm leading-relaxed text-ink-muted">
            Okom is an MCP server. Add the address below to Claude, Codex or any MCP client and it
            can plan campaigns, run research, read replies and, if you allow it, send. Every
            action it takes is logged at the bottom of this page.
          </p>
        </div>
      </div>
      <CopyLine id="url" text={url} copied={copied} onCopy={copy} />
      <dl className="space-y-3 text-sm">
        <div>
          <dt className="mb-1 font-mono text-2xs uppercase tracking-widest text-ink-subtle">Claude.ai and Claude Desktop</dt>
          <dd className="text-ink-muted">
            Settings › Connectors › Add custom connector, paste the address, then sign in to Okom
            when asked. No key to copy.
          </dd>
        </div>
        <div>
          <dt className="mb-1 font-mono text-2xs uppercase tracking-widest text-ink-subtle">Claude Code</dt>
          <dd>
            <CopyLine id="claude" text={`claude mcp add --transport http okom ${url}`} copied={copied} onCopy={copy} />
          </dd>
        </div>
        <div>
          <dt className="mb-1 font-mono text-2xs uppercase tracking-widest text-ink-subtle">Codex</dt>
          <dd>
            <CopyLine id="codex" text={`codex mcp add okom --url ${url}`} copied={copied} onCopy={copy} />
          </dd>
        </div>
        <div>
          <dt className="mb-1 font-mono text-2xs uppercase tracking-widest text-ink-subtle">Anything else</dt>
          <dd className="text-ink-muted">
            Any MCP client that speaks OAuth works the same way. For a script or a config file
            that cannot sign in, create a personal access token below.
          </dd>
        </div>
      </dl>
    </Card>
  );
}

function ConnectedAgents() {
  const toast = useToast();
  const grants = useQuery(() => api.listConnections(), []);
  const [revoking, setRevoking] = useState<AgentConnection | null>(null);
  const [busy, setBusy] = useState(false);

  async function confirmRevoke() {
    if (!revoking) return;
    setBusy(true);
    try {
      await api.revokeConnection(revoking.id);
      grants.setData((current) => (current ?? []).filter((g) => g.id !== revoking.id));
      toast.success(`${revoking.client_name || 'The agent'} was disconnected`);
      setRevoking(null);
    } catch (err) {
      toast.error(errorMessage(err, 'Could not disconnect it'));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-3">
      <h3 className="font-mono text-xs uppercase tracking-widest text-ink">Connected agents</h3>
      {grants.initial ? (
        <Skeleton className="h-16 rounded-2xl" />
      ) : grants.error ? (
        <ErrorNote onRetry={() => void grants.refetch()}>{grants.error}</ErrorNote>
      ) : (grants.data ?? []).length === 0 ? (
        <EmptyState
          compact
          icon={<Plug size={18} />}
          title="Nothing connected yet"
          description="When you add Okom to Claude or Codex and approve it, it shows up here."
        />
      ) : (
        <Card className="divide-y divide-line">
          {(grants.data ?? []).map((grant) => (
            <div key={grant.id} className="flex flex-wrap items-center gap-3 px-4 py-3">
              <div className="min-w-0 flex-1">
                <div className="truncate text-sm text-ink">{grant.client_name || 'An MCP client'}</div>
                <div className="truncate text-xs text-ink-subtle">
                  {grant.workspace_name ? `Only ${grant.workspace_name}` : 'Every workspace you belong to'}
                  {' · '}
                  {grant.last_used_at ? `used ${relativeTime(grant.last_used_at)}` : 'not used yet'}
                </div>
              </div>
              <ScopeBadges scopes={grant.scopes} />
              <Button size="sm" variant="danger" onClick={() => setRevoking(grant)}>
                Disconnect
              </Button>
            </div>
          ))}
        </Card>
      )}
      {revoking && (
        <Modal
          title={`Disconnect ${revoking.client_name || 'this agent'}?`}
          description="It loses access straight away. It can ask to connect again, and you would approve it again."
          onClose={() => (busy ? undefined : setRevoking(null))}
          width="sm"
          footer={
            <>
              <Button onClick={() => setRevoking(null)} disabled={busy}>Keep it</Button>
              <Button variant="danger" onClick={() => void confirmRevoke()} loading={busy}>Disconnect</Button>
            </>
          }
        />
      )}
    </div>
  );
}

function PersonalTokens({ workspaceId }: { workspaceId: string }) {
  const toast = useToast();
  const { workspace } = useWorkspaces();
  const tokens = useQuery(() => api.listTokens(), []);
  const [creating, setCreating] = useState(false);
  const [minted, setMinted] = useState<PersonalToken | null>(null);
  const [revoking, setRevoking] = useState<PersonalToken | null>(null);
  const [busy, setBusy] = useState(false);
  const { copied, copy } = useCopy();

  async function confirmRevoke() {
    if (!revoking) return;
    setBusy(true);
    try {
      await api.revokeToken(revoking.id);
      tokens.setData((current) => (current ?? []).filter((t) => t.id !== revoking.id));
      toast.success(`Token “${revoking.name}” revoked`);
      setRevoking(null);
    } catch (err) {
      toast.error(errorMessage(err, 'Could not revoke it'));
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="space-y-3">
      <div className="flex items-center justify-between gap-3">
        <h3 className="font-mono text-xs uppercase tracking-widest text-ink">Personal access tokens</h3>
        <Button size="sm" variant="primary" icon={<KeyRound size={14} />} onClick={() => setCreating(true)}>
          New token
        </Button>
      </div>
      <p className="text-xs leading-relaxed text-ink-subtle">
        For a CLI config or a script that cannot sign in. Sent as{' '}
        <code className="font-mono">Authorization: Bearer okom_pat_…</code>. Treat it like a
        password: it does everything you can do, within the scopes you pick.
      </p>
      {tokens.initial ? (
        <Skeleton className="h-16 rounded-2xl" />
      ) : tokens.error ? (
        <ErrorNote onRetry={() => void tokens.refetch()}>{tokens.error}</ErrorNote>
      ) : (tokens.data ?? []).length === 0 ? (
        <EmptyState compact icon={<KeyRound size={18} />} title="No tokens" />
      ) : (
        <Card className="divide-y divide-line">
          {(tokens.data ?? []).map((token) => (
            <div key={token.id} className="flex flex-wrap items-center gap-3 px-4 py-3">
              <div className="min-w-0 flex-1">
                <div className="truncate text-sm text-ink">
                  {token.name} <span className="font-mono text-xs text-ink-subtle">{token.prefix}…</span>
                </div>
                <div className="truncate text-xs text-ink-subtle">
                  {token.workspace_name ? `Only ${token.workspace_name}` : 'Every workspace'}
                  {' · '}
                  {token.last_used_at ? `used ${relativeTime(token.last_used_at)}` : 'not used yet'}
                  {' · '}
                  {token.expires_at ? `expires ${dateTime(token.expires_at)}` : 'never expires'}
                </div>
              </div>
              <ScopeBadges scopes={token.scopes} />
              <Button size="sm" variant="danger" onClick={() => setRevoking(token)}>
                Revoke
              </Button>
            </div>
          ))}
        </Card>
      )}

      {creating && (
        <CreateTokenModal
          workspaceId={workspaceId}
          workspaceName={workspace?.name ?? 'this workspace'}
          onClose={() => setCreating(false)}
          onCreated={(token) => {
            tokens.setData((current) => [{ ...token, token: undefined }, ...(current ?? [])]);
            setCreating(false);
            setMinted(token);
          }}
        />
      )}

      {minted && minted.token && (
        <Modal
          title="Copy your token now"
          description="This is the only time it is shown. Okom keeps a hash, not the token."
          onClose={() => setMinted(null)}
          footer={<Button variant="primary" onClick={() => setMinted(null)}>I have copied it</Button>}
        >
          <div className="space-y-3">
            <CopyLine id="token" text={minted.token} copied={copied} onCopy={copy} />
            <p className="text-xs text-ink-subtle">For a Claude Code project, put it in <code className="font-mono">.mcp.json</code>:</p>
            <pre className="overflow-x-auto rounded-xl bg-ink p-3 font-mono text-2xs leading-relaxed text-canvas">
{JSON.stringify(
  {
    mcpServers: {
      okom: {
        type: 'http',
        url: '${OKOM_MCP_URL}',
        headers: { Authorization: 'Bearer ${OKOM_TOKEN}' },
      },
    },
  },
  null,
  2,
)}
            </pre>
          </div>
        </Modal>
      )}

      {revoking && (
        <Modal
          title={`Revoke “${revoking.name}”?`}
          description="Anything using it stops working straight away."
          onClose={() => (busy ? undefined : setRevoking(null))}
          width="sm"
          footer={
            <>
              <Button onClick={() => setRevoking(null)} disabled={busy}>Keep it</Button>
              <Button variant="danger" onClick={() => void confirmRevoke()} loading={busy}>Revoke</Button>
            </>
          }
        />
      )}
    </div>
  );
}

function CreateTokenModal({
  workspaceId,
  workspaceName,
  onClose,
  onCreated,
}: {
  workspaceId: string;
  workspaceName: string;
  onClose: () => void;
  onCreated: (token: PersonalToken) => void;
}) {
  const toast = useToast();
  const [name, setName] = useState('');
  const [write, setWrite] = useState(true);
  const [send, setSend] = useState(false);
  const [onlyHere, setOnlyHere] = useState(true);
  const [expiry, setExpiry] = useState('90');
  const [busy, setBusy] = useState(false);

  async function create() {
    if (!name.trim()) {
      toast.error('Give the token a name');
      return;
    }
    setBusy(true);
    try {
      const scopes: AgentScope[] = ['okom:read'];
      if (write) scopes.push('okom:write');
      if (send) scopes.push('okom:send');
      const token = await api.createToken({
        name: name.trim(),
        scopes,
        workspace_id: onlyHere ? workspaceId : null,
        expires_in_days: expiry ? Number(expiry) : null,
      });
      onCreated(token);
    } catch (err) {
      toast.error(errorMessage(err, 'Could not create the token'));
    } finally {
      setBusy(false);
    }
  }

  return (
    <Modal
      title="New personal access token"
      onClose={() => (busy ? undefined : onClose())}
      footer={
        <>
          <Button onClick={onClose} disabled={busy}>Cancel</Button>
          <Button variant="primary" onClick={() => void create()} loading={busy}>Create token</Button>
        </>
      }
    >
      <div className="space-y-4">
        <Field label="Name" hint="Where it lives, so you recognise it later. “Laptop Claude Code”, “Nightly report script”.">
          <input className="input" value={name} onChange={(e) => setName(e.target.value)} autoFocus maxLength={80} />
        </Field>
        <div className="space-y-3">
          <Toggle checked disabled onChange={() => undefined} label="Read" description="Campaigns, leads, replies, stats and credits. Every token can look." />
          <Toggle checked={write} onChange={setWrite} label="Plan and run" description="Create and plan campaigns, run research, resolve approvals, edit settings. Spends credits; sends nothing." />
          <Toggle checked={send} onChange={setSend} label="Send" description="Start sending, restart a sequence, approve reply drafts. Puts mail on the wire." />
        </div>
        <Toggle checked={onlyHere} onChange={setOnlyHere} label={`Only ${workspaceName}`} description="Off means every workspace you belong to, now and later." />
        <Field label="Expires">
          <Select value={expiry} onChange={setExpiry} options={EXPIRY} aria-label="Expiry" />
        </Field>
      </div>
    </Modal>
  );
}

function RecentActions({ workspaceId }: { workspaceId: string }) {
  const actions = useQuery(() => api.agentActions(workspaceId), [workspaceId]);

  return (
    <div className="space-y-3">
      <h3 className="font-mono text-xs uppercase tracking-widest text-ink">What agents did here</h3>
      {actions.initial ? (
        <Skeleton className="h-24 rounded-2xl" />
      ) : actions.error ? (
        <ErrorNote onRetry={() => void actions.refetch()}>{actions.error}</ErrorNote>
      ) : (actions.data ?? []).length === 0 ? (
        <EmptyState
          compact
          icon={<ScrollText size={18} />}
          title="No agent actions yet"
          description="Every tool call an agent makes in this workspace is written here, with what it cost."
        />
      ) : (
        <Card className="divide-y divide-line">
          {(actions.data ?? []).map((action) => (
            <ActionRow key={action.id} action={action} />
          ))}
        </Card>
      )}
    </div>
  );
}

function ActionRow({ action }: { action: AgentAction }) {
  const [open, setOpen] = useState(false);
  const args = Object.entries(action.args ?? {}).filter(([, v]) => v !== null && v !== undefined);
  return (
    <div className="px-4 py-2.5">
      <button type="button" onClick={() => setOpen((o) => !o)} className="flex w-full flex-wrap items-center gap-3 text-left">
        <span className="w-24 shrink-0 font-mono text-2xs text-ink-subtle">{relativeTime(action.created_at)}</span>
        <span className="min-w-0 flex-1 truncate text-sm text-ink">
          <span className="font-mono text-xs">{action.tool}</span>
          <span className="text-ink-subtle"> · {action.client_name || action.user_email}</span>
        </span>
        {action.credits_spent > 0 && (
          <span className="font-mono text-2xs text-ink-subtle">{num(action.credits_spent)} cr</span>
        )}
        {action.ok ? <Badge tone="neutral">ok</Badge> : <Badge status="failed" dot>failed</Badge>}
      </button>
      {open && (
        <div className="mt-2 space-y-1 rounded-xl bg-surface-hover p-3 font-mono text-2xs text-ink-muted">
          {args.length === 0 && <div>no arguments</div>}
          {args.map(([key, value]) => (
            <div key={key} className="truncate">
              <span className="text-ink">{key}</span> = {typeof value === 'string' ? value : JSON.stringify(value)}
            </div>
          ))}
          {!action.ok && action.error && (
            <div className="flex items-start gap-1 text-critical"><ShieldOff size={12} className="mt-0.5 shrink-0" />{action.error}</div>
          )}
          <div>{action.duration_ms} ms</div>
        </div>
      )}
    </div>
  );
}

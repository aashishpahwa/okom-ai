/**
 * Workspace settings.
 *
 * Tabbed, and the tab lives in the URL. That matters more than it sounds: half the
 * warnings in this app are "connect a mailbox" or "you are low on credits", and those
 * links can now land the user on the exact panel rather than at the top of a long page
 * with an instruction to scroll.
 */
import { useEffect, useState } from 'react';
import { useParams, useSearchParams } from 'react-router-dom';
import { Coins, Inbox, Palette, Plug, Send, Shield, Users, X } from 'lucide-react';
import { api, type Member, type ReplyLabel } from '@/lib/api';
import { useQuery, errorMessage } from '@/lib/useApi';
import { BrandEditor } from '@/components/BrandEditor';
import { MailboxSettings } from '@/components/MailboxSettings';
import { ProviderSettings } from '@/components/ProviderSettings';
import { ConnectionsPanel } from '@/components/Connections';
import { useWorkspaces } from '@/context/WorkspaceContext';
import { contactsFor, dateTime, humanise, initials, num } from '@/lib/format';
import { AUTO_SEND_LABELS } from '@/lib/replies';
import {
  HOURS,
  describeWindow,
  detectedTimezone,
  hourLabel,
  timeIn,
  timezoneOptions,
} from '@/lib/sendWindow';
import {
  Badge,
  Button,
  Card,
  EmptyState,
  ErrorNote,
  Field,
  InfoNote,
  Modal,
  PageHeader,
  Select,
  Skeleton,
  SkeletonText,
  Tabs,
  Toggle,
  cx,
  useToast,
} from '@/components/ui';

type TabKey = 'brand' | 'mailboxes' | 'sending' | 'team' | 'billing' | 'providers' | 'connections';
const TAB_KEYS: TabKey[] = [
  'brand',
  'mailboxes',
  'sending',
  'team',
  'billing',
  'providers',
  'connections',
];

export default function Settings() {
  const { workspaceId = '' } = useParams();
  const { workspace } = useWorkspaces();
  const [params, setParams] = useSearchParams();

  // An unknown ?tab= (an old link, a typo) used to render the tab strip over an empty
  // page; it falls back to the first panel instead.
  const requested = params.get('tab');
  const tab: TabKey = TAB_KEYS.includes(requested as TabKey) ? (requested as TabKey) : 'brand';
  const setTab = (next: TabKey) => setParams({ tab: next });

  return (
    <div className="mx-auto max-w-3xl space-y-6 px-4 py-6 sm:px-6 sm:py-8">
      <PageHeader title="Settings" description={workspace?.name} />

      <Tabs
        value={tab}
        onChange={setTab}
        tabs={[
          { value: 'brand', label: 'Brand', icon: <Palette size={14} /> },
          { value: 'mailboxes', label: 'Mailboxes', icon: <Inbox size={14} /> },
          { value: 'sending', label: 'Sending', icon: <Send size={14} /> },
          { value: 'team', label: 'Team', icon: <Users size={14} /> },
          { value: 'billing', label: 'Credits', icon: <Coins size={14} /> },
          { value: 'providers', label: 'Providers', icon: <Shield size={14} /> },
          { value: 'connections', label: 'Connections', icon: <Plug size={14} /> },
        ]}
      />

      {tab === 'brand' && <BrandPanel workspaceId={workspaceId} />}
      {tab === 'mailboxes' && <MailboxSettings workspaceId={workspaceId} />}
      {tab === 'sending' && (
        <>
          <SendingPanel workspaceId={workspaceId} />
          <SuppressionPanel workspaceId={workspaceId} />
        </>
      )}
      {tab === 'team' && <TeamPanel workspaceId={workspaceId} />}
      {tab === 'billing' && <BillingPanel workspaceId={workspaceId} />}
      {tab === 'providers' && <ProviderSettings workspaceId={workspaceId}
        canManage={workspace?.role === 'owner' || workspace?.role === 'admin'} />}
      {tab === 'connections' && <ConnectionsPanel workspaceId={workspaceId} />}
    </div>
  );
}

function BrandPanel({ workspaceId }: { workspaceId: string }) {
  const brand = useQuery(() => api.getBrand(workspaceId), [workspaceId]);

  if (brand.initial) {
    return (
      <Card className="space-y-4 p-5">
        <Skeleton className="h-4 w-32" />
        <SkeletonText lines={5} />
      </Card>
    );
  }
  if (brand.error) return <ErrorNote onRetry={() => void brand.refetch()}>{brand.error}</ErrorNote>;

  return (
    <section className="space-y-3">
      <p className="text-xs leading-relaxed text-ink-muted">
        Every email the agents write starts from this. Getting it right is the single highest
        leverage thing on this page.
      </p>
      {brand.data && (
        <BrandEditor workspaceId={workspaceId} brand={brand.data} onSaved={brand.setData} />
      )}
    </section>
  );
}

function SendingPanel({ workspaceId }: { workspaceId: string }) {
  const { workspace, refresh } = useWorkspaces();
  const toast = useToast();
  const [timezone, setTimezone] = useState(workspace?.timezone || 'UTC');
  const [windowStart, setWindowStart] = useState(workspace?.send_window_start ?? 9);
  const [windowEnd, setWindowEnd] = useState(workspace?.send_window_end ?? 17);
  const [weekends, setWeekends] = useState(workspace?.send_on_weekends ?? false);
  const [autoSend, setAutoSend] = useState<ReplyLabel[]>(workspace?.reply_auto_send_labels ?? []);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  useEffect(() => {
    if (workspace?.timezone) setTimezone(workspace.timezone);
  }, [workspace?.timezone]);
  useEffect(() => {
    if (!workspace) return;
    setWindowStart(workspace.send_window_start);
    setWindowEnd(workspace.send_window_end);
    setWeekends(workspace.send_on_weekends);
  }, [workspace?.send_window_start, workspace?.send_window_end, workspace?.send_on_weekends]); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => {
    if (workspace?.send_window_start !== undefined) setWindowStart(workspace.send_window_start);
  }, [workspace?.send_window_start]);

  useEffect(() => {
    if (workspace?.send_window_end !== undefined) setWindowEnd(workspace.send_window_end);
  }, [workspace?.send_window_end]);

  useEffect(() => {
    if (workspace?.send_on_weekends !== undefined) setWeekends(workspace.send_on_weekends);
  }, [workspace?.send_on_weekends]);

  const savedAutoSend = (workspace?.reply_auto_send_labels ?? []).join(',');
  useEffect(() => {
    setAutoSend(savedAutoSend ? (savedAutoSend.split(',') as ReplyLabel[]) : []);
  }, [savedAutoSend]);

  function toggleAutoSend(label: ReplyLabel, on: boolean) {
    setAutoSend((current) =>
      on ? [...new Set([...current, label])] : current.filter((item) => item !== label),
    );
  }

  // Every zone the browser knows, not a shortlist: a user in Lisbon or Auckland should
  // never have to pick the nearest wrong one.
  const detected = detectedTimezone();
  const zones = timezoneOptions(workspace?.timezone || 'UTC', detected);
  const localNow = timeIn(timezone);

  async function save() {
    setSaving(true);
    setError(null);
    try {
      await api.updateWorkspace(workspaceId, {
        timezone,
        send_window_start: windowStart,
        send_window_end: windowEnd,
        send_on_weekends: weekends,
        reply_auto_send_labels: autoSend,
      });
      await refresh();
      toast.success('Sending preferences saved');
    } catch (err) {
      setError(errorMessage(err, 'Could not save'));
    } finally {
      setSaving(false);
    }
  }

  const dirty =
    timezone !== workspace?.timezone ||
    windowStart !== workspace?.send_window_start ||
    windowEnd !== workspace?.send_window_end ||
    weekends !== workspace?.send_on_weekends ||
    autoSend.join(',') !== savedAutoSend;

  const hourOptions = HOURS.map((hour) => ({ value: String(hour), label: hourLabel(hour) }));

  return (
    <Card className="space-y-4 p-5">
      <Field
        label="Timezone"
        hint={
          localNow
            ? `Every hour on this page is read in this zone. It is ${localNow} there now.`
            : 'Every hour on this page is read in this zone.'
        }
      >
        <Select
          value={timezone}
          onChange={setTimezone}
          aria-label="Timezone"
          options={zones.map((zone) => ({
            value: zone,
            label: zone === detected ? `${zone} (detected)` : zone,
          }))}
        />
      </Field>

      <Field
        label="Sending hours"
        hint={
          <>
            {describeWindow(windowStart, windowEnd, weekends)} Set both to the same hour to
            send around the clock, or an end before the start for an overnight window.
          </>
        }
      >
        <div className="flex items-center gap-2">
          <Select
            className="flex-1"
            value={String(windowStart)}
            onChange={(value) => setWindowStart(Number(value))}
            aria-label="Sending starts at"
            options={hourOptions}
          />
          <span className="shrink-0 font-mono text-2xs uppercase tracking-wide text-ink-subtle">
            to
          </span>
          <Select
            className="flex-1"
            value={String(windowEnd)}
            onChange={(value) => setWindowEnd(Number(value))}
            aria-label="Sending ends at"
            options={hourOptions}
          />
        </div>
      </Field>

      <Toggle
        label="Send at weekends"
        description="Off by default. Cold mail on a Saturday reads as a machine, in most industries."
        checked={weekends}
        onChange={setWeekends}
      />

      <div className="space-y-4 border-t border-line pt-4">
        <div>
          <div className="text-sm font-medium text-ink">Replies</div>
          <p className="mt-0.5 text-xs leading-relaxed text-ink-muted">
            Every reply is read from your mailbox, given one of 7 labels, and answered by the
            agent when someone is interested, has an objection, or says not now. The answer
            proposes 2 to 3 meeting times inside your sending hours and asks for the meeting.
          </p>
        </div>
        <InfoNote>
          Start with everything off. Each draft then waits in the Inbox for you to read, edit
          and send. Once you have read 5 to 10 drafts and trust them, switch a label on and
          those replies go out on their own. Replies that mention legal action, refunds, or
          are angry always wait for you, whatever is switched on here.
        </InfoNote>
        {AUTO_SEND_LABELS.map((entry) => (
          <Toggle
            key={entry.label}
            label={entry.title}
            description={entry.description}
            checked={autoSend.includes(entry.label)}
            onChange={(on) => toggleAutoSend(entry.label, on)}
          />
        ))}
      </div>

      {error && <ErrorNote>{error}</ErrorNote>}

      <Button variant="primary" onClick={save} loading={saving} disabled={!dirty}>
        {dirty ? 'Save changes' : 'Saved'}
      </Button>
    </Card>
  );
}

/**
 * Who this workspace will never email again.
 *
 * The inbox tells the reader an unsubscribe "is added to your suppression list on the
 * spot", and the list itself was nowhere. It is also where a customer blocks a whole
 * domain by hand before a run, which is the polite way to keep an existing client out
 * of a cold sequence.
 */
function SuppressionPanel({ workspaceId }: { workspaceId: string }) {
  const toast = useToast();
  const list = useQuery(() => api.listSuppressions(workspaceId), [workspaceId]);
  const [value, setValue] = useState('');
  const [note, setNote] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function add() {
    const trimmed = value.trim();
    if (!trimmed) return;
    setBusy(true);
    setError(null);
    try {
      const body = trimmed.includes('@') ? { email: trimmed, note } : { domain: trimmed, note };
      const next = await api.addSuppression(workspaceId, body);
      list.setData(next);
      setValue('');
      setNote('');
      toast.success(trimmed.includes('@') ? 'Address blocked' : 'Domain blocked');
    } catch (err) {
      setError(errorMessage(err, 'Could not add that'));
    } finally {
      setBusy(false);
    }
  }

  async function remove(id: string) {
    try {
      await api.removeSuppression(workspaceId, id);
      list.setData((current) => (current ?? []).filter((entry) => entry.id !== id));
      toast.success('Block lifted');
    } catch (err) {
      toast.error(errorMessage(err, 'Could not remove that'));
    }
  }

  const entries = list.data ?? [];

  return (
    <Card className="mt-6 space-y-4 p-5">
      <div>
        <div className="text-sm font-medium text-ink">Never email</div>
        <p className="mt-0.5 text-xs leading-relaxed text-ink-muted">
          Addresses and domains on this list are skipped by every campaign in the workspace.
          Unsubscribes and bounces land here on their own; add a client or a competitor by hand.
        </p>
      </div>

      <form
        className="flex flex-col gap-2 sm:flex-row"
        onSubmit={(event) => {
          event.preventDefault();
          void add();
        }}
      >
        <input
          className="input flex-1"
          value={value}
          onChange={(event) => setValue(event.target.value)}
          placeholder="name@company.com or company.com"
          aria-label="Email address or domain to block"
        />
        <input
          className="input sm:w-48"
          value={note}
          onChange={(event) => setNote(event.target.value)}
          placeholder="Why (optional)"
          aria-label="Note"
        />
        <Button type="submit" loading={busy} disabled={!value.trim()}>
          Block
        </Button>
      </form>
      {error && <ErrorNote>{error}</ErrorNote>}

      {list.initial ? (
        <Skeleton className="h-16 rounded-lg" />
      ) : list.error ? (
        <ErrorNote onRetry={() => void list.refetch()}>{list.error}</ErrorNote>
      ) : entries.length === 0 ? (
        <EmptyState compact title="Nobody blocked yet" />
      ) : (
        <div className="divide-y divide-line rounded-xl border border-line">
          {entries.map((entry) => (
            <div key={entry.id} className="flex items-center gap-3 px-3 py-2">
              <div className="min-w-0 flex-1">
                <div className="truncate text-xs text-ink">{entry.email || `@${entry.domain}`}</div>
                <div className="truncate text-2xs text-ink-subtle">
                  {humanise(entry.reason)}
                  {entry.note ? ` · ${entry.note}` : ''} · {dateTime(entry.created_at)}
                </div>
              </div>
              <Badge tone={entry.domain ? 'brand' : 'neutral'}>
                {entry.domain ? 'Domain' : 'Address'}
              </Badge>
              <Button size="sm" onClick={() => void remove(entry.id)} aria-label="Remove">
                <X size={13} />
              </Button>
            </div>
          ))}
        </div>
      )}
    </Card>
  );
}

function TeamPanel({ workspaceId }: { workspaceId: string }) {
  const { workspace } = useWorkspaces();
  const toast = useToast();
  const members = useQuery(() => api.listMembers(workspaceId), [workspaceId]);
  const me = useQuery(() => api.me(), []);
  const [removing, setRemoving] = useState<Member | null>(null);
  const [busy, setBusy] = useState(false);
  const canManage = workspace?.role === 'owner' || workspace?.role === 'admin';

  async function confirmRemove() {
    if (!removing) return;
    setBusy(true);
    try {
      await api.removeMember(workspaceId, removing.user_id);
      members.setData((current) =>
        (current ?? []).filter((member) => member.user_id !== removing.user_id),
      );
      toast.success(`${removing.name || removing.email} removed`);
      setRemoving(null);
    } catch (err) {
      toast.error(errorMessage(err, 'Could not remove them'));
    } finally {
      setBusy(false);
    }
  }

  if (members.initial) {
    return (
      <Card className="space-y-3 p-5">
        {Array.from({ length: 3 }).map((_, index) => (
          <Skeleton key={index} className="h-10 rounded-lg" />
        ))}
      </Card>
    );
  }
  if (members.error) {
    return <ErrorNote onRetry={() => void members.refetch()}>{members.error}</ErrorNote>;
  }

  const data = members.data ?? [];

  return (
    <section className="space-y-3">
      {data.length === 0 ? (
        <EmptyState compact icon={<Users size={18} />} title="Just you so far" />
      ) : (
        <Card className="divide-y divide-line">
          {data.map((member) => (
            <div key={member.user_id} className="flex items-center gap-3 px-4 py-3">
              <span className="flex h-8 w-8 shrink-0 items-center justify-center rounded-full bg-surface-hover text-2xs font-semibold text-ink">
                {initials(member.name || member.email || '?')}
              </span>
              <div className="min-w-0 flex-1">
                <div className="truncate text-sm text-ink">{member.name || member.email}</div>
                {member.name && member.email && (
                  <div className="truncate text-xs text-ink-subtle">{member.email}</div>
                )}
              </div>
              <Badge tone={member.role === 'owner' ? 'brand' : 'neutral'}>
                {humanise(member.role)}
              </Badge>
              {canManage && member.user_id !== me.data?.id && (
                <Button size="sm" onClick={() => setRemoving(member)}>
                  Remove
                </Button>
              )}
            </div>
          ))}
        </Card>
      )}

      <p className="flex items-start gap-2 text-xs text-ink-subtle">
        <Shield size={13} className="mt-0.5 shrink-0" />
        Everything in a workspace is scoped to it, including leads, mailboxes and credits.
        Members see the same data; owners and admins can remove people. Teammates join by
        signing in with an invite while the beta runs; ask us at hello@okom.ai to add one.
      </p>

      {removing && (
        <Modal
          title={`Remove ${removing.name || removing.email}?`}
          description="They lose access to this workspace straight away. Nothing they created is deleted."
          onClose={() => (busy ? undefined : setRemoving(null))}
          width="sm"
          footer={
            <>
              <Button onClick={() => setRemoving(null)} disabled={busy}>
                Keep them
              </Button>
              <Button variant="danger" onClick={() => void confirmRemove()} loading={busy}>
                Remove
              </Button>
            </>
          }
        />
      )}
    </section>
  );
}

/**
 * Credits, and where they went.
 *
 * The ledger was already returned by `/credits` and thrown away by the client. Showing it
 * is the difference between a balance the customer trusts and a number that goes down for
 * reasons they cannot audit.
 */
function BillingPanel({ workspaceId }: { workspaceId: string }) {
  const credits = useQuery(() => api.getCredits(workspaceId), [workspaceId]);

  if (credits.initial) {
    return (
      <div className="space-y-4">
        <Skeleton className="h-28 rounded-xl" />
        <Skeleton className="h-48 rounded-xl" />
      </div>
    );
  }
  if (credits.error) {
    return <ErrorNote onRetry={() => void credits.refetch()}>{credits.error}</ErrorNote>;
  }

  const data = credits.data;
  const price = data?.result_price ?? 0;
  // Low is measured in what the balance buys, not in a number: fewer than ten contacts.
  const low = price > 0 && (data?.balance ?? 0) < price * 10;

  return (
    <div className="space-y-4">
      <Card className="p-5">
        <div className="font-mono text-2xs uppercase tracking-widest text-ink-subtle">
          Credit balance
        </div>
        <div className="mt-2 flex items-baseline gap-2">
          <span className="text-3xl font-semibold tracking-tight text-ink">
            {num(data?.balance ?? 0)}
          </span>
          <span className="text-sm text-ink-muted">credits</span>
          {low && <Badge tone="caution">Running low</Badge>}
        </div>
        {price > 0 && (
          <p className="mt-1 text-sm text-ink-muted">
            Enough for {contactsFor(data?.balance ?? 0, price)}, at {num(price)} credits each.
          </p>
        )}
        <p className="mt-2 text-xs leading-relaxed text-ink-muted">
          You are charged only for results: one contact found, with a deliverable address,
          costs {num(price)} credits, once. Searching, reading pages, verifying and writing
          emails cost nothing. A campaign that runs out of credits pauses at the step it
          reached and resumes when more are added.
        </p>
        <InfoNote>
          There is nothing to buy during the closed beta. When you need more, write to{' '}
          <a href="mailto:hello@okom.ai" className="underline underline-offset-2">
            hello@okom.ai
          </a>{' '}
          with what you are running and we will add them the same day.
        </InfoNote>
      </Card>

      <section className="space-y-2">
        <h2 className="text-sm font-semibold text-ink">Recent activity</h2>
        {(data?.recent.length ?? 0) === 0 ? (
          <EmptyState compact title="Nothing spent yet" />
        ) : (
          <Card className="divide-y divide-line">
            {data?.recent.map((entry, index) => (
              <div key={index} className="flex items-center gap-3 px-4 py-2.5">
                <div className="min-w-0 flex-1">
                  <div className="truncate text-xs text-ink">{humanise(entry.reason)}</div>
                  <div className="text-2xs text-ink-subtle">{dateTime(entry.created_at)}</div>
                </div>
                <span
                  className={cx(
                    'shrink-0 text-xs font-medium tabular-nums',
                    entry.delta >= 0 ? 'text-positive' : 'text-ink-muted',
                  )}
                >
                  {entry.delta >= 0 ? '+' : ''}
                  {num(entry.delta)}
                </span>
                <span className="hidden w-16 shrink-0 text-right text-2xs text-ink-subtle sm:block">
                  {num(entry.balance_after)}
                </span>
              </div>
            ))}
          </Card>
        )}
      </section>
    </div>
  );
}

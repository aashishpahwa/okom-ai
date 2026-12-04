/**
 * Mailbox connection.
 *
 * Campaigns send from the customer's own mailbox rather than a shared platform domain,
 * which is the single biggest factor in whether cold email reaches an inbox. The form
 * verifies credentials by logging in before saving, so a broken mailbox surfaces here
 * rather than silently stalling a campaign a week later.
 */
import { useEffect, useState } from 'react';
import { useSearchParams } from 'react-router-dom';
import {
  AlertTriangle,
  Check,
  Copy,
  ExternalLink,
  Inbox,
  KeyRound,
  Mail,
  Plus,
  SlidersHorizontal,
  Trash2,
} from 'lucide-react';
import { api, apiBase, type Mailbox } from '@/lib/api';
import { useQuery, errorMessage } from '@/lib/useApi';
import { num, relativeTime } from '@/lib/format';
import {
  Badge,
  Button,
  EmptyState,
  ErrorNote,
  Field,
  Meter,
  Modal,
  Select,
  Skeleton,
  Toggle,
  useToast,
} from '@/components/ui';

/**
 * The two providers most customers use, so they do not have to look up ports.
 *
 * Each carries its own app-password instructions. Sending people to "create an app
 * password" and stopping there is where this form loses them: at Google the page is
 * hidden entirely until 2-Step Verification is on, so a first-time user follows the
 * link, finds nothing, and concludes the product is broken.
 */
type Preset = {
  host: string;
  port: number;
  imap: string;
  passwordUrl: string;
  passwordLabel: string;
  steps: string[];
};

const PRESETS: Record<string, Preset> = {
  'Google Workspace': {
    host: 'smtp.gmail.com',
    port: 587,
    imap: 'imap.gmail.com',
    passwordUrl: 'https://myaccount.google.com/apppasswords',
    passwordLabel: 'Open Google app passwords',
    steps: [
      'Turn on 2-Step Verification first. Google hides the app password page until you do, and it shows an empty page rather than an explanation.',
      'Create a password on that page and name it Okom, so you can revoke this one without touching anything else.',
      'Paste the 16 characters below. Spaces do not matter.',
    ],
  },
  'Outlook / Microsoft 365': {
    host: 'smtp.office365.com',
    port: 587,
    imap: 'outlook.office365.com',
    passwordUrl: 'https://account.microsoft.com/security',
    passwordLabel: 'Open Microsoft security settings',
    steps: [
      'Turn on two-step verification first. No app password can be created without it.',
      'Create an app password under security settings and paste it below.',
      'If it is still refused, an admin has to enable authenticated SMTP for this mailbox in the Microsoft 365 admin centre.',
    ],
  },
};

/**
 * Deliberately loud. A muted grey hint below the field reads as boilerplate and gets
 * skipped by anyone who has filled in a password field before — which is exactly the
 * group that types their real Gmail password here out of habit. An amber, bordered
 * callout with its own heading breaks that pattern-match before they reach the input.
 */
function AppPasswordCallout({ config }: { config: Preset }) {
  return (
    <div
      className="space-y-2.5 rounded-2xl border-2 p-4"
      style={{ borderColor: 'var(--caution)', background: 'var(--caution-soft)' }}
    >
      <div
        className="flex items-center gap-2 text-sm font-semibold"
        style={{ color: 'var(--caution)' }}
      >
        <KeyRound size={16} className="shrink-0" />
        Not the password you sign in with
      </div>
      <p className="text-xs leading-relaxed text-ink-muted">
        Your regular email password will be rejected here, or worse, will fail to send without
        telling you why. This field wants a separate app password you generate once, below.
      </p>
      <ol className="list-decimal space-y-1 pl-4 text-xs leading-relaxed text-ink-muted">
        {config.steps.map((step) => (
          <li key={step}>{step}</li>
        ))}
      </ol>
      <a
        href={config.passwordUrl}
        target="_blank"
        rel="noreferrer"
        className="inline-flex items-center gap-1 text-xs font-semibold underline underline-offset-2"
        style={{ color: 'var(--caution)' }}
      >
        {config.passwordLabel}
        <ExternalLink size={11} />
      </a>
    </div>
  );
}

/**
 * Setting up an OAuth client is a fifteen-minute detour through Google Cloud, against
 * ninety seconds for an app password, so this path is offered second and named as the
 * advanced one. It earns its place for the customers who cannot use the other: Workspace
 * admins increasingly disable app passwords outright, which is otherwise a dead end.
 *
 * The customer registers the client in their own Google Cloud project, which makes them
 * both its developer and its only user. An Internal app then needs no Google verification,
 * has no hundred-user cap, and no seven-day token expiry.
 */
const GOOGLE_STEPS = [
  'Create a project at console.cloud.google.com, then enable the Gmail API for it.',
  'Under APIs and services, configure the OAuth consent screen. Choose Internal if this is a Google Workspace account, which skips Google verification entirely.',
  'Add the scope https://mail.google.com/ so the agent can both send and read replies.',
  'Create an OAuth client ID of type Web application, and paste the redirect URI below into its authorised redirect URIs.',
  'Copy the client ID and client secret from that client into this form.',
];

function CopyableUri({ value }: { value: string }) {
  const [copied, setCopied] = useState(false);

  async function copy() {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      // Clipboard is blocked outside a secure context. The value is on screen to select.
    }
  }

  return (
    <div className="flex items-center gap-2 rounded-xl border border-line bg-canvas px-3 py-2">
      <code className="min-w-0 flex-1 truncate font-mono text-2xs text-ink">{value}</code>
      <button
        type="button"
        onClick={() => void copy()}
        aria-label="Copy the redirect URI"
        className="btn-ghost h-7 w-7 shrink-0 px-0"
      >
        {copied ? <Check size={13} /> : <Copy size={13} />}
      </button>
    </div>
  );
}

export function MailboxSettings({ workspaceId }: { workspaceId: string }) {
  const toast = useToast();
  const [adding, setAdding] = useState(false);
  const [removing, setRemoving] = useState<Mailbox | null>(null);
  // One open panel at a time: these are per-mailbox limits, and two forms of numbers on
  // screen at once invites saving the wrong one.
  const [editing, setEditing] = useState<string | null>(null);
  const [params, setParams] = useSearchParams();

  const mailboxes = useQuery(() => api.listMailboxes(workspaceId), [workspaceId]);
  const list = mailboxes.data ?? [];

  // Google returns the browser here with the outcome on the URL, because the consent
  // screen is a full page redirect and there is no component left to hold the result.
  const oauthResult = params.get('mailbox');
  useEffect(() => {
    if (!oauthResult) return;
    const detail = params.get('detail') ?? '';
    if (oauthResult === 'connected') {
      toast.success(detail || 'Mailbox connected');
    } else {
      toast.error(detail || 'Google did not connect that mailbox');
    }
    params.delete('mailbox');
    params.delete('detail');
    setParams(params, { replace: true });
    void mailboxes.refetch();
    // Keyed on the outcome alone: re-running when the query object identity changes
    // would re-toast a result already cleared from the URL.
  }, [oauthResult]);

  async function remove(mailbox: Mailbox) {
    try {
      await api.deleteMailbox(workspaceId, mailbox.id);
      await mailboxes.refetch();
      toast.success(`Disconnected ${mailbox.email}`);
    } catch (err) {
      toast.error(errorMessage(err, 'Could not disconnect that mailbox'));
    } finally {
      setRemoving(null);
    }
  }

  return (
    <section className="space-y-3">
      <div className="flex flex-wrap items-start justify-between gap-3">
        <p className="max-w-prose text-xs leading-relaxed text-ink-muted">
          Campaigns send from your own mailbox rather than a shared platform domain, which is
          the single biggest factor in whether cold email reaches an inbox at all. The same
          mailbox is read every 2 minutes for replies, so the agent can label and answer them.
        </p>
        {!adding && list.length > 0 && (
          <Button size="sm" icon={<Plus size={14} />} onClick={() => setAdding(true)}>
            Connect
          </Button>
        )}
      </div>

      {mailboxes.error && (
        <ErrorNote onRetry={() => void mailboxes.refetch()}>{mailboxes.error}</ErrorNote>
      )}

      {mailboxes.initial ? (
        <div className="space-y-2">
          {Array.from({ length: 2 }).map((_, index) => (
            <Skeleton key={index} className="h-[76px] rounded-xl" />
          ))}
        </div>
      ) : list.length === 0 && !adding ? (
        <EmptyState
          icon={<Inbox size={18} />}
          title="No mailbox connected"
          description="Campaigns will find leads, research them and draft emails without one, but they hold at the sending step until a mailbox exists."
          action={
            <Button variant="primary" icon={<Plus size={15} />} onClick={() => setAdding(true)}>
              Connect a mailbox
            </Button>
          }
        />
      ) : (
        <div className="space-y-2">
          {list.map((mailbox) => {
            const remaining = mailbox.remaining_today ?? mailbox.daily_cap;
            return (
              <div key={mailbox.id} className="card p-4">
                <div className="flex items-center gap-3">
                  <Mail size={16} className="shrink-0 text-ink-subtle" />
                  <div className="min-w-0 flex-1">
                    <div className="truncate text-sm text-ink">{mailbox.email}</div>
                    <div className="text-xs text-ink-subtle">
                      {mailbox.display_name && `${mailbox.display_name} · `}
                      {mailbox.provider === 'gmail' && 'Google OAuth · '}
                      {num(remaining)} sends available today
                      {mailbox.warmup_started_at
                        ? ` · warm-up day ${num(mailbox.warmup_days ?? 1)}, toward ${num(mailbox.daily_cap)}/day`
                        : ` · ${num(mailbox.daily_cap)}/day cap`}
                    </div>
                  </div>
                  <Badge status={mailbox.status} />
                  <button
                    className="btn-ghost h-8 w-8 px-0"
                    aria-label={`Sending controls for ${mailbox.email}`}
                    aria-expanded={editing === mailbox.id}
                    onClick={() => setEditing(editing === mailbox.id ? null : mailbox.id)}
                  >
                    <SlidersHorizontal size={14} />
                  </button>
                  <button
                    className="btn-ghost h-8 w-8 px-0"
                    aria-label={`Disconnect ${mailbox.email}`}
                    onClick={() => setRemoving(mailbox)}
                  >
                    <Trash2 size={14} />
                  </button>
                </div>

                <Meter
                  className="mt-3"
                  value={remaining}
                  max={mailbox.daily_cap}
                  tone={remaining === 0 ? 'caution' : 'positive'}
                />

                {mailbox.last_error && (
                  <p className="mt-2.5 text-xs text-critical">{mailbox.last_error}</p>
                )}

                <p
                  className={
                    mailbox.imap_last_error
                      ? 'mt-2.5 text-xs text-critical'
                      : 'mt-2.5 text-2xs text-ink-subtle'
                  }
                >
                  {!mailbox.imap_host
                    ? 'Replies are not read from this mailbox. Reconnect it with a provider preset to add reading.'
                    : mailbox.imap_last_error
                      ? `Replies cannot be read: ${mailbox.imap_last_error}`
                      : mailbox.imap_synced_at
                        ? `Replies checked ${relativeTime(mailbox.imap_synced_at)}. Checked again every 2 minutes.`
                        : 'Replies will be checked within 2 minutes of the worker starting.'}
                </p>

                {mailbox.warmup_started_at && (
                  <p className="mt-2 text-2xs leading-relaxed text-ink-subtle">
                    Warming up: the daily limit rises by {num(mailbox.warmup_daily_increment)} for
                    every day this mailbox sends, toward {num(mailbox.daily_cap)}. Days it sends
                    nothing do not count, because reputation is built by delivered mail rather than
                    by time passing.
                  </p>
                )}

                {editing === mailbox.id && (
                  <MailboxControls
                    workspaceId={workspaceId}
                    mailbox={mailbox}
                    onSaved={() => mailboxes.refetch()}
                    onClose={() => setEditing(null)}
                  />
                )}
              </div>
            );
          })}
        </div>
      )}

      {adding && (
        <ConnectForm
          workspaceId={workspaceId}
          onDone={async () => {
            setAdding(false);
            await mailboxes.refetch();
            toast.success('Mailbox connected');
          }}
          onCancel={() => setAdding(false)}
        />
      )}

      {removing && (
        <Modal
          title="Disconnect this mailbox?"
          width="sm"
          description={`${removing.email} will stop sending. Campaigns using it hold until another mailbox is connected.`}
          onClose={() => setRemoving(null)}
          footer={
            <>
              <Button onClick={() => setRemoving(null)}>Cancel</Button>
              <Button variant="danger" onClick={() => void remove(removing)}>
                Disconnect
              </Button>
            </>
          }
        />
      )}
    </section>
  );
}

/**
 * Sending controls for a mailbox that is already connected.
 *
 * All of this used to be fixed at connect time, which left two dead ends: an address that
 * had been sending for years still had to serve a ramp it did not need, and pausing one
 * meant disconnecting it, which threw away its warm-up history with it.
 *
 * Credentials are absent on purpose. They are verified by logging in before they are
 * stored, so changing them is reconnecting the mailbox rather than editing it.
 */
function MailboxControls({
  workspaceId,
  mailbox,
  onSaved,
  onClose,
}: {
  workspaceId: string;
  mailbox: Mailbox;
  onSaved: () => Promise<unknown>;
  onClose: () => void;
}) {
  const toast = useToast();
  const [dailyCap, setDailyCap] = useState(mailbox.daily_cap);
  const [increment, setIncrement] = useState(mailbox.warmup_daily_increment);
  const [warmup, setWarmup] = useState(mailbox.warmup_started_at !== null);
  const [active, setActive] = useState(mailbox.status === 'active');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function save() {
    setBusy(true);
    setError(null);
    try {
      await api.updateMailbox(workspaceId, mailbox.id, {
        daily_cap: dailyCap,
        warmup_daily_increment: increment,
        warmup,
        status: active ? 'active' : 'paused',
      });
      await onSaved();
      toast.success(`Updated ${mailbox.email}`);
      onClose();
    } catch (err) {
      setError(errorMessage(err, 'Could not save those settings'));
      setBusy(false);
    }
  }

  return (
    <div className="mt-3 space-y-4 border-t border-line pt-4">
      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Daily send limit" hint="Above roughly 50 a day, deliverability suffers.">
          <input
            className="input"
            type="number"
            min={1}
            max={500}
            value={dailyCap}
            aria-label="Daily send limit"
            onChange={(e) => setDailyCap(Number(e.target.value))}
          />
        </Field>
        <Field label="Warm-up step" hint="Sends added for each day this mailbox sends on.">
          <input
            className="input"
            type="number"
            min={1}
            max={500}
            value={increment}
            aria-label="Warm-up step"
            disabled={!warmup}
            onChange={(e) => setIncrement(Number(e.target.value))}
          />
        </Field>
      </div>

      <Toggle
        checked={warmup}
        onChange={setWarmup}
        label="Warm up this mailbox"
        description={
          mailbox.warmup_started_at
            ? `Day ${mailbox.warmup_days ?? 1} of the ramp. Turning it off sends at the full daily limit from the next message.`
            : 'Off means the full daily limit straight away. Turn it on to start a new ramp at day one, which is what a new domain needs.'
        }
      />

      <Toggle
        checked={active}
        onChange={setActive}
        label="Sending enabled"
        description="A paused mailbox keeps its credentials and its warm-up history, and sends nothing until you turn it back on."
      />

      {error && <ErrorNote>{error}</ErrorNote>}

      <div className="flex items-center gap-2">
        <Button size="sm" variant="primary" onClick={() => void save()} loading={busy}>
          Save
        </Button>
        <Button size="sm" variant="ghost" onClick={onClose} disabled={busy}>
          Cancel
        </Button>
      </div>
    </div>
  );
}

type ConnectMode = 'password' | 'google';

function ConnectForm({
  workspaceId,
  onDone,
  onCancel,
}: {
  workspaceId: string;
  onDone: () => Promise<void>;
  onCancel: () => void;
}) {
  const [mode, setMode] = useState<ConnectMode>('password');
  const [preset, setPreset] = useState('Google Workspace');
  const [email, setEmail] = useState('');
  const [displayName, setDisplayName] = useState('');
  const [password, setPassword] = useState('');
  // Checked on blur rather than every keystroke, so the warning does not flash on while a
  // correctly-pasted app password is still mid-paste.
  const [passwordTouched, setPasswordTouched] = useState(false);
  const [clientId, setClientId] = useState('');
  const [clientSecret, setClientSecret] = useState('');
  const [dailyCap, setDailyCap] = useState(40);
  // On by default: most mailboxes connected here are new, and the ramp costs an already
  // warm one a week of volume it did not need to give up.
  const [warmup, setWarmup] = useState(true);
  const [increment, setIncrement] = useState(5);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const config = PRESETS[preset];
  // Every provider here issues a 16-character app password. A regular account password
  // almost never happens to land on exactly 16, so this catches the habitual paste without
  // needing to know what either provider's password actually looks like.
  const cleanedPassword = password.replace(/\s+/g, '');
  const passwordLooksWrong = passwordTouched && cleanedPassword.length > 0 && cleanedPassword.length !== 16;

  // The API cannot derive its own public URL behind Traefik, so the browser supplies it.
  // The customer registers this exact string with Google, which then refuses anything else.
  const redirectUri = `${apiBase()}/oauth/google/callback`;

  async function submitPassword() {
    setBusy(true);
    setError(null);
    try {
      await api.connectMailbox(workspaceId, {
        email,
        display_name: displayName || email.split('@')[0],
        smtp_host: config.host,
        smtp_port: config.port,
        smtp_username: email,
        smtp_password: password,
        imap_host: config.imap,
        daily_cap: dailyCap,
        start_warmup: warmup,
        warmup_daily_increment: increment,
      });
      await onDone();
    } catch (err) {
      setError(errorMessage(err, 'Could not connect the mailbox'));
      setBusy(false);
    }
  }

  async function submitGoogle() {
    setBusy(true);
    setError(null);
    try {
      const { authorization_url } = await api.startGoogleOAuth(workspaceId, {
        email,
        display_name: displayName || email.split('@')[0],
        client_id: clientId.trim(),
        client_secret: clientSecret.trim(),
        redirect_uri: redirectUri,
        return_url: `${window.location.origin}${window.location.pathname}`,
        daily_cap: dailyCap,
        start_warmup: warmup,
        warmup_daily_increment: increment,
      });
      // A full page navigation, not a popup: Google refuses to render consent in a frame,
      // and the callback returns here with the outcome on the query string.
      window.location.href = authorization_url;
    } catch (err) {
      setError(errorMessage(err, 'Could not start the Google connection'));
      setBusy(false);
    }
  }

  const ready =
    mode === 'password' ? Boolean(email && password) : Boolean(email && clientId && clientSecret);

  return (
    <div className="card space-y-4 p-5">
      <div className="flex gap-2">
        <Button
          size="sm"
          variant={mode === 'password' ? 'primary' : 'ghost'}
          onClick={() => setMode('password')}
        >
          App password
        </Button>
        <Button
          size="sm"
          variant={mode === 'google' ? 'primary' : 'ghost'}
          onClick={() => setMode('google')}
        >
          Your own Google credentials
        </Button>
      </div>

      <p className="text-2xs leading-relaxed text-ink-subtle">
        {mode === 'password'
          ? 'About ninety seconds. Works for Google and Microsoft, and is the right choice unless an administrator has blocked app passwords.'
          : 'About fifteen minutes, and it needs access to Google Cloud. Use this when app passwords are blocked for the account, or when you would rather hold your own credentials.'}
      </p>

      {mode === 'password' && (
        <Field label="Provider">
          <Select
            value={preset}
            onChange={setPreset}
            aria-label="Mail provider"
            options={Object.keys(PRESETS).map((key) => ({ value: key, label: key }))}
          />
        </Field>
      )}

      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Email address">
          <input
            className="input"
            type="email"
            autoComplete="off"
            value={email}
            placeholder="you@yourcompany.com"
            onChange={(e) => setEmail(e.target.value)}
          />
        </Field>
        <Field label="From name">
          <input
            className="input"
            value={displayName}
            placeholder="Sam Rivera"
            onChange={(e) => setDisplayName(e.target.value)}
          />
        </Field>
      </div>

      {mode === 'password' ? (
        <div className="space-y-3">
          <AppPasswordCallout config={config} />
          <Field
            label="App password"
            hint={
              passwordLooksWrong ? (
                <span
                  className="flex items-start gap-1.5 font-medium"
                  style={{ color: 'var(--caution)' }}
                >
                  <AlertTriangle size={13} className="mt-0.5 shrink-0" />
                  App passwords are 16 characters; this one is {cleanedPassword.length}. Make
                  sure it was copied from the app passwords page above, not your regular
                  sign-in password.
                </span>
              ) : (
                'Paste the 16-character app password from above, not your regular sign-in password.'
              )
            }
          >
            <input
              className="input"
              type="password"
              autoComplete="new-password"
              placeholder="abcd efgh ijkl mnop"
              value={password}
              onBlur={() => setPasswordTouched(true)}
              onChange={(e) => setPassword(e.target.value)}
            />
          </Field>
        </div>
      ) : (
        <div className="space-y-4">
          <div className="rounded-2xl border border-line bg-canvas p-4">
            <div className="label mb-2">In Google Cloud, once</div>
            <ol className="list-decimal space-y-1 pl-4 text-xs leading-relaxed text-ink-muted">
              {GOOGLE_STEPS.map((step) => (
                <li key={step}>{step}</li>
              ))}
            </ol>
            <div className="mt-3">
              <div className="label mb-1.5">Authorised redirect URI</div>
              <CopyableUri value={redirectUri} />
            </div>
            <a
              href="https://console.cloud.google.com/apis/credentials"
              target="_blank"
              rel="noreferrer"
              className="mt-3 inline-flex items-center gap-1 text-xs text-ink underline underline-offset-2"
            >
              Open Google Cloud credentials
              <ExternalLink size={11} />
            </a>
          </div>

          <div className="grid gap-4 sm:grid-cols-2">
            <Field label="Client ID">
              <input
                className="input"
                value={clientId}
                placeholder="1234567890-abc.apps.googleusercontent.com"
                onChange={(e) => setClientId(e.target.value)}
              />
            </Field>
            <Field label="Client secret">
              <input
                className="input"
                type="password"
                autoComplete="new-password"
                value={clientSecret}
                onChange={(e) => setClientSecret(e.target.value)}
              />
            </Field>
          </div>
        </div>
      )}

      <div className="grid gap-4 sm:grid-cols-2">
        <Field label="Daily send limit" hint="Above roughly 50 a day, deliverability suffers.">
          <input
            className="input"
            type="number"
            min={1}
            max={500}
            value={dailyCap}
            aria-label="Daily send limit"
            onChange={(e) => setDailyCap(Number(e.target.value))}
          />
        </Field>
        <Field label="Warm-up step" hint="Sends added for each day this mailbox sends on.">
          <input
            className="input"
            type="number"
            min={1}
            max={500}
            value={increment}
            aria-label="Warm-up step"
            disabled={!warmup}
            onChange={(e) => setIncrement(Number(e.target.value))}
          />
        </Field>
      </div>

      <Toggle
        checked={warmup}
        onChange={setWarmup}
        label="Warm up this mailbox"
        description="Start at one step a day and climb toward the limit. Turn it off only for an address that already sends this much every day, because a new one that opens at full volume gets filtered."
      />

      {error && <ErrorNote>{error}</ErrorNote>}

      <div className="flex items-center gap-2">
        <Button
          variant="primary"
          onClick={mode === 'password' ? submitPassword : submitGoogle}
          loading={busy}
          disabled={!ready}
        >
          {mode === 'password'
            ? busy
              ? 'Verifying credentials'
              : 'Connect mailbox'
            : busy
              ? 'Opening Google'
              : 'Continue with Google'}
        </Button>
        <Button variant="ghost" onClick={onCancel} disabled={busy}>
          Cancel
        </Button>
      </div>
    </div>
  );
}

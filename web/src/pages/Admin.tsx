/**
 * The closed-beta console.
 *
 * Everything `scripts/beta_invite.py` does, for an operator who does not have a shell on
 * the box: read the list, mint a code, decline. The code is the whole point of the screen,
 * so it is shown in full, in mono, with one click to copy, and it stays visible after the
 * row moves on rather than hiding behind a second lookup.
 *
 * Reachable at /admin rather than under a workspace, because an operator with no workspace
 * of their own is the normal case: the first person here is gated by the very list they
 * are being asked to operate.
 */
import { useCallback, useEffect, useState } from 'react';
import { Link } from 'react-router-dom';
import { ArrowLeft, Check, Copy, ExternalLink, Mail, Plus, X } from 'lucide-react';
import { api, type BetaRequest } from '@/lib/api';
import { errorMessage, useQuery } from '@/lib/useApi';
import { Eyebrow, Logo } from '@/components/Brand';
import { Badge, Button, ErrorNote, Field, SkeletonTable, useToast } from '@/components/ui';
import UsagePanel from '@/components/UsagePanel';

const FILTERS = ['all', 'pending', 'invited', 'redeemed', 'declined'] as const;
type Filter = (typeof FILTERS)[number];

/** The date only. The hour an invite was minted has never mattered to anyone reading this. */
function day(value: string | null): string {
  if (!value) return '';
  return new Date(value).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
}

/**
 * A safe href for the website an applicant typed, or null if there is not one.
 *
 * This string came from a public form, so it is attacker-controlled: a `javascript:` value
 * would otherwise run in the operator's session the moment they clicked it. Http and https
 * only, and most people type "company.com" without a scheme.
 */
export function websiteUrl(website: string): string | null {
  const raw = website.trim();
  if (!raw) return null;
  try {
    const url = new URL(/^[a-z][a-z0-9+.-]*:/i.test(raw) ? raw : `https://${raw}`);
    return url.protocol === 'http:' || url.protocol === 'https:' ? url.toString() : null;
  } catch {
    return null;
  }
}

/** The applicant's website, when there is one we can safely offer as a link. */
function WebsiteLink({ website }: { website: string }) {
  const href = websiteUrl(website);
  if (!href) return null;
  return (
    <a
      href={href}
      target="_blank"
      rel="noreferrer noopener"
      className="mt-1 inline-flex items-center gap-1 text-xs text-ink-muted underline underline-offset-2 hover:text-ink"
    >
      {website}
      <ExternalLink size={11} />
    </a>
  );
}

export default function Admin() {
  const toast = useToast();
  const [filter, setFilter] = useState<Filter>('pending');
  const [busyEmail, setBusyEmail] = useState('');
  const [copied, setCopied] = useState('');
  const [inviteEmail, setInviteEmail] = useState('');
  const [actionError, setActionError] = useState<string | null>(null);

  const load = useCallback(
    () => api.betaRequests(filter === 'all' ? undefined : filter),
    [filter],
  );
  const { data, initial, error, refetch } = useQuery<BetaRequest[]>(load, [filter]);

  // The tick is a confirmation, not a state: clear it so a later copy still blinks.
  useEffect(() => {
    if (!copied) return;
    const timer = window.setTimeout(() => setCopied(''), 2000);
    return () => window.clearTimeout(timer);
  }, [copied]);

  async function copy(code: string) {
    try {
      await navigator.clipboard.writeText(code);
      setCopied(code);
    } catch {
      // Clipboard access can be refused. The code is on screen either way.
    }
  }

  async function act(email: string, action: 'invite' | 'decline') {
    setBusyEmail(email);
    setActionError(null);
    try {
      if (action === 'invite') {
        const row = await api.betaInvite(email);
        toast.success(`Invited ${row.email}`);
        if (row.invite_code) await copy(row.invite_code);
      } else {
        await api.betaDecline(email);
        toast.success(`Declined ${email}`);
      }
      setInviteEmail('');
      await refetch();
    } catch (err) {
      setActionError(errorMessage(err, `Could not ${action} ${email}`));
    } finally {
      setBusyEmail('');
    }
  }

  const rows = data ?? [];
  const typed = inviteEmail.trim();

  return (
    <div className="min-h-screen px-6 py-8 lg:px-10">
      <div className="flex items-center justify-between">
        <Logo />
        <Link
          to="/app"
          className="inline-flex items-center gap-1.5 font-mono text-xs uppercase tracking-widest text-ink-subtle transition-colors hover:text-ink"
        >
          <ArrowLeft size={13} /> Back to the app
        </Link>
      </div>

      <div className="mx-auto mt-10 max-w-4xl">
        <header>
          <Eyebrow n="01">Closed beta</Eyebrow>
          <h1 className="h-sub text-ink">Who gets in.</h1>
          <p className="mt-3 max-w-xl text-sm leading-relaxed text-ink-muted">
            Inviting mints a one-use code, emails it to them, and copies it here in case
            you want to send it yourself.
          </p>
        </header>

        {/* Invite an address that never filled in the form. */}
        <form
          className="mt-7 flex flex-wrap items-end gap-3"
          onSubmit={(event) => {
            event.preventDefault();
            if (typed) void act(typed, 'invite');
          }}
        >
          <div className="min-w-[260px] flex-1">
            <Field label="Invite an address directly">
              <input
                className="input"
                type="email"
                autoComplete="off"
                placeholder="someone@company.com"
                value={inviteEmail}
                onChange={(event) => setInviteEmail(event.target.value)}
              />
            </Field>
          </div>
          <Button
            variant="primary"
            type="submit"
            icon={<Plus size={15} />}
            loading={Boolean(typed) && busyEmail === typed}
            disabled={!typed}
          >
            Invite
          </Button>
        </form>

        <div className="mt-7 flex flex-wrap gap-1.5">
          {FILTERS.map((option) => (
            <button
              key={option}
              onClick={() => setFilter(option)}
              className={
                option === filter
                  ? 'rounded-full bg-ink px-3 py-1 font-mono text-2xs uppercase tracking-wider text-canvas'
                  : 'rounded-full border border-line px-3 py-1 font-mono text-2xs uppercase tracking-wider text-ink-muted transition-colors hover:border-line-strong hover:text-ink'
              }
            >
              {option}
            </button>
          ))}
        </div>

        {actionError && (
          <div className="mt-4">
            <ErrorNote>{actionError}</ErrorNote>
          </div>
        )}

        <div className="mt-4">
          {initial ? (
            <SkeletonTable rows={5} columns={4} />
          ) : error ? (
            <ErrorNote onRetry={() => void refetch()}>{error}</ErrorNote>
          ) : rows.length === 0 ? (
            <p className="card px-4 py-8 text-center text-sm text-ink-muted">
              Nothing with that status.
            </p>
          ) : (
            <ul className="card divide-y divide-line overflow-hidden">
              {rows.map((row) => (
                <li
                  key={row.id}
                  className="flex flex-wrap items-center gap-x-4 gap-y-3 px-4 py-3.5"
                >
                  <div className="min-w-[220px] flex-1">
                    <div className="flex items-center gap-2">
                      <span className="truncate text-sm font-medium text-ink">{row.email}</span>
                      <Badge status={row.status} />
                    </div>
                    <p className="mt-0.5 truncate text-xs text-ink-muted">
                      {[row.name, row.company, row.monthly_volume, day(row.created_at)]
                        .filter(Boolean)
                        .join(' · ') || 'No details given'}
                    </p>
                    <WebsiteLink website={row.website} />
                    {/* What they sell and to whom, in their words. It is the whole reason
                        this screen exists, and it was the one field it did not show. */}
                    {row.use_case && (
                      <p
                        title={row.use_case}
                        className="mt-1.5 line-clamp-3 max-w-prose whitespace-pre-line text-xs leading-relaxed text-ink-muted"
                      >
                        {row.use_case}
                      </p>
                    )}
                  </div>

                  {row.invite_code && (
                    <button
                      onClick={() => void copy(row.invite_code ?? '')}
                      title="Copy the code"
                      className="inline-flex items-center gap-2 rounded-lg border border-line bg-surface-sunken px-2.5 py-1.5 font-mono text-xs text-ink transition-colors hover:border-line-strong"
                    >
                      {row.invite_code}
                      {copied === row.invite_code ? <Check size={13} /> : <Copy size={13} />}
                    </button>
                  )}

                  <div className="flex gap-2">
                    {row.status !== 'redeemed' && (
                      <Button
                        size="sm"
                        icon={<Mail size={13} />}
                        loading={busyEmail === row.email}
                        onClick={() => void act(row.email, 'invite')}
                      >
                        {row.status === 'invited' ? 'Reissue' : 'Invite'}
                      </Button>
                    )}
                    {row.status === 'pending' && (
                      <Button
                        size="sm"
                        variant="ghost"
                        icon={<X size={13} />}
                        loading={busyEmail === row.email}
                        onClick={() => void act(row.email, 'decline')}
                      >
                        Decline
                      </Button>
                    )}
                  </div>
                </li>
              ))}
            </ul>
          )}
        </div>

        <section className="mt-16">
          <Eyebrow n="02">Usage</Eyebrow>
          <h1 className="h-sub text-ink">What a result costs.</h1>
          <p className="mt-3 max-w-xl text-sm leading-relaxed text-ink-muted">
            Metering records what every vendor call cost. The funnel records what came out.
            Neither answers the pricing question on its own, so this divides one by the
            other.
          </p>
          <div className="mt-8">
            <UsagePanel />
          </div>
        </section>
      </div>
    </div>
  );
}

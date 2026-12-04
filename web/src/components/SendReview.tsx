/**
 * The send review: who a finished run found, and a yes or a no for each of them.
 *
 * A run ends with everyone it found held, and it used to end there in silence. The
 * campaign said "completed", the last card went ink, and the only way on was a button
 * inside the email preview that emailed every one of them at once. Nobody could tell there
 * was a next step, let alone that it was theirs.
 *
 * So this sits above the tabs until it is done, it says what happens after, and it offers
 * no way to send until every person on it has an answer. "Approve the rest" is there for a
 * long list, but only below the list it applies to.
 */
import { useEffect, useMemo, useState } from 'react';
import { Link } from 'react-router-dom';
import { Check, ChevronDown, ChevronRight, Send, UserCheck, X } from 'lucide-react';
import {
  api,
  type EmailPreview,
  type HeldPerson,
  type SendReview as Review,
} from '@/lib/api';
import { errorMessage, usePersistentState, useQuery } from '@/lib/useApi';
import { num } from '@/lib/format';
import { leadLabel } from '@/lib/nodes';
import { Badge, Button, ErrorNote, Skeleton, Spinner, cx, useToast, type Tone } from '@/components/ui';

type Decision = 'approve' | 'decline';

/** The id the header's "Review" button scrolls to. */
export const SEND_REVIEW_ID = 'send-review';

function plural(count: number, one: string, many: string): string {
  return `${num(count)} ${count === 1 ? one : many}`;
}

function field(data: Record<string, unknown>, key: string): string {
  const value = data[key];
  return typeof value === 'string' ? value.trim() : '';
}

/** A held lead as a person: who, what they do, where, and at which address. */
export function describePerson(person: HeldPerson) {
  const data = (person.data ?? {}) as Record<string, unknown>;
  const email = person.email || field(data, 'email');
  const name = field(data, 'contact_name');
  const company = leadLabel(person).primary;
  return {
    name: name || email || company,
    role: field(data, 'contact_role'),
    company: company && company !== email && company !== name ? company : '',
    email,
    status: field(data, 'email_status') || 'unverified',
    why: whyThem(data),
  };
}

/*
  Why this person is on the list, in the campaign's own words. The lead's shape is decided
  per campaign, so the reason lives under whatever the qualifying step called it; the same
  keywords the review gate reads decide which field that is.
*/
function whyThem(data: Record<string, unknown>): string {
  for (const [key, value] of Object.entries(data)) {
    const k = key.toLowerCase();
    if (!['reason', 'fit', 'evidence', 'why'].some((word) => k.includes(word))) continue;
    if (typeof value === 'string' && value.trim().length > 12) return value.trim();
  }
  return '';
}

const ADDRESS: Record<string, { label: string; tone: Tone }> = {
  valid: { label: 'address confirmed', tone: 'positive' },
  probable: { label: 'domain takes any address', tone: 'caution' },
  unverified: { label: 'address not probed', tone: 'neutral' },
};

/** When mail may go out, in words: "between 9:00 and 17:00 Asia/Kolkata, weekdays". */
export function windowText(window: Review['window']): string {
  const zone = window.timezone ? ` ${window.timezone}` : '';
  const days = window.weekends ? '' : ', weekdays only';
  if (window.start_hour === window.end_hour) return `at any hour${days}`;
  const hour = (h: number) => `${String(h).padStart(2, '0')}:00`;
  return `between ${hour(window.start_hour)} and ${hour(window.end_hour)}${zone}${days}`;
}

/** The follow-ups as days after the first email: delays are per step, the reader wants totals. */
export function followUpDays(steps: { delay_days: number }[]): number[] {
  let day = 0;
  return steps.slice(1).map((step) => (day += step.delay_days));
}

function joinWords(parts: string[]): string {
  if (parts.length <= 1) return parts.join('');
  return `${parts.slice(0, -1).join(', ')} and ${parts[parts.length - 1]}`;
}

export function SendReviewPanel({
  workspaceId,
  campaignId,
  held,
  onDone,
}: {
  workspaceId: string;
  campaignId: string;
  /** How many the campaign says are held; a change (another run) refetches the list. */
  held: number;
  onDone: () => Promise<unknown>;
}) {
  const toast = useToast();
  const review = useQuery(
    () => api.sendReview(workspaceId, campaignId),
    [workspaceId, campaignId, held],
  );
  // Kept across a reload: twenty decisions lost to a refresh is how a person gives up and
  // presses "approve the rest" without reading.
  const [saved, setSaved] = usePersistentState<Record<string, Decision>>(
    `okom.sendReview.${campaignId}`,
    {},
  );
  const [open, setOpen] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const people = useMemo(() => review.data?.people ?? [], [review.data]);
  // Decisions about people no longer on the list (sent, declined, a different run) are
  // ignored rather than carried into the request.
  const decisions = useMemo(() => {
    const out: Record<string, Decision> = {};
    for (const person of people) if (saved[person.id]) out[person.id] = saved[person.id];
    return out;
  }, [people, saved]);

  const approved = people.filter((p) => decisions[p.id] === 'approve').map((p) => p.id);
  const declined = people.filter((p) => decisions[p.id] === 'decline').map((p) => p.id);
  const left = people.length - approved.length - declined.length;

  // A change of answer takes the person back out of "confirm", so the confirmation always
  // describes the answers on screen.
  useEffect(() => setConfirming(false), [approved.length, declined.length]);

  // "Yes" appears exactly where "Email N people" just was, so a double click would send
  // without the confirmation ever being read. It arms a moment after it appears.
  const [armed, setArmed] = useState(false);
  useEffect(() => {
    setArmed(false);
    if (!confirming) return;
    const timer = window.setTimeout(() => setArmed(true), 600);
    return () => window.clearTimeout(timer);
  }, [confirming]);

  function decide(id: string, decision: Decision) {
    const next = { ...decisions };
    if (next[id] === decision) delete next[id];
    else next[id] = decision;
    setSaved(next);
  }

  function approveTheRest() {
    const next = { ...decisions };
    for (const person of people) if (!next[person.id]) next[person.id] = 'approve';
    setSaved(next);
  }

  async function submit() {
    setBusy(true);
    setError(null);
    try {
      const result = await api.decideSending(workspaceId, campaignId, {
        approve: approved,
        decline: declined,
      });
      setSaved({});
      setConfirming(false);
      toast.success(
        result.released > 0
          ? `Sending started to ${plural(result.released, 'person', 'people')}`
          : `${plural(result.declined, 'person', 'people')} declined. Nobody was emailed`,
      );
      await onDone();
    } catch (err) {
      setError(errorMessage(err, 'Could not save your answers'));
    } finally {
      setBusy(false);
    }
  }

  if (review.initial) return <Skeleton className="h-64 w-full rounded-3xl" />;
  if (review.error || !review.data) {
    return (
      <ErrorNote onRetry={() => void review.refetch()}>
        {review.error ?? 'Could not load the people waiting to be emailed'}
      </ErrorNote>
    );
  }
  if (people.length === 0) return null;

  // Renamed on the way out: a local `window` would shadow the browser's for the whole
  // component, including the arming timer above.
  const { mailbox, window: sendWindow } = review.data;
  const steps = review.data.steps[people[0].node_id] ?? Object.values(review.data.steps)[0] ?? [];
  const days = followUpDays(steps);
  const needsMailbox = approved.length > 0 && !mailbox;
  const ready = left === 0 && !needsMailbox && people.length > 0;
  const stage = left > 0 ? 2 : 3;

  return (
    <section
      id={SEND_REVIEW_ID}
      aria-labelledby={`${SEND_REVIEW_ID}-title`}
      className="scroll-mt-4 overflow-hidden rounded-3xl border-[1.5px] border-ink bg-surface"
    >
      <div className="bg-peri px-5 py-4 sm:px-6">
        <div className="flex items-center gap-2 font-mono text-2xs uppercase tracking-[0.14em] text-ink">
          <UserCheck size={13} /> Waiting for you · nothing has been sent
        </div>
        <h2
          id={`${SEND_REVIEW_ID}-title`}
          tabIndex={-1}
          className="mt-2 font-display text-2xl font-medium leading-tight tracking-[-0.02em] text-ink outline-none"
        >
          We found {plural(people.length, 'person', 'people')} who could use this.
        </h2>
        <p className="mt-1 max-w-2xl text-sm text-ink/70">
          Read what each one would get, then approve or decline them one by one. Nobody is
          emailed until you do, and only the people you approve.
        </p>
      </div>

      <ol className="grid gap-px border-b border-line bg-line sm:grid-cols-3">
        <NextStep ordinal={1} title="Read" current={false}>
          Open a person to see the first email we would send them.
        </NextStep>
        <NextStep ordinal={2} title="Decide" current={stage === 2}>
          {left > 0
            ? `Approve or decline everyone. ${plural(left, 'person is', 'people are')} left.`
            : 'Everyone has an answer.'}
        </NextStep>
        <NextStep ordinal={3} title="Send" current={stage === 3}>
          {mailbox ? (
            <>
              {steps.length > 1 ? 'Email 1' : 'The email'} goes out from {mailbox.email}{' '}
              {windowText(sendWindow)}.
              {days.length > 0 &&
                ` Follow-ups on ${joinWords(days.map((d) => `day ${d}`))}, only to people who have not replied.`}
            </>
          ) : (
            <>
              Nothing can go out without a mailbox.{' '}
              <Link
                to={`/w/${workspaceId}/settings?tab=mailboxes`}
                className="underline underline-offset-2 hover:text-ink"
              >
                Connect one in Settings
              </Link>
              .
            </>
          )}
        </NextStep>
      </ol>

      <ul className="max-h-[24rem] overflow-auto" aria-label="People waiting to be emailed">
        {people.map((person) => (
          <PersonRow
            key={person.id}
            workspaceId={workspaceId}
            campaignId={campaignId}
            person={person}
            decision={decisions[person.id]}
            open={open === person.id}
            onToggle={() => setOpen((current) => (current === person.id ? null : person.id))}
            onDecide={(decision) => decide(person.id, decision)}
          />
        ))}
      </ul>

      {error && (
        <div className="border-t border-line px-5 py-3 sm:px-6">
          <ErrorNote>{error}</ErrorNote>
        </div>
      )}

      <footer className="flex flex-wrap items-center justify-between gap-3 border-t border-line bg-surface-sunken px-5 py-3 sm:px-6">
        <p className="font-mono text-2xs uppercase tracking-wider text-ink-muted" aria-live="polite">
          {num(approved.length)} approved · {num(declined.length)} declined · {num(left)} left
        </p>

        {confirming ? (
          <div className="flex flex-wrap items-center justify-end gap-2">
            <span className="text-xs text-ink-muted">
              {approved.length > 0
                ? `This emails ${plural(approved.length, 'person', 'people')} from ${mailbox?.email}${
                    declined.length ? ` and drops ${num(declined.length)}` : ''
                  }. Sent mail cannot be taken back.`
                : `This drops ${plural(declined.length, 'person', 'people')}. Nobody is emailed.`}
            </span>
            <Button size="sm" onClick={() => setConfirming(false)} disabled={busy}>
              Cancel
            </Button>
            <Button
              size="sm"
              variant="primary"
              icon={approved.length > 0 ? <Send size={13} /> : <X size={13} />}
              loading={busy}
              disabled={!armed}
              onClick={() => void submit()}
            >
              {approved.length > 0
                ? `Yes, email ${plural(approved.length, 'person', 'people')}`
                : 'Yes, decline them'}
            </Button>
          </div>
        ) : (
          <div className="flex flex-wrap items-center justify-end gap-2">
            {needsMailbox && (
              <span className="text-xs text-critical">Connect a mailbox before approving anyone.</span>
            )}
            {left > 0 && (
              <Button size="sm" variant="ghost" onClick={approveTheRest}>
                Approve the {num(left)} left
              </Button>
            )}
            <Button
              size="sm"
              variant="primary"
              icon={left > 0 ? undefined : approved.length > 0 ? <Send size={13} /> : <X size={13} />}
              disabled={!ready}
              onClick={() => setConfirming(true)}
            >
              {left > 0
                ? `Answer for ${num(left)} more`
                : approved.length > 0
                  ? `Email ${plural(approved.length, 'person', 'people')}`
                  : `Decline ${plural(declined.length, 'person', 'people')}`}
            </Button>
          </div>
        )}
      </footer>
    </section>
  );
}

function NextStep({
  ordinal,
  title,
  current,
  children,
}: {
  ordinal: number;
  title: string;
  current: boolean;
  children: React.ReactNode;
}) {
  return (
    <li className={cx('bg-surface px-5 py-3 sm:px-6', current && 'bg-surface-sunken')}>
      <div className="flex items-center gap-2 font-mono text-2xs uppercase tracking-[0.14em] text-ink-subtle">
        /{String(ordinal).padStart(2, '0')}
        <span className={cx(current ? 'text-ink' : 'text-ink-muted')}>{title}</span>
        {current && <span className="h-1.5 w-1.5 rounded-full bg-ink" aria-label="you are here" />}
      </div>
      <p className="mt-1 text-xs leading-relaxed text-ink-muted">{children}</p>
    </li>
  );
}

function PersonRow({
  workspaceId,
  campaignId,
  person,
  decision,
  open,
  onToggle,
  onDecide,
}: {
  workspaceId: string;
  campaignId: string;
  person: HeldPerson;
  decision?: Decision;
  open: boolean;
  onToggle: () => void;
  onDecide: (decision: Decision) => void;
}) {
  const who = describePerson(person);
  const address = ADDRESS[who.status] ?? { label: who.status.replace(/_/g, ' '), tone: 'neutral' };
  const out = decision === 'decline';

  return (
    <li className="border-t border-line first:border-t-0">
      <div className="flex flex-wrap items-start gap-3 px-5 py-3 sm:flex-nowrap sm:px-6">
        <button
          type="button"
          onClick={onToggle}
          aria-expanded={open}
          className={cx('flex min-w-0 flex-1 items-start gap-2 text-left', out && 'opacity-50')}
        >
          <span className="mt-0.5 shrink-0 text-ink-subtle">
            {open ? <ChevronDown size={15} /> : <ChevronRight size={15} />}
          </span>
          <span className="min-w-0">
            <span className="flex flex-wrap items-baseline gap-x-2">
              <span className="font-medium text-ink">{who.name}</span>
              {who.role && <span className="text-xs text-ink-muted">{who.role}</span>}
              {who.company && <span className="text-xs text-ink-subtle">at {who.company}</span>}
            </span>
            <span className="mt-0.5 flex flex-wrap items-center gap-2 text-xs text-ink-muted">
              <span className={cx('font-mono', out && 'line-through')}>{who.email}</span>
              <Badge tone={address.tone}>{address.label}</Badge>
            </span>
            {who.why && (
              <span className="mt-1 line-clamp-2 block text-xs text-ink-subtle">{who.why}</span>
            )}
            {person.current_step > 0 && (
              <span className="mt-1 block text-xs text-caution">
                Stopped after email {person.current_step}
                {person.stopped_reason ? ` (${person.stopped_reason.toLowerCase()})` : ''}.
                Approving picks up at email {person.current_step + 1}.
              </span>
            )}
          </span>
        </button>

        <div className="flex shrink-0 gap-1.5" role="group" aria-label={`Your answer for ${who.name}`}>
          <DecisionButton
            label={`Approve ${who.name}`}
            active={decision === 'approve'}
            onClick={() => onDecide('approve')}
          >
            <Check size={13} /> Approve
          </DecisionButton>
          <DecisionButton
            label={`Decline ${who.name}`}
            active={decision === 'decline'}
            onClick={() => onDecide('decline')}
          >
            <X size={13} /> Decline
          </DecisionButton>
        </div>
      </div>

      {open && (
        <DraftPreview
          workspaceId={workspaceId}
          campaignId={campaignId}
          leadId={person.id}
          step={person.current_step + 1}
        />
      )}
    </li>
  );
}

function DecisionButton({
  label,
  active,
  onClick,
  children,
}: {
  label: string;
  active: boolean;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button
      type="button"
      aria-label={label}
      aria-pressed={active}
      onClick={onClick}
      className={cx(
        'inline-flex h-8 items-center gap-1.5 rounded-full border px-3 text-xs font-medium transition-colors',
        active
          ? 'border-ink bg-ink text-canvas'
          : 'border-line bg-surface text-ink-muted hover:border-line-strong hover:text-ink',
      )}
    >
      {children}
    </button>
  );
}

/**
 * The email this person would get, drafted by the same writer the send loop uses.
 *
 * Drafted when opened rather than for the whole list up front: most people are judged on
 * who they are, and a draft for each of two hundred would be two hundred model calls.
 */
function DraftPreview({
  workspaceId,
  campaignId,
  leadId,
  step,
}: {
  workspaceId: string;
  campaignId: string;
  leadId: string;
  step: number;
}) {
  const draft = useQuery<EmailPreview>(
    () => api.previewEmail(workspaceId, campaignId, { leadId, step }),
    [workspaceId, campaignId, leadId, step],
  );

  return (
    <div className="px-5 pb-4 sm:pl-12 sm:pr-6">
      {draft.initial || (draft.loading && !draft.data) ? (
        <div className="flex items-center gap-2 text-xs text-ink-subtle">
          <Spinner size={12} /> Writing their email
        </div>
      ) : draft.error || !draft.data ? (
        <ErrorNote onRetry={() => void draft.refetch()}>
          {draft.error ?? 'Could not draft this email'}
        </ErrorNote>
      ) : (
        <article className="rounded-2xl border border-line bg-canvas">
          <div className="border-b border-line px-4 py-2.5">
            <p className="font-mono text-2xs uppercase tracking-wider text-ink-subtle">
              Email {draft.data.step.number} of {draft.data.step.total} · subject
            </p>
            <p className="text-sm text-ink">{draft.data.subject}</p>
          </div>
          <div
            className="px-4 py-3 text-sm text-ink-muted [&_a]:text-ink [&_a]:underline [&_p]:mb-3"
            // Our own writer produced this and the API sanitises it; rendering it is the
            // only way to read what the recipient reads.
            dangerouslySetInnerHTML={{ __html: draft.data.body_html }}
          />
          <p className="border-t border-line px-4 py-2 text-2xs text-ink-subtle">
            A draft. The email that goes out is written again at send time from the same
            brief, so the wording can move; what it says about them will not.
          </p>
        </article>
      )}
    </div>
  );
}

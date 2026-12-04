/**
 * The reply inbox.
 *
 * A reply is the only outcome cold outreach exists to produce, and the product was
 * recording every one of them in `messages` and showing them nowhere. That left the
 * customer answering replies in their own mail client with none of the context the
 * campaign had gathered: which company it was, what was pitched, what the research said.
 *
 * Two panes: the list on the left, the reply plus its lead's full history on the right.
 * On a phone the list becomes the page and selecting a reply pushes the detail over it.
 *
 * The negotiator's work shows up here too. Each reply carries the label it was given, a
 * flag when a person has to answer it, and the agent's draft when there is one to read,
 * edit and send. Nobody has used a tool like this before, so every state is described in
 * a sentence rather than a badge alone, and the first visit opens with a short guide.
 */
import { useEffect, useState } from 'react';
import { Link, useParams, useSearchParams } from 'react-router-dom';
import {
  AlertTriangle,
  ArrowLeft,
  ChevronLeft,
  ChevronRight,
  ExternalLink,
  Inbox as InboxIcon,
  Mail,
  MailOpen,
  Reply,
  Settings as SettingsIcon,
  Sparkles,
  UserCheck,
  X,
} from 'lucide-react';
import { api, type InboxMessage, type Mailbox, type ReplyLabel } from '@/lib/api';
import { usePersistentState, useQuery } from '@/lib/useApi';
import { cellValue, dateTime, humanise, num, relativeTime } from '@/lib/format';
import {
  REPLY_LABELS,
  describeOutcome,
  escalationText,
  labelText,
  labelTone,
  replyState,
} from '@/lib/replies';
import { ReplyDraftPanel } from '@/components/ReplyDraftPanel';
import {
  Badge,
  Button,
  EmptyState,
  ErrorNote,
  PageHeader,
  Select,
  Skeleton,
  cx,
} from '@/components/ui';

const PAGE_SIZE = 50;

export default function InboxPage() {
  const { workspaceId = '' } = useParams();
  const [params, setParams] = useSearchParams();
  const [unreadOnly, setUnreadOnly] = useState(false);
  const [label, setLabel] = useState<ReplyLabel | ''>('');
  const [page, setPage] = useState(0);
  const [guideDismissed, setGuideDismissed] = usePersistentState('okom.inbox.guide.v1', false);

  const selectedId = params.get('m');
  // Deep-linked from the dashboard's "blocked on you" list.
  const needsHuman = params.get('needs_human') === '1';

  // A filter change restarts at the first page; page 4 of "interested" is not page 4 of
  // everything.
  useEffect(() => setPage(0), [unreadOnly, label, needsHuman]);

  const inbox = useQuery(
    () =>
      api.inbox(workspaceId, {
        unreadOnly,
        label,
        needsHuman,
        limit: PAGE_SIZE,
        offset: page * PAGE_SIZE,
      }),
    [workspaceId, unreadOnly, label, needsHuman, page],
  );
  // Whether replies can arrive at all. Without a readable mailbox the empty inbox is a
  // setup problem, not a waiting problem, and the two need different words.
  const mailboxes = useQuery(() => api.listMailboxes(workspaceId).catch(() => []), [workspaceId]);
  const reading = readingStatus(mailboxes.data ?? []);

  const messages = inbox.data?.messages ?? [];
  const selected = messages.find((message) => message.id === selectedId) ?? null;

  function keep(next: Record<string, string>) {
    const merged = new URLSearchParams();
    if (needsHuman) merged.set('needs_human', '1');
    for (const [key, value] of Object.entries(next)) merged.set(key, value);
    setParams(merged);
  }

  async function select(message: InboxMessage) {
    keep({ m: message.id });
    if (!message.read) {
      // Optimistic: the read state is cosmetic, and waiting for a round trip to un-bold a
      // row makes the click feel like it did not land.
      inbox.setData((current) =>
        current
          ? {
              ...current,
              messages: current.messages.map((item) =>
                item.id === message.id ? { ...item, read: true } : item,
              ),
            }
          : current,
      );
      await api.markInboxRead(workspaceId, message.id).catch(() => undefined);
    }
  }

  const unreadCount = messages.filter((message) => !message.read).length;
  const waitingCount = messages.filter(
    (message) => message.draft_id || (message.reply_escalation && !message.reply_status),
  ).length;

  return (
    <div className="flex h-full flex-col">
      <div className="border-b border-line px-4 py-4 sm:px-6">
        <PageHeader
          title="Inbox"
          description="Every reply, labeled by the agent, with a drafted answer when there is one to send."
          actions={
            <div className="flex items-center gap-2">
              <Select
                value={label}
                onChange={(value) => setLabel(value as ReplyLabel | '')}
                aria-label="Filter by label"
                options={[
                  { value: '', label: 'All labels' },
                  ...REPLY_LABELS.map((item) => ({ value: item, label: labelText(item) })),
                ]}
              />
              <Button
                onClick={() => (needsHuman ? setParams({}) : keep({ needs_human: '1' }))}
                icon={<UserCheck size={15} />}
              >
                {needsHuman ? 'Show all' : 'Needs you'}
              </Button>
              <Button
                onClick={() => setUnreadOnly(!unreadOnly)}
                icon={unreadOnly ? <MailOpen size={15} /> : <Mail size={15} />}
              >
                {unreadOnly ? 'Show all' : 'Unread only'}
              </Button>
            </div>
          }
          meta={
            <>
              {inbox.data && <span>{num(inbox.data.total)} replies</span>}
              {unreadCount > 0 && <span>{num(unreadCount)} unread</span>}
              {waitingCount > 0 && <span>{num(waitingCount)} waiting for you</span>}
              {reading.text && (
                <span className={reading.tone === 'critical' ? 'text-critical' : undefined}>
                  {reading.text}
                </span>
              )}
            </>
          }
        />
      </div>

      {!guideDismissed && (
        <div className="border-b border-line px-4 py-3 sm:px-6">
          <ReplyGuide workspaceId={workspaceId} onDismiss={() => setGuideDismissed(true)} />
        </div>
      )}

      {inbox.error && (
        <div className="p-4 sm:p-6">
          <ErrorNote onRetry={() => void inbox.refetch()}>{inbox.error}</ErrorNote>
        </div>
      )}

      <div className="flex min-h-0 flex-1">
        {/* List */}
        <div
          className={cx(
            'w-full shrink-0 overflow-auto border-r border-line md:w-[380px]',
            selected && 'hidden md:block',
          )}
        >
          {inbox.initial ? (
            <div className="space-y-2 p-3">
              {Array.from({ length: 6 }).map((_, index) => (
                <Skeleton key={index} className="h-16 rounded-lg" />
              ))}
            </div>
          ) : messages.length === 0 ? (
            <div className="p-4">
              <InboxEmpty
                workspaceId={workspaceId}
                needsHuman={needsHuman}
                unreadOnly={unreadOnly}
                label={label}
                reading={reading}
              />
            </div>
          ) : (
            <ul>
              {messages.map((message) => {
                const state = replyState(message);
                return (
                  <li key={message.id}>
                    <button
                      onClick={() => void select(message)}
                      className={cx(
                        'flex w-full flex-col gap-1 border-b border-line px-4 py-3 text-left transition-colors hover:bg-surface-hover',
                        message.id === selectedId && 'bg-surface-hover',
                      )}
                    >
                      <div className="flex items-center gap-2">
                        {!message.read && (
                          <span
                            className="h-1.5 w-1.5 shrink-0 rounded-full bg-peri"
                            aria-label="Unread"
                          />
                        )}
                        <span
                          className={cx(
                            'min-w-0 flex-1 truncate text-sm',
                            message.read ? 'text-ink-muted' : 'font-medium text-ink',
                          )}
                        >
                          {message.lead_key || message.from_email}
                        </span>
                        <span className="shrink-0 text-2xs text-ink-subtle">
                          {relativeTime(message.created_at)}
                        </span>
                      </div>
                      <div className="truncate text-xs text-ink-muted">{message.subject}</div>
                      <div className="flex items-center gap-2">
                        <span className="min-w-0 flex-1 truncate text-2xs text-ink-subtle">
                          {message.campaign_name}
                        </span>
                        {message.reply_label && (
                          <Badge tone={labelTone(message.reply_label)}>
                            {labelText(message.reply_label)}
                          </Badge>
                        )}
                        {state && <Badge tone={state.tone}>{state.text}</Badge>}
                      </div>
                    </button>
                  </li>
                );
              })}
            </ul>
          )}

          {/* Paging. The header reports the server's total; without this the 51st reply
              was counted and unreachable. */}
          {(inbox.data?.total ?? 0) > PAGE_SIZE && (
            <div className="flex items-center justify-between gap-3 px-4 py-3 text-xs text-ink-muted">
              <span>
                {num(page * PAGE_SIZE + 1)}–{num(Math.min((page + 1) * PAGE_SIZE, inbox.data?.total ?? 0))}{' '}
                of {num(inbox.data?.total ?? 0)}
              </span>
              <div className="flex items-center gap-1">
                <Button
                  size="sm"
                  icon={<ChevronLeft size={14} />}
                  disabled={page === 0 || inbox.loading}
                  onClick={() => setPage(page - 1)}
                >
                  Previous
                </Button>
                <Button
                  size="sm"
                  disabled={(page + 1) * PAGE_SIZE >= (inbox.data?.total ?? 0) || inbox.loading}
                  onClick={() => setPage(page + 1)}
                >
                  Next <ChevronRight size={14} />
                </Button>
              </div>
            </div>
          )}
        </div>

        {/* Detail */}
        <div className={cx('min-w-0 flex-1 overflow-auto', !selected && 'hidden md:block')}>
          {selected ? (
            <ReplyDetail
              key={selected.id}
              message={selected}
              workspaceId={workspaceId}
              onBack={() => (needsHuman ? setParams({ needs_human: '1' }) : setParams({}))}
              onChanged={() => inbox.refetch()}
            />
          ) : (
            <div className="flex h-full items-center justify-center p-6 text-center">
              <div>
                <InboxIcon size={24} className="mx-auto mb-3 text-ink-subtle" />
                <p className="text-sm text-ink-muted">Select a reply to read it</p>
              </div>
            </div>
          )}
        </div>
      </div>
    </div>
  );
}

type ReadingStatus = { text: string; tone: 'neutral' | 'critical'; readable: boolean };

/** One line on whether replies can reach this inbox, from the mailbox list. */
function readingStatus(mailboxes: Mailbox[]): ReadingStatus {
  const readable = mailboxes.filter((mailbox) => mailbox.imap_host && mailbox.status === 'active');
  if (mailboxes.length === 0) return { text: '', tone: 'neutral', readable: false };
  if (readable.length === 0) {
    return { text: 'No mailbox can be read for replies', tone: 'critical', readable: false };
  }
  const broken = readable.find((mailbox) => mailbox.imap_last_error);
  if (broken) return { text: `Cannot read ${broken.email}`, tone: 'critical', readable: true };
  const latest = readable
    .map((mailbox) => mailbox.imap_synced_at)
    .filter((value): value is string => Boolean(value))
    .sort()
    .pop();
  return {
    text: latest ? `Mailbox checked ${relativeTime(latest)}` : 'Mailbox check due within 2 minutes',
    tone: 'neutral',
    readable: true,
  };
}

/**
 * The first-visit guide. Three sentences and a legend, dismissed once per browser. It
 * exists because "the agent answers your replies" is a new idea, and the badges alone
 * do not say who does what next.
 */
function ReplyGuide({ workspaceId, onDismiss }: { workspaceId: string; onDismiss: () => void }) {
  return (
    <div className="card relative p-4">
      <button
        className="btn-ghost absolute right-2 top-2 h-7 w-7 px-0"
        aria-label="Dismiss guide"
        onClick={onDismiss}
      >
        <X size={14} />
      </button>
      <div className="flex items-start gap-3">
        <Sparkles size={16} className="mt-0.5 shrink-0 text-ink" />
        <div className="min-w-0 space-y-2">
          <div className="text-sm font-medium text-ink">How replies are handled</div>
          <ol className="list-decimal space-y-1 pl-4 text-xs leading-relaxed text-ink-muted">
            <li>
              Your connected mailbox is checked every 2 minutes. Only replies to emails a
              campaign sent land here; the rest of your mail is left alone.
            </li>
            <li>
              Each reply gets 1 of 7 labels. Unsubscribes and bounces are added to your
              suppression list on the spot, and any real reply stops the follow-up sequence.
            </li>
            <li>
              For interested, objection and not-now replies the agent drafts an answer with 2
              to 3 meeting times. The draft waits here for you to read and send, unless you
              switched on auto-send for that label in{' '}
              <Link to={`/w/${workspaceId}/settings?tab=sending`} className="text-ink underline underline-offset-2">
                Settings
              </Link>
              .
            </li>
          </ol>
          <div className="flex flex-wrap items-center gap-1.5 pt-1">
            {REPLY_LABELS.map((item) => (
              <Badge key={item} tone={labelTone(item)}>
                {labelText(item)}
              </Badge>
            ))}
            <Badge tone="caution">Needs you</Badge>
            <span className="text-2xs text-ink-subtle">
              means the agent stepped back: legal, refund or anger mentions, or a budget cap.
            </span>
          </div>
        </div>
      </div>
    </div>
  );
}

function InboxEmpty({
  workspaceId,
  needsHuman,
  unreadOnly,
  label,
  reading,
}: {
  workspaceId: string;
  needsHuman: boolean;
  unreadOnly: boolean;
  label: ReplyLabel | '';
  reading: ReadingStatus;
}) {
  if (needsHuman) {
    return (
      <EmptyState
        icon={<UserCheck size={18} />}
        title="Nothing waiting for you"
        description="Every drafted reply has been read and every flagged reply answered."
      />
    );
  }
  if (unreadOnly) {
    return <EmptyState icon={<MailOpen size={18} />} title="Nothing unread" description="Every reply has been read." />;
  }
  if (label) {
    return (
      <EmptyState
        icon={<InboxIcon size={18} />}
        title={`No replies labeled ${labelText(label).toLowerCase()}`}
        description="Try another label, or show all labels."
      />
    );
  }
  if (!reading.readable) {
    return (
      <EmptyState
        icon={<SettingsIcon size={18} />}
        title="Connect a mailbox to receive replies"
        description="Replies are read from your own mailbox. Connect one with the Google or Microsoft preset and it is checked every 2 minutes."
        action={
          <Link to={`/w/${workspaceId}/settings?tab=mailboxes`} className="btn-primary h-9 px-3.5">
            Open mailbox settings
          </Link>
        }
      />
    );
  }
  return (
    <EmptyState
      icon={<InboxIcon size={18} />}
      title="No replies yet"
      description="Replies land here within 2 minutes of arriving in your mailbox, matched to the lead and campaign they came from, and labeled within a minute after that."
    />
  );
}

function ReplyDetail({
  message,
  workspaceId,
  onBack,
  onChanged,
}: {
  message: InboxMessage;
  workspaceId: string;
  onBack: () => void;
  onChanged: () => Promise<unknown>;
}) {
  // The research the campaign gathered about this lead. It is what turns a one-line reply
  // into something you can answer properly without opening three other tabs.
  const facts = Object.entries(message.lead_data).filter(
    ([key, value]) => value && !['page_text', 'snippet'].includes(key),
  );

  const drafts = useQuery(
    () =>
      message.draft_id
        ? api.listReplyDrafts(workspaceId, message.campaign_id ?? undefined)
        : Promise.resolve([]),
    [workspaceId, message.draft_id, message.campaign_id],
  );
  const draft = (drafts.data ?? []).find((item) => item.id === message.draft_id) ?? null;

  const thread = useQuery(() => api.inboxThread(workspaceId, message.id), [workspaceId, message.id]);
  const earlier = (thread.data ?? []).filter((item) => item.id !== message.id);

  const state = replyState(message);
  const escalation = escalationText(message.reply_escalation);
  const stepped_back = Boolean(escalation) && !message.reply_status;

  return (
    <div className="mx-auto max-w-3xl space-y-5 p-4 sm:p-6">
      <button className="btn-ghost h-8 px-2 md:hidden" onClick={onBack}>
        <ArrowLeft size={15} /> Back
      </button>

      <header className="space-y-2">
        <h1 className="text-lg font-semibold tracking-tight text-ink">{message.subject}</h1>
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-xs text-ink-muted">
          <span className="font-medium text-ink">{message.from_email}</span>
          <span>·</span>
          <span>{dateTime(message.created_at)}</span>
          {message.lead_stage && <Badge status={message.lead_stage} />}
          <Badge tone={labelTone(message.reply_label)}>{labelText(message.reply_label)}</Badge>
          {state && <Badge tone={state.tone}>{state.text}</Badge>}
        </div>
        {message.campaign_id && (
          <Link
            to={`/w/${workspaceId}/campaigns/${message.campaign_id}`}
            className="inline-flex items-center gap-1.5 text-xs text-ink underline underline-offset-2"
          >
            {message.campaign_name} <ExternalLink size={12} />
          </Link>
        )}
      </header>

      {/* The state in words. A badge says what; this says what happens next and who does it. */}
      <div
        className="flex items-start gap-3 rounded-xl border px-4 py-3 text-sm"
        style={
          stepped_back
            ? { borderColor: 'var(--caution-soft)', background: 'var(--caution-soft)' }
            : { borderColor: 'var(--line)', background: 'var(--surface)' }
        }
      >
        {stepped_back ? (
          <AlertTriangle size={16} className="mt-0.5 shrink-0" style={{ color: 'var(--caution)' }} />
        ) : (
          <Sparkles size={16} className="mt-0.5 shrink-0 text-ink" />
        )}
        <div className="min-w-0">
          <div className="font-medium text-ink">
            {stepped_back ? 'The agent stepped back' : 'What the agent did'}
          </div>
          <p className="text-xs leading-relaxed text-ink-muted">{describeOutcome(message)}</p>
        </div>
      </div>

      <article className="card whitespace-pre-wrap px-5 py-4 text-sm leading-relaxed text-ink">
        {/*
          Rendered as text, never as HTML. This is mail from a stranger; injecting it into
          the page would hand an attacker script execution inside an authenticated session.
        */}
        {stripHtml(message.body_html)}
      </article>

      {draft && (
        <ReplyDraftPanel workspaceId={workspaceId} draft={draft} onResolved={onChanged} />
      )}

      <a
        href={`mailto:${message.from_email}?subject=${encodeURIComponent(
          message.subject.startsWith('Re:') ? message.subject : `Re: ${message.subject}`,
        )}`}
        className="btn-ghost h-9 px-3.5"
      >
        <Reply size={15} /> Reply in your mail client instead
      </a>

      {earlier.length > 0 && (
        <section>
          <h2 className="mb-2 text-sm font-semibold text-ink">The thread so far</h2>
          <ol className="space-y-2">
            {earlier.map((item) => (
              <li key={item.id} className="card px-4 py-3">
                <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-2xs text-ink-subtle">
                  <span className="font-medium text-ink">
                    {item.direction === 'inbound' ? item.from_email : `To ${item.to_email}`}
                  </span>
                  <span>·</span>
                  <span>{dateTime(item.sent_at || item.created_at)}</span>
                  {item.direction === 'outbound' && item.status !== 'sent' && (
                    <Badge status={item.status} />
                  )}
                </div>
                <div className="mt-1 text-xs text-ink-muted">{item.subject}</div>
                <p className="mt-2 whitespace-pre-wrap text-xs leading-relaxed text-ink">
                  {stripHtml(item.body_html).slice(0, 1200)}
                </p>
              </li>
            ))}
          </ol>
        </section>
      )}

      {facts.length > 0 && (
        <section>
          <h2 className="mb-2 text-sm font-semibold text-ink">What we know about this lead</h2>
          <dl className="card grid gap-x-6 gap-y-3 p-4 sm:grid-cols-2">
            {facts.map(([key, value]) => (
              <div key={key} className="min-w-0">
                <dt className="font-mono text-2xs uppercase tracking-widest text-ink-subtle">
                  {humanise(key)}
                </dt>
                <dd className="mt-0.5 break-words text-xs text-ink">
                  {cellValue(value).slice(0, 400)}
                </dd>
              </div>
            ))}
          </dl>
        </section>
      )}
    </div>
  );
}

/**
 * HTML to readable text.
 *
 * Uses DOMParser rather than a regex so entities decode and tags nest correctly, and reads
 * `textContent` from the parsed document. The markup is never attached to this page, so
 * nothing in it can run.
 */
function stripHtml(html: string): string {
  if (!html) return '';
  if (!html.includes('<')) return html;
  const parsed = new DOMParser().parseFromString(html, 'text/html');
  return (parsed.body.textContent || '').replace(/\n{3,}/g, '\n\n').trim();
}

/**
 * Everything about one lead.
 *
 * The engine already recorded all of this — `lead_events` for what each node did, and
 * `messages` for every email out and in — and none of it was reachable from the UI. When a
 * customer asks "why did this company get an email?", the answer is this panel: what
 * discovered it, what the research found, what the filter decided, and what was sent.
 */
import { ExternalLink, Mail, MailOpen, Reply, Sparkles, TriangleAlert } from 'lucide-react';
import { api, type TimelineItem } from '@/lib/api';
import { useQuery } from '@/lib/useApi';
import { cellValue, dateTime, humanise, relativeTime } from '@/lib/format';
import { Badge, Drawer, ErrorNote, Skeleton, SkeletonText, cx } from '@/components/ui';

export function LeadDrawer({
  workspaceId,
  campaignId,
  leadId,
  onClose,
}: {
  workspaceId: string;
  campaignId: string;
  leadId: string;
  onClose: () => void;
}) {
  const detail = useQuery(
    () => api.getLead(workspaceId, campaignId, leadId),
    [workspaceId, campaignId, leadId],
  );

  const lead = detail.data?.lead;
  const facts = Object.entries(lead?.data ?? {}).filter(([, value]) => cellValue(value));

  return (
    <Drawer
      title={lead?.external_key ?? 'Lead'}
      subtitle={lead?.email || undefined}
      onClose={onClose}
      width="w-full sm:w-[560px]"
    >
      {detail.error && <ErrorNote onRetry={() => void detail.refetch()}>{detail.error}</ErrorNote>}

      {detail.initial ? (
        <div className="space-y-5">
          <Skeleton className="h-6 w-24" />
          <SkeletonText lines={6} />
        </div>
      ) : (
        lead && (
          <div className="space-y-6">
            <div className="flex flex-wrap items-center gap-2">
              <Badge status={lead.stage} />
              {lead.score !== null && (
                <span className="text-xs text-ink-muted">Score {lead.score}</span>
              )}
              <span className="text-xs text-ink-subtle">
                Found {relativeTime(lead.created_at)}
              </span>
              {isUrl(lead.external_key) && (
                <a
                  href={normaliseUrl(lead.external_key)}
                  target="_blank"
                  rel="noreferrer noopener"
                  className="inline-flex items-center gap-1 text-xs text-ink underline underline-offset-2"
                >
                  Visit <ExternalLink size={11} />
                </a>
              )}
            </div>

            {facts.length > 0 && (
              <section>
                <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-ink-subtle">
                  What we found
                </h3>
                <dl className="space-y-3 rounded-lg border border-line bg-surface-sunken p-3.5">
                  {facts.map(([key, value]) => (
                    <div key={key} className="min-w-0">
                      <dt className="text-2xs uppercase tracking-wide text-ink-subtle">
                        {humanise(key)}
                      </dt>
                      <dd className="mt-0.5 whitespace-pre-wrap break-words text-xs leading-relaxed text-ink">
                        {cellValue(value).slice(0, 1500)}
                      </dd>
                    </div>
                  ))}
                </dl>
              </section>
            )}

            <section>
              <h3 className="mb-3 text-xs font-semibold uppercase tracking-wide text-ink-subtle">
                History
              </h3>
              {detail.data?.timeline.length === 0 ? (
                <p className="text-xs text-ink-subtle">
                  Nothing has happened to this lead yet beyond being discovered.
                </p>
              ) : (
                <ol className="space-y-0">
                  {detail.data?.timeline.map((item, index) => (
                    <TimelineRow
                      key={`${item.at}-${index}`}
                      item={item}
                      last={index === (detail.data?.timeline.length ?? 0) - 1}
                    />
                  ))}
                </ol>
              )}
            </section>
          </div>
        )
      )}
    </Drawer>
  );
}

function TimelineRow({ item, last }: { item: TimelineItem; last: boolean }) {
  const message = item.kind === 'message';
  const inbound = item.direction === 'inbound';
  const failed = item.status === 'failed' || item.status === 'bounced';

  const tone = failed ? 'critical' : inbound ? 'positive' : message ? 'info' : 'neutral';
  const colour = {
    critical: 'var(--critical)',
    positive: 'var(--positive)',
    info: 'var(--info)',
    neutral: 'var(--ink-subtle)',
  }[tone];

  return (
    <li className="relative flex gap-3 pb-4">
      {/* The spine, drawn per row rather than as a container border, so the last item
          does not trail a line into empty space. */}
      {!last && <span className="absolute left-[11px] top-6 bottom-0 w-px bg-line" />}

      <span
        className="relative z-10 mt-0.5 flex h-[22px] w-[22px] shrink-0 items-center justify-center rounded-full border border-line bg-surface"
        style={{ color: colour }}
      >
        {failed ? (
          <TriangleAlert size={11} />
        ) : inbound ? (
          <Reply size={11} />
        ) : message ? (
          item.opened_at ? <MailOpen size={11} /> : <Mail size={11} />
        ) : (
          <Sparkles size={11} />
        )}
      </span>

      <div className="min-w-0 flex-1">
        <div className="flex items-baseline justify-between gap-2">
          <span className="text-xs font-medium text-ink">
            {message
              ? inbound
                ? 'Replied'
                : `Email ${item.step_number ? `step ${item.step_number}` : ''} ${item.status ?? ''}`.trim()
              : humanise(item.type)}
          </span>
          <span className="shrink-0 text-2xs text-ink-subtle" title={dateTime(item.at)}>
            {relativeTime(item.at)}
          </span>
        </div>

        {message && item.subject && (
          <p className="mt-0.5 truncate text-xs text-ink-muted">{item.subject}</p>
        )}

        {message && item.error && <p className="mt-0.5 text-xs text-critical">{item.error}</p>}

        {message && (item.opened_at || item.replied_at) && (
          <div className="mt-1 flex gap-3 text-2xs text-ink-subtle">
            {item.opened_at && <span>Opened {relativeTime(item.opened_at)}</span>}
            {item.replied_at && <span>Replied {relativeTime(item.replied_at)}</span>}
          </div>
        )}

        {!message && item.node_id && (
          <p className={cx('mt-0.5 font-mono text-2xs text-ink-subtle')}>{item.node_id}</p>
        )}

        {!message && hasPayload(item) && (
          <pre className="mt-1.5 max-h-24 overflow-auto rounded bg-surface-sunken p-2 font-mono text-2xs text-ink-muted">
            {JSON.stringify(item.payload, null, 2)}
          </pre>
        )}
      </div>
    </li>
  );
}

function hasPayload(item: TimelineItem): boolean {
  return Boolean(item.payload && Object.keys(item.payload).length > 0);
}

function isUrl(value: string): boolean {
  return /^(https?:\/\/|www\.)|\.[a-z]{2,}$/i.test(value) && !value.includes('@');
}

function normaliseUrl(value: string): string {
  return /^https?:\/\//i.test(value) ? value : `https://${value}`;
}

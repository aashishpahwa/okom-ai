/**
 * Did this campaign work?
 *
 * The funnel is the centrepiece, because the interesting number in cold outreach is never
 * the total — it is where the drop happened. 400 discovered, 380 researched, 90 approved
 * says the filter is too tight; 400 discovered, 400 approved, 12 contacted says the
 * mailboxes are the bottleneck. Both are invisible in a single "leads" count.
 *
 * Rates are shown against messages delivered rather than queued, and every rate carries
 * its denominator: "12% reply" from a sample of 17 is not a result, and a metric that
 * hides its sample size invites the customer to act on noise.
 */
import { AlertTriangle, MailCheck, MailOpen, Send, TrendingDown } from 'lucide-react';
import { api } from '@/lib/api';
import { useQuery, usePoll } from '@/lib/useApi';
import { humanise, num, pct, relativeTime } from '@/lib/format';
import {
  Card,
  EmptyState,
  ErrorNote,
  Meter,
  Skeleton,
  Sparkbars,
  StatTile,
  cx,
} from '@/components/ui';

const LIVE_POLL_MS = 10_000;

// Below this many delivered emails, a percentage is noise rather than a signal.
const SIGNIFICANCE_FLOOR = 25;

export function CampaignAnalytics({
  workspaceId,
  campaignId,
  live,
}: {
  workspaceId: string;
  campaignId: string;
  live: boolean;
}) {
  const stats = useQuery(
    () => api.campaignStats(workspaceId, campaignId),
    [workspaceId, campaignId],
  );
  usePoll(() => void stats.refetch(), LIVE_POLL_MS, live);

  if (stats.initial) {
    return (
      <div className="space-y-4">
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          {Array.from({ length: 4 }).map((_, index) => (
            <Skeleton key={index} className="h-[104px] rounded-xl" />
          ))}
        </div>
        <Skeleton className="h-64 rounded-xl" />
      </div>
    );
  }

  if (stats.error) {
    return <ErrorNote onRetry={() => void stats.refetch()}>{stats.error}</ErrorNote>;
  }

  const data = stats.data;
  if (!data || data.leads_total === 0) {
    return (
      <EmptyState
        icon={<Send size={18} />}
        title="Nothing to measure yet"
        description="Run the campaign. Funnel, deliverability and reply rates appear here as leads move through it."
      />
    );
  }

  const delivered = data.messages.sent;
  const thin = delivered > 0 && delivered < SIGNIFICANCE_FLOOR;
  const peak = Math.max(1, ...data.funnel.map((step) => step.count));

  return (
    <div className="mx-auto max-w-5xl space-y-6">
      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
        <StatTile
          label="Delivered"
          value={num(delivered)}
          icon={<Send size={14} />}
          tone="brand"
          sub={
            data.messages.pending > 0
              ? `${num(data.messages.pending)} outbound records have pending status`
              : `of ${num(data.messages.total)} recorded outbound attempts`
          }
        />
        <StatTile
          label="Open rate"
          value={pct(data.rates.open)}
          icon={<MailOpen size={14} />}
          tone="info"
          sub={`${num(data.messages.opened)} of ${num(delivered)}`}
        />
        <StatTile
          label="Reply rate"
          value={pct(data.rates.reply)}
          icon={<MailCheck size={14} />}
          tone="positive"
          sub={`${num(data.messages.replied)} of ${num(delivered)}`}
        />
        <StatTile
          label="Bounce rate"
          value={pct(data.rates.bounce)}
          icon={<TrendingDown size={14} />}
          tone={data.rates.bounce > 5 ? 'critical' : 'neutral'}
          sub={`${num(data.messages.bounced)} bounced`}
        />
      </div>

      {thin && (
        <div
          className="flex items-start gap-2 rounded-lg border px-3 py-2 text-xs"
          style={{
            color: 'var(--caution)',
            background: 'var(--caution-soft)',
            borderColor: 'var(--caution-soft)',
          }}
        >
          <AlertTriangle size={14} className="mt-0.5 shrink-0" />
          <span>
            Only {num(delivered)} emails have landed so far. Treat these rates as a hint, not a
            verdict: they move a lot below about {SIGNIFICANCE_FLOOR} sends.
          </span>
        </div>
      )}

      {data.rates.bounce > 5 && (
        <div
          className="flex items-start gap-2 rounded-lg border px-3 py-2 text-xs"
          style={{
            color: 'var(--critical)',
            background: 'var(--critical-soft)',
            borderColor: 'var(--critical-soft)',
          }}
        >
          <AlertTriangle size={14} className="mt-0.5 shrink-0" />
          <span>
            A bounce rate above 5% damages your sending domain's reputation. Pause the campaign
            and check how the contact addresses are being found.
          </span>
        </div>
      )}

      <div className="grid gap-4 lg:grid-cols-5">
        {/* ── Funnel ── */}
        <Card className="p-5 lg:col-span-3">
          <h2 className="text-sm font-semibold text-ink">Funnel</h2>
          <p className="mt-0.5 text-xs text-ink-muted">
            Where leads are now, and where the campaign lost them.
          </p>

          <ol className="mt-5 space-y-3">
            {data.funnel.map((step, index) => {
              const previous = data.funnel[index - 1];
              const dropped = previous ? previous.count - step.count : 0;
              return (
                <li key={step.stage}>
                  <div className="flex items-baseline justify-between gap-3 text-xs">
                    <span className="text-ink-muted">{humanise(step.stage)}</span>
                    <span className="flex items-center gap-2">
                      {dropped > 0 && (
                        <span className="text-2xs text-ink-subtle">−{num(dropped)}</span>
                      )}
                      <span className="font-medium text-ink">{num(step.count)}</span>
                    </span>
                  </div>
                  <Meter
                    className="mt-1.5"
                    value={step.count}
                    max={peak}
                    tone={
                      step.stage === 'rejected'
                        ? 'critical'
                        : step.stage === 'replied'
                          ? 'positive'
                          : 'brand'
                    }
                  />
                </li>
              );
            })}
          </ol>
        </Card>

        {/* ── Sending and spend ── */}
        <div className="space-y-4 lg:col-span-2">
          <Card className="p-5">
            <h2 className="text-sm font-semibold text-ink">Sending</h2>
            <dl className="mt-4 space-y-2.5 text-xs">
              {[
                ['In sequence', data.enrollments.active, 'brand'],
                ['Held, awaiting your go', data.enrollments.held, 'caution'],
                ['Completed', data.enrollments.completed, 'neutral'],
                ['Replied and stopped', data.enrollments.replied, 'positive'],
                ['Unsubscribed', data.enrollments.unsubscribed, 'neutral'],
                ['Bounced', data.enrollments.bounced, 'critical'],
              ]
                .filter(([, value]) => (value as number) > 0)
                .map(([label, value, tone]) => (
                  <div key={label as string} className="flex items-center justify-between gap-3">
                    <dt className="text-ink-muted">{label as string}</dt>
                    <dd
                      className={cx(
                        'font-medium',
                        tone === 'critical' ? 'text-critical' : 'text-ink',
                      )}
                    >
                      {num(value as number)}
                    </dd>
                  </div>
                ))}
              {data.enrollments.total === 0 && (
                <p className="text-ink-subtle">Nobody has been enrolled in a sequence yet.</p>
              )}
            </dl>
          </Card>

          <Card className="p-5">
            <h2 className="text-sm font-semibold text-ink">Spend</h2>
            <div className="mt-3 flex items-baseline gap-2">
              <span className="text-2xl font-semibold tracking-tight text-ink">
                {num(data.credits.spent)}
              </span>
              <span className="text-xs text-ink-muted">credits</span>
            </div>
            {data.credits.budget > 0 && (
              <>
                <Meter
                  className="mt-3"
                  value={data.credits.spent}
                  max={data.credits.budget}
                  tone={data.credits.spent >= data.credits.budget ? 'critical' : 'brand'}
                />
                <p className="mt-1.5 text-2xs text-ink-subtle">
                  of a {num(data.credits.budget)} credit cap
                </p>
              </>
            )}
            {data.messages.replied > 0 && (
              <p className="mt-3 border-t border-line pt-3 text-xs text-ink-muted">
                {num(Math.round(data.credits.spent / data.messages.replied))} credits per reply
              </p>
            )}
            {data.started_at && (
              <p className="mt-2 text-2xs text-ink-subtle">
                {data.completed_at
                  ? `Finished ${relativeTime(data.completed_at)}`
                  : `Started ${relativeTime(data.started_at)}`}
              </p>
            )}
          </Card>
        </div>
      </div>

      {delivered > 0 && (
        <Card className="p-5">
          <div className="flex items-start justify-between gap-3">
            <div>
              <h2 className="text-sm font-semibold text-ink">Daily activity</h2>
              <p className="mt-0.5 text-xs text-ink-muted">Last 30 days</p>
            </div>
            <div className="flex items-center gap-3 text-2xs text-ink-muted">
              <span className="flex items-center gap-1.5">
                <span className="h-2 w-2 rounded-sm bg-lime" /> Sent
              </span>
              <span className="flex items-center gap-1.5">
                <span className="h-2 w-2 rounded-sm" style={{ background: 'var(--positive)' }} />
                Replied
              </span>
            </div>
          </div>
          <div className="mt-5">
            <Sparkbars data={data.series} height={80} />
            <div className="mt-2 flex justify-between text-2xs text-ink-subtle">
              <span>{data.series[0]?.day}</span>
              <span>Today</span>
            </div>
          </div>
        </Card>
      )}
    </div>
  );
}

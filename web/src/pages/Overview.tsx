/**
 * The dashboard.
 *
 * It used to show a credit balance and two links. That is a landing page, not a dashboard:
 * it answered nothing an operator opens the app to find out. This answers the four
 * questions they actually have — is anything blocked, is mail going out, is anyone
 * replying, and what should I do next.
 *
 * Blockers come first and are the only thing that can push the metrics down the page,
 * because a paused campaign waiting on an approval is costing the customer money right now.
 */
import { Link, useParams } from 'react-router-dom';
import {
  ArrowRight,
  Coins,
  Inbox,
  MailCheck,
  Send,
  Sparkles,
  TriangleAlert,
  UserCheck,
  Users,
  Workflow,
} from 'lucide-react';
import { api } from '@/lib/api';
import { useQuery, usePoll } from '@/lib/useApi';
import { useWorkspaces } from '@/context/WorkspaceContext';
import { num, pct, relativeTime } from '@/lib/format';
import {
  Badge,
  Card,
  EmptyState,
  ErrorNote,
  PageHeader,
  Skeleton,
  Sparkbars,
  StatTile,
  cx,
} from '@/components/ui';

const REFRESH_MS = 30_000;

export default function Overview() {
  const { workspaceId = '' } = useParams();
  const { workspace } = useWorkspaces();

  const overview = useQuery(() => api.overview(workspaceId), [workspaceId]);
  const brand = useQuery(() => api.getBrand(workspaceId).catch(() => null), [workspaceId]);
  const campaigns = useQuery(() => api.listCampaigns(workspaceId), [workspaceId]);

  // Live while a campaign is running; idle otherwise. Nothing here changes on its own
  // when no campaign is moving, so polling then would be pure noise.
  usePoll(
    () => {
      void overview.refetch();
      void campaigns.refetch();
    },
    REFRESH_MS,
    (overview.data?.campaigns.running ?? 0) > 0,
  );

  const data = overview.data;
  const recent = (campaigns.data ?? []).slice(0, 5);
  const needsBrandReview = brand.data?.source === 'auto' && brand.data.research_status === 'ready';

  return (
    <div className="mx-auto max-w-6xl space-y-6 px-4 py-6 sm:px-6 sm:py-8">
      <PageHeader
        title={workspace?.name ?? 'Dashboard'}
        description="Everything running in this workspace, and anything waiting on you."
        actions={
          <Link to={`/w/${workspaceId}/campaigns?new=1`} className="btn-primary h-9 px-3.5">
            <Sparkles size={15} /> New campaign
          </Link>
        }
      />

      {overview.error && <ErrorNote onRetry={() => void overview.refetch()}>{overview.error}</ErrorNote>}

      {/* ── Blocked on you ── */}
      {(data?.pending_approvals.length ?? 0) > 0 && (
        <section className="space-y-2">
          {data?.pending_approvals.map((approval) => (
            <Link
              key={approval.id}
              to={
                approval.kind === 'reply_draft'
                  ? `/w/${workspaceId}/inbox?needs_human=1`
                  : `/w/${workspaceId}/campaigns/${approval.campaign_id}`
              }
              className="flex items-center gap-3 rounded-xl border px-4 py-3 transition-colors"
              style={{ borderColor: 'var(--caution-soft)', background: 'var(--caution-soft)' }}
            >
              <UserCheck size={17} className="shrink-0" style={{ color: 'var(--caution)' }} />
              <div className="min-w-0 flex-1">
                <div className="truncate text-sm font-medium text-ink">
                  {approval.title || 'Review needed'}
                </div>
                <p className="mt-0.5 truncate text-xs text-ink-muted">
                  {approval.kind === 'reply_draft'
                    ? `A drafted reply in ${approval.campaign_name} is waiting for you to read it`
                    : approval.kind === 'send_approval'
                    ? `${approval.campaign_name} found ${num(approval.lead_count)} ${
                        approval.lead_count === 1 ? 'person' : 'people'
                      } to email. Nobody is emailed until you approve them`
                    : `${approval.campaign_name} is waiting for your review with ${num(
                        approval.lead_count,
                      )} lead${approval.lead_count === 1 ? '' : 's'} waiting`}{' '}
                  · {relativeTime(approval.created_at)}
                </p>
              </div>
              <span className="hidden shrink-0 text-xs font-medium sm:block" style={{ color: 'var(--caution)' }}>
                Review
              </span>
              <ArrowRight size={15} className="shrink-0 text-ink-subtle" />
            </Link>
          ))}
        </section>
      )}

      {data && data.mailboxes.total === 0 && data.leads.total > 0 && (
        <Link
          to={`/w/${workspaceId}/settings?tab=mailboxes`}
          className="flex items-center gap-3 rounded-xl border px-4 py-3 transition-colors"
          style={{ borderColor: 'var(--critical-soft)', background: 'var(--critical-soft)' }}
        >
          <TriangleAlert size={17} className="shrink-0" style={{ color: 'var(--critical)' }} />
          <div className="min-w-0 flex-1">
            <div className="text-sm font-medium text-ink">No mailbox connected</div>
            <p className="mt-0.5 text-xs text-ink-muted">
              You have {num(data.leads.total)} leads and nothing to send them from.
            </p>
          </div>
          <ArrowRight size={15} className="shrink-0 text-ink-subtle" />
        </Link>
      )}

      {needsBrandReview && (
        <Link
          to={`/w/${workspaceId}/settings`}
          className="card-interactive flex items-start gap-3 p-4"
        >
          <Sparkles size={17} className="mt-0.5 shrink-0" style={{ color: 'var(--caution)' }} />
          <div className="min-w-0 flex-1">
            <div className="text-sm font-medium text-ink">Review your brand profile</div>
            <p className="mt-0.5 text-xs text-ink-muted">
              We drafted it from {brand.data?.website_url}. Every email starts from this, so it is
              worth a minute.
            </p>
          </div>
          <ArrowRight size={15} className="mt-1 shrink-0 text-ink-subtle" />
        </Link>
      )}

      {/* ── Metrics ── */}
      {overview.initial ? (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          {Array.from({ length: 4 }).map((_, index) => (
            <Skeleton key={index} className="h-[104px] rounded-xl" />
          ))}
        </div>
      ) : (
        data && (
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <StatTile
              label="Emails sent"
              value={num(data.messages.sent)}
              icon={<Send size={14} />}
              tone="brand"
              sub={`${num(data.messages.sent_7d)} in the last 7 days`}
            />
            <StatTile
              label="Replies"
              value={num(data.messages.replied)}
              icon={<MailCheck size={14} />}
              tone="positive"
              sub={`${pct(data.rates.reply)} reply rate`}
            />
            <StatTile
              label="Leads"
              value={num(data.leads.total)}
              icon={<Users size={14} />}
              sub={`${num(data.leads.contacted)} contacted`}
            />
            <StatTile
              label="Credits"
              value={num(workspace?.credit_balance ?? 0)}
              icon={<Coins size={14} />}
              tone={(workspace?.credit_balance ?? 0) < 500 ? 'caution' : 'neutral'}
              sub={
                (workspace?.credit_balance ?? 0) < 500
                  ? 'Running low. Ask us for more before your next run'
                  : 'Research, contact finding and writing'
              }
            />
          </div>
        )
      )}

      <div className="grid gap-4 lg:grid-cols-3">
        {/* ── Activity ── */}
        <Card className="p-5 lg:col-span-2">
          <div className="flex items-start justify-between gap-3">
            <div>
              <h2 className="text-sm font-semibold text-ink">Sending activity</h2>
              <p className="mt-0.5 text-xs text-ink-muted">Last 14 days</p>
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
            {overview.initial ? (
              <Skeleton className="h-16 w-full" />
            ) : data && data.messages.sent > 0 ? (
              <>
                <Sparkbars data={data.series} height={72} />
                <div className="mt-2 flex justify-between text-2xs text-ink-subtle">
                  <span>{data.series[0]?.day}</span>
                  <span>Today</span>
                </div>
              </>
            ) : (
              <p className="py-6 text-center text-xs text-ink-subtle">
                Nothing sent yet. Activity appears here once a campaign starts sending.
              </p>
            )}
          </div>
        </Card>

        {/* ── Pipeline ── */}
        <Card className="p-5">
          <h2 className="text-sm font-semibold text-ink">Pipeline</h2>
          <dl className="mt-4 space-y-3">
            {[
              { label: 'Running campaigns', value: data?.campaigns.running ?? 0, tone: 'brand' as const },
              { label: 'Awaiting review', value: data?.leads.awaiting_review ?? 0, tone: 'caution' as const },
              { label: 'Contacted', value: data?.leads.contacted ?? 0, tone: 'info' as const },
              { label: 'Replied', value: data?.leads.replied ?? 0, tone: 'positive' as const },
            ].map((row) => (
              <div key={row.label} className="flex items-center justify-between gap-3">
                <dt className="text-xs text-ink-muted">{row.label}</dt>
                <dd className="text-sm font-medium text-ink">
                  {overview.initial ? <Skeleton className="h-4 w-8" /> : num(row.value)}
                </dd>
              </div>
            ))}
          </dl>

          <Link
            to={`/w/${workspaceId}/inbox`}
            className="mt-5 flex items-center gap-2 rounded-lg border border-line px-3 py-2 text-xs text-ink-muted transition-colors hover:border-line-strong hover:text-ink"
          >
            <Inbox size={14} />
            <span className="flex-1">Open inbox</span>
            <ArrowRight size={13} />
          </Link>
        </Card>
      </div>

      {/* ── Recent campaigns ── */}
      <section className="space-y-3">
        <div className="flex items-center justify-between">
          <h2 className="text-sm font-semibold text-ink">Recent campaigns</h2>
          <Link
            to={`/w/${workspaceId}/campaigns`}
            className="text-xs text-ink-muted transition-colors hover:text-ink"
          >
            View all
          </Link>
        </div>

        {campaigns.initial ? (
          <div className="space-y-2">
            {Array.from({ length: 3 }).map((_, index) => (
              <Skeleton key={index} className="h-[58px] rounded-xl" />
            ))}
          </div>
        ) : recent.length === 0 ? (
          <EmptyState
            icon={<Workflow size={18} />}
            title="No campaigns yet"
            description="Describe what you are trying to do in plain language and an agent designs the flow, finds the leads and writes the emails."
            action={
              <Link to={`/w/${workspaceId}/campaigns?new=1`} className="btn-primary h-9 px-3.5">
                <Sparkles size={15} /> Start your first campaign
              </Link>
            }
          />
        ) : (
          <div className="space-y-2">
            {recent.map((campaign) => (
              <Link
                key={campaign.id}
                to={`/w/${workspaceId}/campaigns/${campaign.id}`}
                className="card-interactive flex items-center gap-4 p-4"
              >
                <div className="min-w-0 flex-1">
                  <div className="truncate text-sm font-medium text-ink">{campaign.name}</div>
                  <div className="mt-0.5 truncate text-xs text-ink-subtle">
                    {campaign.goal_prompt || 'No brief yet'}
                  </div>
                </div>
                {typeof campaign.lead_count === 'number' && campaign.lead_count > 0 && (
                  <span className="hidden shrink-0 text-xs text-ink-muted sm:block">
                    {num(campaign.lead_count)} leads
                  </span>
                )}
                <Badge status={campaign.status} dot={campaign.status === 'running'} />
                <ArrowRight size={15} className={cx('shrink-0 text-ink-subtle')} />
              </Link>
            ))}
          </div>
        )}
      </section>
    </div>
  );
}

/**
 * The campaign list.
 *
 * Two changes of substance over the old version. Creating a campaign now asks for the
 * brief rather than only a name — the name was always throwaway and the agent needs the
 * brief anyway, so asking for the name first made the user do the useless half of the work
 * up front. And the list can be searched and filtered, because "which one was the link
 * building thing" is the question you ask at campaign number nine, not number ninety.
 */
import { useMemo, useState } from 'react';
import { Link, useNavigate, useParams, useSearchParams } from 'react-router-dom';
import { ArrowRight, Coins, Search, Sparkles, Users, Workflow, X } from 'lucide-react';
import { api, type Campaign } from '@/lib/api';
import { useQuery, errorMessage } from '@/lib/useApi';
import { num, parseLeadCount, relativeTime } from '@/lib/format';
import { DesignProgress, useDesignLog } from '@/components/DesignProgress';
import {
  Badge,
  Button,
  EmptyState,
  ErrorNote,
  Modal,
  PageHeader,
  Select,
  Skeleton,
  cx,
  useToast,
} from '@/components/ui';

const STARTERS = [
  'Find sites that link to my competitors and pitch them my latest guide',
  'Find B2B SaaS companies hiring for growth roles and pitch our service',
  'Find podcasts in my niche and pitch me as a guest',
];

type SortKey = 'recent' | 'name' | 'leads';

export default function Campaigns() {
  const { workspaceId = '' } = useParams();
  const [params, setParams] = useSearchParams();
  const [query, setQuery] = useState('');
  const [status, setStatus] = useState('');
  const [sort, setSort] = useState<SortKey>('recent');

  // The palette and the dashboard both link here with ?new=1, so the composer opens
  // wherever the user pressed the button.
  const composerOpen = params.get('new') === '1';

  const campaigns = useQuery(() => api.listCampaigns(workspaceId), [workspaceId]);

  const visible = useMemo(() => {
    const needle = query.trim().toLowerCase();
    const filtered = (campaigns.data ?? []).filter((campaign) => {
      if (status && campaign.status !== status) return false;
      if (!needle) return true;
      return `${campaign.name} ${campaign.goal_prompt}`.toLowerCase().includes(needle);
    });

    return [...filtered].sort((a, b) => {
      if (sort === 'name') return a.name.localeCompare(b.name);
      if (sort === 'leads') return (b.lead_count ?? 0) - (a.lead_count ?? 0);
      return new Date(b.created_at).getTime() - new Date(a.created_at).getTime();
    });
  }, [campaigns.data, query, status, sort]);

  const total = campaigns.data?.length ?? 0;

  return (
    <div className="mx-auto max-w-6xl space-y-6 px-4 py-6 sm:px-6 sm:py-8">
      <PageHeader
        title="Campaigns"
        description="Describe what you want in plain language. An agent designs the flow, finds the leads and writes the emails."
        actions={
          <Button
            variant="primary"
            icon={<Sparkles size={15} />}
            onClick={() => setParams({ new: '1' })}
          >
            New campaign
          </Button>
        }
      />

      {campaigns.error && (
        <ErrorNote onRetry={() => void campaigns.refetch()}>{campaigns.error}</ErrorNote>
      )}

      {total > 0 && (
        <div className="flex flex-wrap items-center gap-2">
          <div className="relative min-w-0 flex-1 sm:max-w-xs">
            <Search
              size={14}
              className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ink-subtle"
            />
            <input
              className="input pl-9"
              value={query}
              placeholder="Search campaigns"
              aria-label="Search campaigns"
              onChange={(event) => setQuery(event.target.value)}
            />
            {query && (
              <button
                className="absolute right-2.5 top-1/2 -translate-y-1/2 text-ink-subtle hover:text-ink"
                aria-label="Clear search"
                onClick={() => setQuery('')}
              >
                <X size={14} />
              </button>
            )}
          </div>

          <Select
            className="w-36"
            aria-label="Filter by status"
            value={status}
            onChange={setStatus}
            options={[
              { value: '', label: 'All statuses' },
              { value: 'draft', label: 'Draft' },
              { value: 'running', label: 'Running' },
              { value: 'paused', label: 'Paused' },
              { value: 'completed', label: 'Completed' },
              { value: 'failed', label: 'Failed' },
            ]}
          />

          <Select
            className="w-36"
            aria-label="Sort campaigns"
            value={sort}
            onChange={(value) => setSort(value as SortKey)}
            options={[
              { value: 'recent', label: 'Newest' },
              { value: 'name', label: 'Name' },
              { value: 'leads', label: 'Most leads' },
            ]}
          />
        </div>
      )}

      {campaigns.initial ? (
        <div className="space-y-2">
          {Array.from({ length: 4 }).map((_, index) => (
            <Skeleton key={index} className="h-[74px] rounded-xl" />
          ))}
        </div>
      ) : total === 0 ? (
        <EmptyState
          icon={<Workflow size={18} />}
          title="No campaigns yet"
          description="A campaign is a brief, not a form. Tell the agent what outcome you want and it designs the flow: discovery, research, filtering, and the emails."
          action={
            <Button variant="primary" icon={<Sparkles size={15} />} onClick={() => setParams({ new: '1' })}>
              Start your first campaign
            </Button>
          }
        />
      ) : visible.length === 0 ? (
        <EmptyState
          compact
          title="Nothing matches those filters"
          description="Try a different search term, or clear the status filter."
          action={
            <Button
              onClick={() => {
                setQuery('');
                setStatus('');
              }}
            >
              Clear filters
            </Button>
          }
        />
      ) : (
        <div className="space-y-2">
          {visible.map((campaign) => (
            <CampaignRow key={campaign.id} campaign={campaign} workspaceId={workspaceId} />
          ))}
        </div>
      )}

      {composerOpen && (
        <Composer
          workspaceId={workspaceId}
          onClose={() => setParams({})}
        />
      )}
    </div>
  );
}

function CampaignRow({ campaign, workspaceId }: { campaign: Campaign; workspaceId: string }) {
  return (
    <Link
      to={`/w/${workspaceId}/campaigns/${campaign.id}`}
      className="card-interactive flex items-center gap-4 p-4"
    >
      <div
        className={cx(
          'hidden h-9 w-9 shrink-0 items-center justify-center rounded-lg sm:flex',
          campaign.status === 'running' ? 'bg-lime text-ink' : 'bg-surface-hover text-ink-subtle',
        )}
      >
        <Workflow size={16} />
      </div>

      <div className="min-w-0 flex-1">
        <div className="truncate text-sm font-medium text-ink">{campaign.name}</div>
        <div className="mt-0.5 truncate text-xs text-ink-subtle">
          {campaign.goal_prompt || 'No brief yet. Open it and tell the agent what you want'}
        </div>
      </div>

      <div className="hidden shrink-0 items-center gap-4 text-xs text-ink-muted md:flex">
        {typeof campaign.lead_count === 'number' && campaign.lead_count > 0 && (
          <span className="flex items-center gap-1.5">
            <Users size={13} /> {num(campaign.lead_count)}
          </span>
        )}
        {campaign.spent_credits > 0 && (
          <span className="flex items-center gap-1.5">
            <Coins size={13} /> {num(campaign.spent_credits)}
          </span>
        )}
        <span className="w-16 text-right">{relativeTime(campaign.created_at)}</span>
      </div>

      {(campaign.awaiting_send ?? 0) > 0 && campaign.status !== 'running' && (
        <Badge tone="waiting">{num(campaign.awaiting_send ?? 0)} to approve</Badge>
      )}
      <Badge status={campaign.status} dot={campaign.status === 'running'} />
      <ArrowRight size={15} className="shrink-0 text-ink-subtle" />
    </Link>
  );
}

/**
 * Creating a campaign.
 *
 * The brief is the required field and the name is optional, which is the opposite of what
 * the app asked for before. A campaign called "Untitled campaign" with no brief is a dead
 * end that the user has to open and then explain themselves to anyway; a campaign with a
 * brief and no name is one the agent can start designing immediately.
 */
export function Composer({ workspaceId, onClose }: { workspaceId: string; onClose: () => void }) {
  const navigate = useNavigate();
  const toast = useToast();
  const [brief, setBrief] = useState('');
  const [name, setName] = useState('');
  const [savedCampaign, setSavedCampaign] = useState<Campaign | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const design = useDesignLog();

  async function create() {
    if (busy) return;
    if (!brief.trim()) {
      setError('Tell the agent what you are trying to do.');
      return;
    }
    setBusy(true);
    setError(null);
    design.begin();
    let campaign = savedCampaign;
    try {
      campaign ??= await api.createCampaign(
        workspaceId,
        // Falls back to the first few words of the brief, so the list never fills up with
        // rows called "Untitled campaign".
        name.trim() || brief.trim().split(/\s+/).slice(0, 6).join(' '),
        brief.trim(),
      );
      setSavedCampaign(campaign);
      // The chat endpoint persists both turns and the blueprint. The destination loads
      // that history, including on reload. Keep the campaign on failure so retrying the
      // architect never creates another campaign. The lead count is read from the brief
      // the same way the campaign page's chat reads it, so the two cannot size a design
      // differently.
      await api.sendChat(
        workspaceId,
        campaign.id,
        campaign.goal_prompt,
        parseLeadCount(campaign.goal_prompt) ?? 50,
        design.record,
      );
      toast.success('Campaign created');
      navigate(`/w/${workspaceId}/campaigns/${campaign.id}`);
    } catch (err) {
      design.end();
      setError(
        campaign
          ? `Your campaign and brief are saved. ${errorMessage(err, 'Could not design the campaign')} Retry to continue designing.`
          : errorMessage(err, 'Could not create the campaign'),
      );
      setBusy(false);
    }
  }

  return (
    <Modal
      title="New campaign"
      description="Describe the outcome you want. The agent asks follow-up questions if it needs them."
      onClose={() => {
        if (!busy) onClose();
      }}
      footer={
        <>
          <Button onClick={onClose} disabled={busy}>
            Cancel
          </Button>
          <Button variant="primary" onClick={create} loading={busy} icon={<Sparkles size={15} />}>
            {busy ? 'Designing…' : savedCampaign ? 'Retry design' : 'Design it'}
          </Button>
        </>
      }
    >
      <div className="space-y-4">
        <div>
          <label className="label" htmlFor="campaign-brief">
            What are you trying to do?
          </label>
          <textarea
            id="campaign-brief"
            className="input min-h-[104px] resize-y"
            value={brief}
            disabled={busy || Boolean(savedCampaign)}
            autoFocus
            placeholder="e.g. Find UK marketing agencies with 10-50 staff who have written about SEO recently, and pitch them our white-label audit."
            onChange={(event) => setBrief(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) void create();
            }}
          />
        </div>

        {design.log ? (
          // The starters are dead while it designs, so the log takes their place.
          <DesignProgress
            log={design.log}
            pending={savedCampaign ? 'Starting the design' : 'Saving your brief'}
          />
        ) : (
          <div className="space-y-1.5">
            <p className="font-mono text-2xs uppercase tracking-widest text-ink-subtle">
              Or start from one of these
            </p>
            {STARTERS.map((starter) => (
              <button
                key={starter}
                disabled={busy || Boolean(savedCampaign)}
                onClick={() => setBrief(starter)}
                className="w-full rounded-lg border border-line bg-surface-sunken px-3 py-2 text-left text-xs text-ink-muted transition-colors hover:border-line-strong hover:text-ink"
              >
                {starter}
              </button>
            ))}
          </div>
        )}

        <div>
          <label className="label" htmlFor="campaign-name">
            Name <span className="font-normal text-ink-subtle">(optional)</span>
          </label>
          <input
            id="campaign-name"
            className="input"
            value={name}
            disabled={busy || Boolean(savedCampaign)}
            placeholder="Named from your brief if you leave this blank"
            onChange={(event) => setName(event.target.value)}
          />
        </div>

        {error && <ErrorNote>{error}</ErrorNote>}
      </div>
    </Modal>
  );
}

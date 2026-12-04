/**
 * The campaign workspace.
 *
 * Four views over one campaign: design it, watch the leads, read the sequence, judge the
 * result. The design view keeps the chat-and-canvas pairing that is the product's whole
 * interaction model — you describe, it redraws, you look and correct.
 *
 * What the old version was missing was everything after the design. It could start a run
 * and it could not stop one, pause had no way back, the cost was a number with no
 * breakdown, and the outcome — opens, replies, bounces — was recorded in the database and
 * shown nowhere. A campaign tool that cannot tell you whether the campaign worked is a
 * flowchart editor.
 */
import { useCallback, useEffect, useRef, useState } from 'react';
import { useNavigate, useParams, useSearchParams } from 'react-router-dom';
import {
  BarChart3,
  Check,
  Coins,
  Mail,
  MoreHorizontal,
  Pause,
  Pencil,
  Play,
  Send,
  Sparkles,
  Trash2,
  UserCheck,
  Users,
  Workflow,
} from 'lucide-react';
import {
  api,
  type CampaignDetail,
  type ChatTurn,
  type NodeKind,
} from '@/lib/api';
import { useQuery, usePoll, errorMessage } from '@/lib/useApi';
import { useWorkspaces } from '@/context/WorkspaceContext';
import { contactsFor, humanise, num, parseLeadCount, relativeTime } from '@/lib/format';
import { ApprovalPanel } from '@/components/ApprovalPanel';
import { DesignProgress, useDesignLog } from '@/components/DesignProgress';
import { FlowEditor } from '@/components/FlowEditor';
import { LeadTable } from '@/components/LeadTable';
import { EmailPreviewPanel } from '@/components/EmailPreview';
import { CampaignAnalytics } from '@/components/CampaignAnalytics';
import { SequenceView } from '@/components/SequenceView';
import { SEND_REVIEW_ID, SendReviewPanel } from '@/components/SendReview';
import {
  Badge,
  Button,
  ErrorNote,
  IconButton,
  Menu,
  MenuItem,
  Modal,
  Meter,
  Skeleton,
  Spinner,
  Tabs,
  cx,
  useToast,
} from '@/components/ui';

// While a run is live the canvas is a monitor, so it needs to keep up with the worker.
const RUN_POLL_MS = 3000;

type Tab = 'design' | 'leads' | 'sequence' | 'results';

export default function CampaignPage() {
  const { workspaceId = '', campaignId = '' } = useParams();
  const [params, setParams] = useSearchParams();
  const toast = useToast();
  const { refreshUsage } = useWorkspaces();

  const tab = (params.get('tab') as Tab) || 'design';
  const setTab = useCallback(
    (next: Tab) => setParams((current) => {
      const updated = new URLSearchParams(current);
      updated.set('tab', next);
      return updated;
    }),
    [setParams],
  );

  const [turns, setTurns] = useState<ChatTurn[]>([]);
  const [kinds, setKinds] = useState<NodeKind[]>([]);
  const [previewing, setPreviewing] = useState(false);

  const detail = useQuery(
    () => api.getCampaign(workspaceId, campaignId),
    [workspaceId, campaignId],
    { fallback: 'Could not load this campaign' },
  );
  const approvals = useQuery(
    () => api.listApprovals(workspaceId, campaignId).catch(() => []),
    [workspaceId, campaignId],
  );

  useEffect(() => {
    let cancelled = false;
    Promise.all([
      api.nodeKinds(workspaceId).then((response) => response.kinds),
      api.getChat(workspaceId, campaignId),
    ])
      .then(([nodeKinds, chat]) => {
        if (cancelled) return;
        setKinds(nodeKinds);
        setTurns(chat);
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, [workspaceId, campaignId]);

  const running = detail.data?.run?.status === 'running';

  const refresh = useCallback(async () => {
    await Promise.all([detail.refetch(), approvals.refetch()]);
  }, [detail, approvals]);

  usePoll(() => void refresh(), RUN_POLL_MS, running);

  // The tab title is how someone finds this campaign among fifteen open tabs.
  useEffect(() => {
    const name = detail.data?.campaign.name;
    if (name) document.title = `${name} · Okom`;
    return () => {
      document.title = 'Okom';
    };
  }, [detail.data?.campaign.name]);

  if (detail.initial) return <CampaignSkeleton />;

  if (!detail.data) {
    return (
      <div className="p-6">
        <ErrorNote onRetry={() => void detail.refetch()}>
          {detail.error ?? 'Could not load this campaign'}
        </ErrorNote>
      </div>
    );
  }

  const data = detail.data;
  const graph = data.blueprint?.graph ?? { nodes: [] };
  const pending = approvals.data ?? [];

  // People the last run is holding for a yes. Until someone answers for each of them the
  // campaign is not finished for the person reading it, whatever its status says.
  const awaiting = Object.values(data.awaiting_send ?? {}).reduce((sum, count) => sum + count, 0);
  const reviewing = awaiting > 0 && !running;

  function showReview() {
    document.getElementById(SEND_REVIEW_ID)?.scrollIntoView({ behavior: 'smooth', block: 'start' });
    document.getElementById(`${SEND_REVIEW_ID}-title`)?.focus({ preventScroll: true });
  }

  // A version proposed after the last run started has never actually run, so its nodes
  // should not inherit the previous version's statuses -- a stale green tick on a node
  // the agent just rewrote reads as "already checked" when nobody has looked at it.
  const blueprintCreatedAt = data.blueprint?.created_at;
  const runStartedAt = data.run?.started_at;
  const nodeRunsForVersion =
    blueprintCreatedAt && (!runStartedAt || new Date(runStartedAt) < new Date(blueprintCreatedAt))
      ? []
      : data.node_runs;

  return (
    <div className="flex h-full flex-col">
      <CampaignHeader
        detail={data}
        onChanged={refresh}
        running={running}
        awaiting={reviewing ? awaiting : 0}
        onReview={showReview}
      />

      {reviewing && (
        <div className="px-4 pt-4 sm:px-6">
          <SendReviewPanel
            workspaceId={workspaceId}
            campaignId={campaignId}
            held={awaiting}
            onDone={refresh}
          />
        </div>
      )}

      {pending.length > 0 && (
        <div className="px-4 pt-4 sm:px-6">
          <ApprovalPanel
            workspaceId={workspaceId}
            campaignId={campaignId}
            approvals={pending}
            onResolved={async () => {
              // Resolving a review can unblock the next node, which spends credits, so the
              // sidebar balance has to catch up right away rather than on the next navigation.
              await refresh();
              await refreshUsage();
            }}
          />
        </div>
      )}

      <div className="px-4 pt-4 sm:px-6">
        <Tabs
          value={tab}
          onChange={setTab}
          tabs={[
            { value: 'design', label: 'Design', icon: <Workflow size={14} /> },
            { value: 'leads', label: 'Leads', icon: <Users size={14} />, count: data.lead_count },
            { value: 'sequence', label: 'Sequence', icon: <Mail size={14} /> },
            { value: 'results', label: 'Results', icon: <BarChart3 size={14} /> },
          ]}
        />
      </div>

      {tab === 'design' && (
        <div className="flex min-h-0 flex-1 flex-col lg:flex-row">
          <ArchitectChat
            workspaceId={workspaceId}
            campaignId={campaignId}
            goalPrompt={data.campaign.goal_prompt}
            turns={turns}
            setTurns={setTurns}
            onBlueprint={refresh}
            locked={running}
          />
          {/*
            The agent designs it and you can edit it, in the same canvas. FlowEditor owns
            the edit/read toggle because the two share a selection and a graph -- splitting
            them would mean clicking a node meant different things in two components.
          */}
          <FlowEditor
            workspaceId={workspaceId}
            campaignId={campaignId}
            graph={graph}
            kinds={kinds}
            nodeRuns={nodeRunsForVersion}
            version={data.blueprint?.version}
            authoredBy={data.blueprint?.authored_by}
            estimatedCredits={data.blueprint?.estimated_credits}
            runStatus={data.run?.status ?? null}
            running={running}
            awaitingSend={reviewing ? data.awaiting_send : undefined}
            onSaved={refresh}
          />
        </div>
      )}

      {tab === 'leads' && (
        <div className="flex-1 overflow-auto p-4 sm:p-6">
          <div className="mb-4 flex justify-end">
            <Button size="sm" icon={<Sparkles size={14} />} onClick={() => setPreviewing(true)}>
              Preview an email
            </Button>
          </div>
          <LeadTable workspaceId={workspaceId} campaignId={campaignId} />
        </div>
      )}

      {tab === 'sequence' && (
        <div className="flex-1 overflow-auto p-4 sm:p-6">
          <SequenceView
            workspaceId={workspaceId}
            campaignId={campaignId}
            onPreview={() => setPreviewing(true)}
          />
        </div>
      )}

      {tab === 'results' && (
        <div className="flex-1 overflow-auto p-4 sm:p-6">
          <CampaignAnalytics workspaceId={workspaceId} campaignId={campaignId} live={running} />
        </div>
      )}

      {previewing && (
        <EmailPreviewPanel
          workspaceId={workspaceId}
          campaignId={campaignId}
          onClose={() => setPreviewing(false)}
          onReview={() => {
            setPreviewing(false);
            requestAnimationFrame(showReview);
          }}
          onSendingStarted={() => {
            void refresh();
            void refreshUsage();
            toast.success('Sending started');
          }}
        />
      )}
    </div>
  );
}

function CampaignSkeleton() {
  return (
    <div className="space-y-4 p-4 sm:p-6">
      <div className="flex items-start justify-between gap-4">
        <div className="space-y-2">
          <Skeleton className="h-6 w-56" />
          <Skeleton className="h-3 w-40" />
        </div>
        <Skeleton className="h-9 w-32 rounded-lg" />
      </div>
      <Skeleton className="h-9 w-full max-w-md" />
      <Skeleton className="h-[420px] w-full rounded-xl" />
    </div>
  );
}

// ─── Header ──────────────────────────────────────────────────────────────────

function CampaignHeader({
  detail,
  onChanged,
  running,
  awaiting,
  onReview,
}: {
  detail: CampaignDetail;
  onChanged: () => Promise<unknown>;
  running: boolean;
  /** People held for a yes. While there are any, reviewing them is the next step, not a rerun. */
  awaiting: number;
  onReview: () => void;
}) {
  const { workspaceId = '', campaignId = '' } = useParams();
  const navigate = useNavigate();
  const toast = useToast();
  const { refreshUsage } = useWorkspaces();

  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [confirming, setConfirming] = useState(false);
  const [renaming, setRenaming] = useState(false);

  const estimate = useQuery(
    () => api.estimate(workspaceId, campaignId),
    [workspaceId, campaignId, detail.blueprint?.id],
    { enabled: Boolean(detail.blueprint) },
  );

  const status = detail.campaign.status;

  async function act(
    run: () => Promise<unknown>,
    success: string,
    failure: string,
  ) {
    setBusy(true);
    setError(null);
    try {
      await run();
      await onChanged();
      toast.success(success);
      return true;
    } catch (err) {
      setError(errorMessage(err, failure));
      return false;
    } finally {
      setBusy(false);
    }
  }

  const canRun = Boolean(detail.blueprint) && !running;

  return (
    <>
      <header className="border-b border-line px-4 pb-4 pt-5 sm:px-6">
        <div className="flex flex-wrap items-start justify-between gap-3">
          <div className="min-w-0">
            <div className="flex items-center gap-2">
              <h1 className="truncate text-lg font-semibold tracking-tight text-ink">
                {detail.campaign.name}
              </h1>
              <Badge status={status} dot={running} />
              {awaiting > 0 && <Badge tone="waiting">{num(awaiting)} to approve</Badge>}
            </div>

            <div className="mt-1.5 flex flex-wrap items-center gap-x-4 gap-y-1 text-xs text-ink-subtle">
              {estimate.data && (
                <span className="flex items-center gap-1" title="Estimated cost of one run">
                  <Coins size={12} /> ~{num(estimate.data.total_credits)} credits
                </span>
              )}
              {detail.campaign.spent_credits > 0 && (
                <span>{num(detail.campaign.spent_credits)} spent</span>
              )}
              {detail.lead_count > 0 && (
                <span className="flex items-center gap-1">
                  <Users size={12} /> {num(detail.lead_count)} leads
                </span>
              )}
              {detail.blueprint && <span>v{detail.blueprint.version}</span>}
              {detail.run?.started_at && <span>Started {relativeTime(detail.run.started_at)}</span>}
            </div>
          </div>

          <div className="flex shrink-0 items-center gap-2">
            {running ? (
              <Button
                icon={<Pause size={14} />}
                loading={busy}
                onClick={() =>
                  void act(
                    () => api.pauseCampaign(workspaceId, campaignId),
                    'Campaign paused',
                    'Could not pause',
                  )
                }
              >
                Pause
              </Button>
            ) : status === 'paused' || status === 'failed' ? (
              <Button
                variant="primary"
                icon={<Play size={14} />}
                loading={busy}
                onClick={() =>
                  void act(
                    async () => {
                      await api.resumeCampaign(workspaceId, campaignId);
                      // Resuming starts spending again, so the sidebar balance should not
                      // wait for the next navigation to catch up.
                      await refreshUsage();
                    },
                    'Campaign resumed',
                    'Could not resume',
                  )
                }
              >
                Resume
              </Button>
            ) : awaiting > 0 ? (
              <>
                <Button icon={<Play size={14} />} disabled={!canRun} onClick={() => setConfirming(true)}>
                  Run again
                </Button>
                <Button variant="primary" icon={<UserCheck size={14} />} onClick={onReview}>
                  Review {awaiting === 1 ? '1 person' : `${num(awaiting)} people`}
                </Button>
              </>
            ) : (
              <Button
                variant="primary"
                icon={<Play size={14} />}
                disabled={!canRun}
                onClick={() => setConfirming(true)}
              >
                Run campaign
              </Button>
            )}

            <Menu
              align="right"
              trigger={({ toggle }) => (
                <IconButton
                  label="Campaign options"
                  variant="secondary"
                  icon={<MoreHorizontal size={16} />}
                  onClick={toggle}
                />
              )}
            >
              {(close) => (
                <>
                  <MenuItem
                    icon={<Pencil size={14} />}
                    onClick={() => {
                      close();
                      setRenaming(true);
                    }}
                  >
                    Rename
                  </MenuItem>
                  <MenuItem
                    icon={<Trash2 size={14} />}
                    danger
                    onClick={() => {
                      close();
                      void (async () => {
                        const ok = await act(
                          () => api.deleteCampaign(workspaceId, campaignId),
                          'Campaign deleted',
                          'Could not delete',
                        );
                        if (ok) navigate(`/w/${workspaceId}/campaigns`);
                      })();
                    }}
                  >
                    Delete campaign
                  </MenuItem>
                </>
              )}
            </Menu>
          </div>
        </div>

        {error && (
          <div className="mt-3">
            <ErrorNote>{error}</ErrorNote>
          </div>
        )}
      </header>

      {confirming && (
        <RunConfirmation
          workspaceId={workspaceId}
          campaignId={campaignId}
          goalPrompt={detail.campaign.goal_prompt}
          onClose={() => setConfirming(false)}
          onStarted={onChanged}
        />
      )}

      {renaming && (
        <RenameDialog
          initial={detail.campaign.name}
          onClose={() => setRenaming(false)}
          onSave={async (name) => {
            await act(
              () => api.updateCampaign(workspaceId, campaignId, { name }),
              'Renamed',
              'Could not rename',
            );
            setRenaming(false);
          }}
        />
      )}
    </>
  );
}

/**
 * The spend confirmation.
 *
 * Running a campaign spends real money and cannot be undone once the nodes start calling
 * providers, so it gets a per-node breakdown rather than a single figure. The old header
 * showed "~4,300 credits" with no way to find out what that was for, which is exactly the
 * number a user will not press a button next to.
 */
function RunConfirmation({
  workspaceId,
  campaignId,
  goalPrompt,
  onClose,
  onStarted,
}: {
  workspaceId: string;
  campaignId: string;
  goalPrompt: string;
  onClose: () => void;
  onStarted: () => Promise<unknown>;
}) {
  const toast = useToast();
  const { refreshUsage } = useWorkspaces();
  // The brief already says how many leads this should reach ("find 200 companies..."), so
  // start there instead of a number that ignores what was asked for.
  const briefCount = parseLeadCount(goalPrompt);
  const [expected, setExpected] = useState(briefCount ?? 50);
  const sliderMax = Math.max(500, briefCount ?? 0);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const estimate = useQuery(
    () => api.estimate(workspaceId, campaignId, expected),
    [workspaceId, campaignId, expected],
  );

  async function start() {
    setBusy(true);
    setError(null);
    try {
      await api.runCampaign(workspaceId, campaignId, expected);
      await Promise.all([onStarted(), refreshUsage()]);
      toast.success('Campaign started');
      onClose();
    } catch (err) {
      setError(errorMessage(err, 'Could not start the campaign'));
      setBusy(false);
    }
  }

  const data = estimate.data;
  const perNode = Object.entries(data?.per_node ?? {}).sort((a, b) => b[1] - a[1]);

  return (
    <Modal
      title="Run this campaign"
      description="You are charged per contact found, never for the searching. Here is the most it could cost."
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose} disabled={busy}>
            Cancel
          </Button>
          <Button
            variant="primary"
            icon={<Play size={14} />}
            loading={busy}
            disabled={data ? !data.affordable : false}
            onClick={start}
          >
            Start run
          </Button>
        </>
      }
    >
      <div className="space-y-5">
        <div>
          <div className="flex items-center justify-between gap-3">
            <label className="label" htmlFor="expected-leads-count">
              How many leads should it aim for?
            </label>
            <input
              id="expected-leads-count"
              type="number"
              inputMode="numeric"
              min={1}
              max={1000}
              value={expected}
              onChange={(event) => {
                const next = Math.round(Number(event.target.value));
                if (Number.isFinite(next)) setExpected(next);
              }}
              onBlur={() => setExpected((current) => Math.min(1000, Math.max(1, current || 1)))}
              className="input w-20 shrink-0 px-2 py-1.5 text-right text-sm"
            />
          </div>
          <input
            type="range"
            aria-label="Lead target"
            min={10}
            max={sliderMax}
            step={10}
            value={Math.min(Math.max(expected, 10), sliderMax)}
            onChange={(event) => setExpected(Number(event.target.value))}
            className="mt-2 w-full accent-[var(--brand)]"
          />
          <div className="mt-1 flex justify-between text-2xs text-ink-subtle">
            <span>10</span>
            <span>{sliderMax}</span>
          </div>
          {briefCount && (
            <p className="mt-1 text-2xs text-ink-subtle">Read {briefCount} from your brief.</p>
          )}
        </div>

        {estimate.loading && !data ? (
          <div className="flex items-center gap-2 text-sm text-ink-subtle">
            <Spinner size={14} /> Costing the run
          </div>
        ) : (
          data && (
            <>
              <div className="rounded-lg border border-line bg-surface-sunken p-4">
                <div className="flex items-baseline justify-between">
                  <span className="text-xs text-ink-muted">At most</span>
                  <span className="text-lg font-semibold text-ink">
                    {num(data.total_credits)} credits
                  </span>
                </div>
                <p className="mt-0.5 text-right text-2xs text-ink-subtle">
                  if every one of the {num(data.assumed_leads)} leads yields a contact, at{' '}
                  {num(data.result_price)} each
                </p>

                <Meter
                  className="mt-3"
                  value={Math.min(data.total_credits, data.balance)}
                  max={Math.max(data.balance, data.total_credits)}
                  tone={data.affordable ? 'brand' : 'critical'}
                />
                <div className="mt-1.5 flex justify-between text-2xs text-ink-subtle">
                  <span>
                    Balance {num(data.balance)}
                    {data.result_price > 0 && ` · ${contactsFor(data.balance, data.result_price)}`}
                  </span>
                  <span>
                    {data.balance >= data.total_credits
                      ? `${num(data.balance - data.total_credits)} left after`
                      : 'pauses if it runs out'}
                  </span>
                </div>
              </div>

              {perNode.length > 0 && (
                <div>
                  <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-ink-subtle">
                    Where it goes
                  </h3>
                  <ul className="space-y-1.5">
                    {perNode.map(([node, credits]) => (
                      <li key={node} className="flex items-center gap-3 text-xs">
                        <span className="min-w-0 flex-1 truncate text-ink-muted">
                          {humanise(node)}
                        </span>
                        <Meter
                          className="w-24"
                          value={credits}
                          max={perNode[0][1] || 1}
                          tone="brand"
                        />
                        <span className="w-14 shrink-0 text-right text-ink">{num(credits)}</span>
                      </li>
                    ))}
                  </ul>
                </div>
              )}

              {!data.affordable && (
                <ErrorNote>
                  Fewer credits than one contact costs, so there is nothing this run could
                  deliver. Write to{' '}
                  <a href="mailto:hello@okom.ai" className="underline underline-offset-2">
                    hello@okom.ai
                  </a>{' '}
                  and we will add more while the beta runs.
                </ErrorNote>
              )}
              {data.affordable && data.balance < data.total_credits && (
                <p className="text-2xs leading-relaxed text-ink-subtle">
                  The balance covers {contactsFor(data.balance, data.result_price)}. If the run
                  finds more, it pauses at that step and picks up where it left off once
                  credits are added; nothing found is lost.
                </p>
              )}
            </>
          )
        )}

        {error && <ErrorNote>{error}</ErrorNote>}

        <p className="text-2xs leading-relaxed text-ink-subtle">
          Nothing is emailed by this. Leads are found, researched and drafted, and sending
          stays held until you review a preview and start it yourself.
        </p>
      </div>
    </Modal>
  );
}

function RenameDialog({
  initial,
  onClose,
  onSave,
}: {
  initial: string;
  onClose: () => void;
  onSave: (name: string) => Promise<void>;
}) {
  const [name, setName] = useState(initial);
  const [busy, setBusy] = useState(false);

  return (
    <Modal
      title="Rename campaign"
      width="sm"
      onClose={onClose}
      footer={
        <>
          <Button onClick={onClose} disabled={busy}>
            Cancel
          </Button>
          <Button
            variant="primary"
            loading={busy}
            disabled={!name.trim() || name === initial}
            onClick={async () => {
              setBusy(true);
              await onSave(name.trim());
              setBusy(false);
            }}
          >
            Save
          </Button>
        </>
      }
    >
      <input
        className="input"
        value={name}
        autoFocus
        aria-label="Campaign name"
        onChange={(event) => setName(event.target.value)}
      />
    </Modal>
  );
}

// ─── Architect chat ──────────────────────────────────────────────────────────

const STARTERS = [
  'Build links for my latest blog post by finding sites that link to competitors',
  'Find B2B SaaS companies hiring for growth roles and pitch them',
  'Find guest post opportunities in my niche and pitch a topic',
];

function ArchitectChat({
  workspaceId,
  campaignId,
  goalPrompt,
  turns,
  setTurns,
  onBlueprint,
  locked,
}: {
  workspaceId: string;
  campaignId: string;
  goalPrompt: string;
  turns: ChatTurn[];
  setTurns: (turns: ChatTurn[]) => void;
  onBlueprint: () => Promise<unknown>;
  locked: boolean;
}) {
  const [message, setMessage] = useState('');
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const endRef = useRef<HTMLDivElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: 'smooth' });
  }, [turns, busy]);

  // Grow with the content up to a ceiling, rather than staying a one-line box that hides
  // the brief the user is trying to write.
  function resize() {
    const node = inputRef.current;
    if (!node) return;
    node.style.height = 'auto';
    node.style.height = `${Math.min(node.scrollHeight, 160)}px`;
  }

  const design = useDesignLog();

  async function send(text: string) {
    const trimmed = text.trim();
    if (!trimmed || busy) return;

    setBusy(true);
    setError(null);
    setMessage('');
    design.begin();
    requestAnimationFrame(resize);

    // The user's turn appears immediately; waiting for the round trip feels broken.
    const optimistic: ChatTurn = {
      role: 'user',
      content: trimmed,
      created_at: new Date().toISOString(),
      blueprint_id: null,
    };
    const base = [...turns, optimistic];
    setTurns(base);

    try {
      // The architect sizes discovery and the estimate from this number. It used to be
      // left at the client default of 50 while the run dialog read the brief, so the
      // design and the run could disagree about scale.
      const expected = parseLeadCount(trimmed) ?? parseLeadCount(goalPrompt) ?? 50;
      const reply = await api.sendChat(workspaceId, campaignId, trimmed, expected, design.record);
      setTurns([
        ...base,
        {
          role: 'assistant',
          content: reply.reply,
          created_at: new Date().toISOString(),
          blueprint_id: reply.blueprint?.id ?? null,
        },
      ]);
      if (reply.blueprint) await onBlueprint();
    } catch (err) {
      // Roll the optimistic turn back. Leaving it looks like the agent ignored the
      // message, which is worse than showing it was never delivered.
      setTurns(turns);
      setMessage(trimmed);
      setError(
        err instanceof Error && 'isOutOfCredits' in err && (err as { isOutOfCredits: boolean }).isOutOfCredits
          ? 'Not enough credits to keep designing.'
          : errorMessage(err, 'The architect could not be reached'),
      );
    } finally {
      design.end();
      setBusy(false);
    }
  }

  return (
    <div className="flex min-h-0 shrink-0 flex-col border-line lg:w-[400px] lg:border-r xl:w-[440px]">
      <div className="min-h-0 flex-1 space-y-3 overflow-auto p-4">
        {turns.length === 0 && (
          <div className="space-y-3">
            <div className="flex items-start gap-2 text-sm text-ink-muted">
              <Sparkles size={15} className="mt-0.5 shrink-0 text-ink" />
              <p>
                Describe the campaign you want in your own words. I will design the flow, and you
                can tell me what to change.
              </p>
            </div>
            <div className="space-y-1.5">
              {STARTERS.map((starter) => (
                <button
                  key={starter}
                  onClick={() => void send(starter)}
                  className="w-full rounded-lg border border-line bg-surface-sunken px-3 py-2 text-left text-xs text-ink-muted transition-colors hover:border-line-strong hover:text-ink"
                >
                  {starter}
                </button>
              ))}
            </div>
          </div>
        )}

        {turns.map((turn, index) => (
          <div
            key={`${turn.created_at}-${index}`}
            className={turn.role === 'user' ? 'flex justify-end' : ''}
          >
            <div
              className={cx(
                'max-w-[92%] whitespace-pre-wrap rounded-xl px-3.5 py-2.5 text-sm leading-relaxed',
                turn.role === 'user'
                  ? 'bg-brand text-brand-ink'
                  : 'border border-line bg-surface text-ink',
              )}
            >
              {turn.content}
              {turn.blueprint_id && (
                <div className="mt-2 flex items-center gap-1.5 border-t border-line pt-2 text-2xs text-ink-subtle">
                  <Check size={11} /> Updated the flow
                </div>
              )}
            </div>
          </div>
        ))}

        {busy && design.log && <DesignProgress log={design.log} pending="Sending your message" />}

        {error && <ErrorNote>{error}</ErrorNote>}
        <div ref={endRef} />
      </div>

      <div className="border-t border-line p-3">
        {locked && (
          <p className="mb-2 text-2xs text-ink-subtle">
            The campaign is running. Changes here apply to the next run, not this one.
          </p>
        )}
        <div className="flex items-end gap-2">
          <textarea
            ref={inputRef}
            className="input max-h-40 min-h-[42px] resize-none"
            rows={1}
            value={message}
            placeholder="Describe your campaign, or ask for a change"
            aria-label="Message the architect"
            onChange={(event) => {
              setMessage(event.target.value);
              resize();
            }}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && !event.shiftKey) {
                event.preventDefault();
                void send(message);
              }
            }}
          />
          <Button
            variant="primary"
            aria-label="Send"
            className="w-9 shrink-0 px-0"
            loading={busy}
            disabled={!message.trim()}
            onClick={() => void send(message)}
          >
            {!busy && <Send size={15} />}
          </Button>
        </div>
        <p className="mt-1.5 text-2xs text-ink-subtle">
          <kbd className="kbd">↵</kbd> to send · <kbd className="kbd">⇧↵</kbd> for a new line
        </p>
      </div>
    </div>
  );
}

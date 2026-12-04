/**
 * What one node did, opened by clicking it on the canvas.
 *
 * The canvas can only show "71 in -> 64 out". The question that actually matters when you
 * are deciding whether to trust a filter is *which* seven it dropped -- so this leads with
 * the dropped set rather than burying it behind the ones that survived.
 */
import { useCallback, useEffect, useState } from 'react';
import { X } from 'lucide-react';
import { api, ApiError, type BlueprintNode, type Lead, type NodeKind, type NodeLeads } from '@/lib/api';
import { cellValue } from '@/lib/format';
import { categoryLabel, dropDetail, dropReason, leadLabel, reasonCounts, summarise } from '@/lib/nodes';
import { Badge, ErrorNote, Spinner } from '@/components/ui';

type Bucket = 'dropped' | 'out' | 'in';

// A running node is worth watching, so keep up with the worker rather than the page.
const LIVE_POLL_MS = 2000;

export function NodeInspector({
  workspaceId,
  campaignId,
  nodeId,
  title,
  onClose,
}: {
  workspaceId: string;
  campaignId: string;
  nodeId: string;
  /** The step's human title from the registry; the id is what the API speaks. */
  title?: string;
  onClose: () => void;
}) {
  const [detail, setDetail] = useState<NodeLeads | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [bucket, setBucket] = useState<Bucket>('dropped');
  const [reasonFilter, setReasonFilter] = useState<string | null>(null);

  const load = useCallback(
    async (first: boolean) => {
      try {
        const d = await api.nodeLeads(workspaceId, campaignId, nodeId);
        setDetail(d);
        setError(null);
        if (first) {
          // Open on whichever bucket actually has something to look at.
          setBucket(d.dropped.length ? 'dropped' : d.out.length ? 'out' : 'in');
        }
      } catch (e) {
        setError(e instanceof ApiError ? e.message : 'Could not load this node.');
      }
    },
    [workspaceId, campaignId, nodeId],
  );

  useEffect(() => {
    setDetail(null);
    void load(true);
  }, [load]);

  // Only poll while there is something to watch.
  const running = detail?.status === 'running';
  useEffect(() => {
    if (!running) return;
    const timer = setInterval(() => void load(false), LIVE_POLL_MS);
    return () => clearInterval(timer);
  }, [running, load]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose();
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  const buckets: { key: Bucket; label: string; leads: Lead[] }[] = detail
    ? [
        { key: 'dropped', label: 'Dropped', leads: detail.dropped },
        { key: 'out', label: 'Out', leads: detail.out },
        { key: 'in', label: 'In', leads: detail.in },
      ]
    : [];

  const inBucket = buckets.find((b) => b.key === bucket)?.leads ?? [];
  // "71 in, 64 out" says a filter worked; the reasons say whether it worked *right*.
  // The dropped bucket carries each lead's own verdict, counted here so "91% rejected"
  // reads as "62 were listings, 9 had no homepage" instead of a number.
  const reasons = bucket === 'dropped' ? reasonCounts(inBucket) : [];
  const shown =
    bucket === 'dropped' && reasonFilter
      ? inBucket.filter((lead) => dropReason(lead) === reasonFilter)
      : inBucket;

  return (
    <aside
      // Full width on a phone, where a 420px panel next to a canvas leaves neither
      // usable; a fixed rail on desktop where it sits beside the graph it explains.
      className="fixed inset-0 z-40 flex flex-col border-l border-line bg-surface-sunken
                 lg:static lg:z-auto lg:w-[420px] lg:shrink-0"
    >
      <header className="flex items-start justify-between gap-3 p-4 border-b border-line">
        <div className="min-w-0">
          <div className="flex items-center gap-2">
            <h2 className="truncate font-display text-base font-medium tracking-[-0.01em] text-ink">
              {title ?? nodeId}
            </h2>
            {detail && <Badge status={detail.status} dot={detail.status === 'running'} />}
          </div>
          {detail && (
            <p className="mt-1 font-mono text-2xs text-ink-subtle">
              {nodeId} ·{' '}
              {detail.status === 'running' && detail.leads_out === 0
                ? detail.leads_in > 0
                  ? `${detail.leads_in} in, working`
                  : 'working'
                : `${detail.leads_in} in → ${detail.leads_out} out`}
            </p>
          )}
        </div>
        <button
          onClick={onClose}
          className="text-ink-subtle hover:text-ink shrink-0"
          aria-label="Close"
        >
          <X size={16} />
        </button>
      </header>

      {error && (
        <div className="p-4">
          <ErrorNote>{error}</ErrorNote>
        </div>
      )}

      {!detail && !error && (
        <div className="flex-1 flex items-center justify-center">
          <Spinner size={18} />
        </div>
      )}

      {detail && (
        <>
          {detail.error && (
            <div className="px-4 pt-4">
              <ErrorNote>{detail.error}</ErrorNote>
            </div>
          )}

          {running && 'total' in detail.progress && (
            <section className="px-4 py-3 border-b border-line">
              <div className="flex items-baseline justify-between">
                <p className="text-xs text-ink-muted">
                  Researching {detail.progress.done} of {detail.progress.total}
                </p>
                <p className="text-[11px] text-ink-subtle">{detail.progress.pending} to go</p>
              </div>
              <div className="mt-2 h-1 rounded bg-surface-hover overflow-hidden">
                <div
                  className="h-full bg-lime transition-all duration-500"
                  style={{
                    width: `${
                      detail.progress.total
                        ? (detail.progress.done / detail.progress.total) * 100
                        : 0
                    }%`,
                  }}
                />
              </div>

              {detail.progress.done_leads.length > 0 && (
                <ul className="mt-3 space-y-1.5">
                  {detail.progress.done_leads.map((lead, i) => {
                    const data = (lead.data ?? {}) as Record<string, unknown>;
                    const field = detail.progress.fields.find((f) => data[f]);
                    return (
                      <li
                        key={lead.id}
                        // The newest row is what just landed; fade the rest back.
                        className={i === 0 ? 'opacity-100' : 'opacity-60'}
                      >
                        <p className="text-xs text-ink-muted truncate">
                          {String(data.domain ?? lead.id)}
                        </p>
                        {field && (
                          <p className="text-[11px] text-ink-subtle line-clamp-2">
                            {String(data[field])}
                          </p>
                        )}
                      </li>
                    );
                  })}
                </ul>
              )}
            </section>
          )}

          {/* Counters the node kept for itself: scrape failures, dedupe drops, and so on.
              Its checkpoints (nested objects) are for the worker, not the reader. */}
          {scalarStats(detail.stats).length > 0 && (
            <dl className="px-4 py-3 border-b border-line flex flex-wrap gap-x-5 gap-y-1">
              {scalarStats(detail.stats).map(([k, v]) => (
                <div key={k} className="text-xs">
                  <dt className="inline text-ink-subtle">{k.replace(/_/g, ' ')}: </dt>
                  <dd className="inline text-ink-muted">{v}</dd>
                </div>
              ))}
            </dl>
          )}

          <div className="flex gap-1 px-3 pt-3">
            {buckets.map((b) => (
              <button
                key={b.key}
                onClick={() => setBucket(b.key)}
                className={`px-2.5 py-1 text-xs rounded ${
                  bucket === b.key
                    ? 'bg-surface-hover text-ink'
                    : 'text-ink-subtle hover:text-ink-muted'
                }`}
              >
                {b.label}
                <span className="ml-1.5 text-ink-subtle">{b.leads.length}</span>
              </button>
            ))}
          </div>

          {reasons.length > 0 && (
            <div className="flex flex-wrap gap-1 px-3 pt-2.5">
              {reasons.map(({ reason, count }) => {
                const active = reasonFilter === reason;
                return (
                  <button
                    key={reason}
                    onClick={() => setReasonFilter(active ? null : reason)}
                    aria-pressed={active}
                    className={`inline-flex max-w-full items-center gap-1.5 rounded-full border px-2 py-0.5 text-[11px] transition-colors ${
                      active
                        ? 'border-ink bg-ink text-canvas'
                        : 'border-line bg-surface text-ink-muted hover:border-line-strong hover:text-ink'
                    }`}
                  >
                    <span className="truncate">{reason}</span>
                    <span className={`font-mono text-[10px] ${active ? 'text-canvas/70' : 'text-ink-subtle'}`}>
                      {count}
                    </span>
                  </button>
                );
              })}
            </div>
          )}

          <div className="flex-1 overflow-auto p-3">
            {shown.length === 0 ? (
              <p className="text-xs text-ink-subtle px-1 py-4">Nothing in this bucket.</p>
            ) : (
              <ul className="space-y-1">
                {shown.map((lead) => {
                  const { primary, secondary } = leadLabel(lead);
                  const line = bucket === 'dropped' ? dropReason(lead) : secondary;
                  // The step's own sentence about this lead: "scored 32 of 40. Sells..."
                  const detail = bucket === 'dropped' ? dropDetail(lead) : '';
                  return (
                    <li key={lead.id} className="rounded-lg px-2 py-1.5 hover:bg-surface">
                      <p className="truncate text-xs font-medium text-ink">{primary}</p>
                      {line && <p className="truncate text-[11px] text-ink-subtle">{line}</p>}
                      {detail && detail !== line && (
                        <p className="line-clamp-2 text-[11px] leading-snug text-ink-muted">{detail}</p>
                      )}
                    </li>
                  );
                })}
              </ul>
            )}
          </div>
        </>
      )}
    </aside>
  );
}

function scalarStats(stats: Record<string, unknown>): [string, string][] {
  return Object.entries(stats)
    .filter(([, value]) => value === null || typeof value !== 'object' || Array.isArray(value))
    .map(([key, value]) => [key, cellValue(value)]);
}

/**
 * How a step is set up, for a step that has not run.
 *
 * Before a run there is nothing to audit, and a panel that says "this node has not run
 * yet" answers a question nobody asked. What people click a step for at that point is
 * to check what the agent configured.
 */
export function StepDetail({
  node,
  kind,
  onClose,
}: {
  node: BlueprintNode;
  kind?: NodeKind;
  onClose: () => void;
}) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === 'Escape' && onClose();
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [onClose]);

  const config = Object.entries(node.config ?? {}).filter(([, value]) => {
    if (value === null || value === undefined || value === '') return false;
    return !(Array.isArray(value) && value.length === 0);
  });
  const summary = summarise(node.kind, node.config ?? {});

  return (
    <aside
      className="fixed inset-0 z-40 flex flex-col border-l border-line bg-surface-sunken
                 lg:static lg:z-auto lg:w-[420px] lg:shrink-0"
    >
      <header className="flex items-start justify-between gap-3 border-b border-line p-4">
        <div className="min-w-0">
          <p className="font-mono text-[10px] uppercase tracking-[0.14em] text-ink-subtle">
            {kind ? categoryLabel(kind.category) : 'Step'} · not run yet
          </p>
          <h2 className="mt-1 truncate font-display text-base font-medium tracking-[-0.01em] text-ink">
            {kind?.title ?? node.kind}
          </h2>
          <p className="mt-1 font-mono text-2xs text-ink-subtle">{node.id}</p>
        </div>
        <button onClick={onClose} className="shrink-0 text-ink-subtle hover:text-ink" aria-label="Close">
          <X size={16} />
        </button>
      </header>

      <div className="flex-1 overflow-auto p-4">
        {kind?.description && (
          <p className="text-xs leading-relaxed text-ink-muted">{kind.description}</p>
        )}
        {summary && <p className="mt-3 text-sm text-ink">{summary}</p>}

        {config.length > 0 && (
          <dl className="mt-4 space-y-2.5 border-t border-line pt-4">
            {config.map(([key, value]) => (
              <div key={key}>
                <dt className="font-mono text-[10px] uppercase tracking-[0.14em] text-ink-subtle">
                  {key.replace(/_/g, ' ')}
                </dt>
                <dd className="mt-0.5 whitespace-pre-wrap break-words text-xs leading-relaxed text-ink">
                  {configValue(value)}
                </dd>
              </div>
            ))}
          </dl>
        )}

        {kind && kind.emits.length > 0 && (
          <div className="mt-4 border-t border-line pt-4">
            <p className="font-mono text-[10px] uppercase tracking-[0.14em] text-ink-subtle">
              Adds to each lead
            </p>
            <div className="mt-1.5 flex flex-wrap gap-1.5">
              {kind.emits.map((field) => (
                <span
                  key={field}
                  className="rounded-md border border-line bg-surface px-1.5 py-0.5 font-mono text-2xs text-ink-muted"
                >
                  {field}
                </span>
              ))}
            </div>
          </div>
        )}
      </div>
    </aside>
  );
}

function configValue(value: unknown): string {
  if (Array.isArray(value)) {
    return value
      .map((item) =>
        item && typeof item === 'object'
          ? Object.entries(item as Record<string, unknown>)
              .map(([k, v]) => `${k}: ${cellValue(v)}`)
              .join(' · ')
          : cellValue(item),
      )
      .join('\n');
  }
  if (value && typeof value === 'object') {
    return Object.entries(value as Record<string, unknown>)
      .map(([k, v]) => `${k}: ${cellValue(v)}`)
      .join('\n');
  }
  return cellValue(value);
}

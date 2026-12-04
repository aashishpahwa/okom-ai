/**
 * What the agent is doing, as it does it, and what it is letting go.
 *
 * The canvas says which step is working; this says what that means: the search it just
 * ran, the page it just read, the model call it just made, and what each cost. The rows
 * come from the usage log the meter writes anyway (`GET /activity`), so the worker is not
 * asked to narrate itself and the log cannot disagree with the bill.
 *
 * The second view answers the other question a person has while a run is live: of the
 * 87 it found, why are only 24 left? Every step records the reason for each lead it
 * drops, and `GET /dropped` groups them so the answer is "62 were listings, not
 * companies" rather than a number on an edge.
 *
 * Newest first, like a terminal you are watching rather than a report you are reading.
 */
import { useEffect, useRef } from 'react';
import { ChevronDown, ChevronUp } from 'lucide-react';
import type { ActivityItem, DroppedSummary, RunActivity as RunActivityData } from '@/lib/api';
import { num } from '@/lib/format';
import { usePersistentState } from '@/lib/useApi';
import { Badge, cx, toneFor } from '@/components/ui';
import { DroppedLeads } from '@/components/DroppedLeads';

const ROWS_SHOWN = 60;

type View = 'log' | 'dropped';

function clock(iso: string): string {
  const date = new Date(iso);
  if (Number.isNaN(date.getTime())) return '';
  return date.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

/** The one line that says what is happening now. */
function headline(activity: RunActivityData | null, running: boolean, awaiting = 0): string {
  if (!activity?.run) return 'Nothing has run yet';
  const newest = activity.items[0];
  if (running) {
    if (!newest) return 'Starting the run';
    if (newest.kind === 'node') return `${newest.title} · ${newest.detail || newest.status}`;
    return `${newest.node_title} · ${newest.title}${newest.detail ? ` ${newest.detail}` : ''}`;
  }
  const status = activity.run.status;
  if (status === 'completed' && awaiting > 0) {
    return `Run finished · ${num(awaiting)} ${awaiting === 1 ? 'person is' : 'people are'} waiting for your yes`;
  }
  if (status === 'completed') return 'Run finished';
  if (status === 'paused') return 'Run paused';
  if (status === 'failed') return 'Run failed';
  if (status === 'cancelled') return 'Run cancelled';
  return `Run ${status}`;
}

/** The dropped view's one line: the step throwing the most away, so it reads at a glance. */
function droppedHeadline(dropped: DroppedSummary | null, running: boolean): string {
  if (!dropped?.run) return 'Nothing has run yet';
  if (dropped.total_dropped === 0) return running ? 'Nothing dropped yet' : 'Nothing was dropped';
  const worst = [...dropped.nodes].sort((a, b) => b.dropped - a.dropped)[0];
  const reason = worst?.reasons[0];
  const where = worst ? ` · most at ${worst.title}` : '';
  const why = reason ? ` (${reason.label})` : '';
  return `${num(dropped.total_dropped)} dropped${where}${why}`;
}

export function RunActivity({
  activity,
  dropped = null,
  running,
  awaiting = 0,
  onSelectNode,
}: {
  activity: RunActivityData | null;
  dropped?: DroppedSummary | null;
  running: boolean;
  /** People the finished run is holding for a yes. */
  awaiting?: number;
  /** Opens a step's inspector from the dropped view. */
  onSelectNode?: (nodeId: string) => void;
}) {
  const [collapsed, setCollapsed] = usePersistentState('okom.runlog.collapsed', false);
  const [view, setView] = usePersistentState<View>('okom.runlog.view', 'log');
  const seen = useRef<Set<string>>(new Set());
  const list = useRef<HTMLOListElement>(null);

  // Rows that arrived since the last render slide in; everything already seen stays put.
  const fresh = new Set<string>();
  for (const item of activity?.items ?? []) {
    if (!seen.current.has(item.id)) fresh.add(item.id);
  }
  useEffect(() => {
    for (const item of activity?.items ?? []) seen.current.add(item.id);
  });

  // Keep the newest row in view unless the person has scrolled down to read history.
  useEffect(() => {
    const el = list.current;
    if (el && el.scrollTop < 40) el.scrollTop = 0;
  }, [activity?.items[0]?.id]);

  if (!activity?.run) return null;

  const items = activity.items.slice(0, ROWS_SHOWN);
  const status = activity.run.status;
  const droppedCount = dropped?.total_dropped ?? 0;

  return (
    <section
      aria-label="Run log"
      className="shrink-0 border-t border-line bg-surface"
    >
      <div className="flex items-center gap-3 px-4 py-2 sm:px-6">
        <button
          onClick={() => setCollapsed(!collapsed)}
          aria-expanded={!collapsed}
          className="flex min-w-0 flex-1 items-center gap-3 text-left"
        >
          {running ? (
            <span className="flex h-5 shrink-0 items-center gap-1.5 rounded-md bg-lime px-1.5 font-mono text-2xs uppercase tracking-wider text-ink">
              <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-ink" />
              live
            </span>
          ) : (
            <Badge tone={toneFor(status)}>{status}</Badge>
          )}
          <span className="min-w-0 flex-1 truncate text-sm text-ink">
            {view === 'dropped'
              ? droppedHeadline(dropped, running)
              : headline(activity, running, awaiting)}
          </span>
        </button>

        {/* Two questions about the same run: what is it doing, and what is it letting go. */}
        <div className="flex shrink-0 gap-0.5 rounded-full border border-line p-0.5" role="tablist">
          <ViewTab active={view === 'log'} onClick={() => setView('log')}>
            Log
          </ViewTab>
          <ViewTab active={view === 'dropped'} onClick={() => setView('dropped')}>
            Dropped
            {droppedCount > 0 && (
              <span className={cx('ml-1 font-mono text-[10px]', view === 'dropped' ? 'text-canvas/70' : 'text-ink-subtle')}>
                {num(droppedCount)}
              </span>
            )}
          </ViewTab>
        </div>

        <span className="hidden shrink-0 font-mono text-2xs text-ink-subtle sm:inline">
          {num(activity.credits)} credits this run
        </span>
        <button
          onClick={() => setCollapsed(!collapsed)}
          aria-label={collapsed ? 'Expand the run log' : 'Collapse the run log'}
          className="shrink-0 text-ink-subtle hover:text-ink"
        >
          {collapsed ? <ChevronUp size={14} /> : <ChevronDown size={14} />}
        </button>
      </div>

      {!collapsed && view === 'dropped' && (
        <div className="max-h-[260px] overflow-auto border-t border-line">
          <DroppedLeads summary={dropped} running={running} onSelectNode={onSelectNode} />
        </div>
      )}

      {!collapsed && view === 'log' && (
        <ol
          ref={list}
          className="max-h-[220px] overflow-auto border-t border-line"
        >
          {items.length === 0 && (
            <li className="px-4 py-3 font-mono text-2xs text-ink-subtle sm:px-6">
              {running ? 'Waiting for the first step to start.' : 'No calls were recorded.'}
            </li>
          )}
          {items.map((item) => (
            <Row key={item.id} item={item} fresh={fresh.has(item.id)} />
          ))}
        </ol>
      )}
    </section>
  );
}

function ViewTab({
  active,
  onClick,
  children,
}: {
  active: boolean;
  onClick: () => void;
  children: React.ReactNode;
}) {
  return (
    <button
      role="tab"
      aria-selected={active}
      onClick={onClick}
      className={cx(
        'rounded-full px-2.5 py-0.5 text-xs transition-colors',
        active ? 'bg-ink text-canvas' : 'text-ink-muted hover:text-ink',
      )}
    >
      {children}
    </button>
  );
}

function Row({ item, fresh }: { item: ActivityItem; fresh: boolean }) {
  const node = item.kind === 'node';
  return (
    <li
      className={cx(
        'grid grid-cols-[auto_1fr_auto] items-baseline gap-x-3 border-b border-line px-4 py-1.5 last:border-b-0 sm:px-6',
        fresh && 'animate-slide-up',
        node && 'bg-surface-sunken',
      )}
    >
      <span className="font-mono text-[10px] tabular-nums text-ink-subtle">{clock(item.at)}</span>
      <span className="min-w-0 truncate text-xs">
        {node ? (
          <>
            <span className="mr-2 inline-flex items-center gap-1.5">
              <Badge tone={toneFor(item.status ?? '')} dot={item.status === 'running'}>
                {item.status}
              </Badge>
            </span>
            <span className="font-medium text-ink">{item.title}</span>
            {item.detail && <span className="text-ink-muted"> · {item.detail}</span>}
          </>
        ) : (
          <>
            <span className="mr-2 font-mono text-[10px] uppercase tracking-[0.14em] text-ink-subtle">
              {item.node_title}
            </span>
            <span className="text-ink">{item.title}</span>
            {item.detail && <span className="text-ink-muted"> {item.detail}</span>}
          </>
        )}
      </span>
      <span className="font-mono text-[10px] tabular-nums text-ink-subtle">
        {item.credits > 0 ? `${item.credits}cr` : ''}
      </span>
    </li>
  );
}

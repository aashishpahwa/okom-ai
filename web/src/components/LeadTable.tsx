/**
 * The lead table.
 *
 * Columns come from `lead_schema`, which the blueprint derives from its nodes — so a link
 * building campaign shows domain and recent post while an ABM campaign shows role and
 * company size, with no component knowing either exists.
 *
 * What changed: filtering, searching, sorting and paging all happen on the server. The old
 * table pulled up to 200 rows and did the rest in the browser, so the stage chips silently
 * lied on any campaign that found more than that — which is every campaign that worked.
 * Clicking a row now opens the lead's full history rather than an inline expansion that
 * pushed the rest of the table off screen.
 */
import { useMemo, useState } from 'react';
import {
  ArrowDown,
  ArrowUp,
  ChevronLeft,
  ChevronRight,
  Download,
  Search,
  Users,
  X,
} from 'lucide-react';
import { api, type Lead, type LeadField } from '@/lib/api';
import { useDebounced, useQuery } from '@/lib/useApi';
import { humanise, num } from '@/lib/format';
import { DataCell } from '@/components/DataCell';
import { LeadDrawer } from '@/components/LeadDrawer';
import {
  Badge,
  Button,
  EmptyState,
  ErrorNote,
  SkeletonTable,
  cx,
  useToast,
} from '@/components/ui';

// Long free text ruins a table; it stays available in the lead drawer.
const WIDE_FIELDS = new Set(['page_text', 'snippet', 'summary', 'fit_reason', 'body']);

const STAGES = [
  'discovered',
  'awaiting_review',
  'approved',
  'rejected',
  'enrolled',
  'contacted',
  'replied',
];

const PAGE_SIZE = 50;

export function LeadTable({
  workspaceId,
  campaignId,
}: {
  workspaceId: string;
  campaignId: string;
}) {
  const toast = useToast();
  const [stage, setStage] = useState('');
  const [rawQuery, setRawQuery] = useState('');
  const [sort, setSort] = useState('created_at');
  const [order, setOrder] = useState<'asc' | 'desc'>('asc');
  const [page, setPage] = useState(0);
  const [openLead, setOpenLead] = useState<string | null>(null);
  const [exporting, setExporting] = useState(false);

  const query = useDebounced(rawQuery, 300);

  const leads = useQuery(
    () =>
      api.listLeads(workspaceId, campaignId, {
        stage: stage || undefined,
        q: query || undefined,
        sort,
        order,
        limit: PAGE_SIZE,
        offset: page * PAGE_SIZE,
      }),
    [workspaceId, campaignId, stage, query, sort, order, page],
  );

  const data = leads.data;
  const columns = useMemo(
    () => (data?.schema ?? []).filter((field) => !WIDE_FIELDS.has(field.key)).slice(0, 6),
    [data?.schema],
  );

  /** Any change to the filter resets to the first page — page 4 of a new filter is a bug. */
  function refine(apply: () => void) {
    apply();
    setPage(0);
  }

  function toggleSort(key: string) {
    refine(() => {
      if (sort === key) {
        setOrder(order === 'asc' ? 'desc' : 'asc');
      } else {
        setSort(key);
        setOrder('asc');
      }
    });
  }

  async function exportCsv() {
    setExporting(true);
    try {
      // The same filter as the table, so the file matches the rows on screen.
      await api.exportLeads(
        workspaceId,
        campaignId,
        { stage: stage || undefined, q: query || undefined },
        'leads.csv',
      );
      toast.success('Export downloaded');
    } catch {
      toast.error('Could not export these leads');
    } finally {
      setExporting(false);
    }
  }

  const filtered = data?.filtered ?? 0;
  const from = filtered === 0 ? 0 : page * PAGE_SIZE + 1;
  const to = Math.min(filtered, (page + 1) * PAGE_SIZE);
  const hasFilter = Boolean(stage || query);

  return (
    <div className="space-y-3">
      {/* ── Controls ── */}
      <div className="flex flex-wrap items-center gap-2">
        <div className="relative min-w-0 flex-1 sm:max-w-xs">
          <Search
            size={14}
            className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-ink-subtle"
          />
          <input
            className="input pl-9"
            value={rawQuery}
            placeholder="Search every field"
            aria-label="Search leads"
            onChange={(event) => refine(() => setRawQuery(event.target.value))}
          />
          {rawQuery && (
            <button
              className="absolute right-2.5 top-1/2 -translate-y-1/2 text-ink-subtle hover:text-ink"
              aria-label="Clear search"
              onClick={() => refine(() => setRawQuery(''))}
            >
              <X size={14} />
            </button>
          )}
        </div>

        <div className="flex-1" />

        <Button
          size="sm"
          icon={<Download size={14} />}
          loading={exporting}
          onClick={exportCsv}
          disabled={filtered === 0}
        >
          Export CSV
        </Button>
      </div>

      {/* ── Stage chips, with real counts from the server ── */}
      <div className="flex flex-wrap items-center gap-1.5">
        <StageChip
          label="All"
          count={data?.total ?? 0}
          active={stage === ''}
          onClick={() => refine(() => setStage(''))}
        />
        {STAGES.map((value) => {
          const count = data?.stage_counts?.[value] ?? 0;
          // Stages this campaign never reaches are hidden rather than shown at zero: a row
          // of empty chips is noise on a campaign that has no review step.
          if (count === 0 && stage !== value) return null;
          return (
            <StageChip
              key={value}
              label={humanise(value)}
              count={count}
              active={stage === value}
              onClick={() => refine(() => setStage(value))}
            />
          );
        })}
      </div>

      {leads.error && <ErrorNote onRetry={() => void leads.refetch()}>{leads.error}</ErrorNote>}

      {leads.initial ? (
        <SkeletonTable rows={8} columns={Math.max(3, columns.length + 2)} />
      ) : (data?.leads.length ?? 0) === 0 ? (
        <EmptyState
          icon={<Users size={18} />}
          title={hasFilter ? 'No leads match' : 'No leads yet'}
          description={
            hasFilter
              ? 'Nothing here matches the current search and stage filter.'
              : 'Run the campaign and discovered leads appear here as the nodes find them.'
          }
          action={
            hasFilter ? (
              <Button
                onClick={() =>
                  refine(() => {
                    setStage('');
                    setRawQuery('');
                  })
                }
              >
                Clear filters
              </Button>
            ) : undefined
          }
        />
      ) : (
        <>
          <div className="card overflow-hidden">
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead className="bg-surface-sunken text-2xs text-ink-subtle">
                  <tr>
                    <SortableHeader
                      label="Lead"
                      column="external_key"
                      sort={sort}
                      order={order}
                      onSort={toggleSort}
                    />
                    {columns.map((column) => (
                      <SortableHeader
                        key={column.key}
                        label={column.label}
                        title={column.description}
                        column={column.key}
                        sort={sort}
                        order={order}
                        onSort={toggleSort}
                      />
                    ))}
                    <SortableHeader
                      label="Stage"
                      column="stage"
                      sort={sort}
                      order={order}
                      onSort={toggleSort}
                    />
                  </tr>
                </thead>
                <tbody className={cx(leads.loading && 'opacity-60 transition-opacity')}>
                  {data?.leads.map((lead) => (
                    <LeadRow
                      key={lead.id}
                      lead={lead}
                      columns={columns}
                      onOpen={() => setOpenLead(lead.id)}
                    />
                  ))}
                </tbody>
              </table>
            </div>
          </div>

          {/* ── Paging ── */}
          <div className="flex items-center justify-between gap-3 text-xs text-ink-muted">
            <span>
              {num(from)}–{num(to)} of {num(filtered)}
              {hasFilter && filtered !== data?.total && ` (filtered from ${num(data?.total ?? 0)})`}
            </span>
            <div className="flex items-center gap-1">
              <Button
                size="sm"
                icon={<ChevronLeft size={14} />}
                disabled={page === 0 || leads.loading}
                onClick={() => setPage(page - 1)}
              >
                Previous
              </Button>
              <Button
                size="sm"
                disabled={to >= filtered || leads.loading}
                onClick={() => setPage(page + 1)}
              >
                Next <ChevronRight size={14} />
              </Button>
            </div>
          </div>
        </>
      )}

      {openLead && (
        <LeadDrawer
          workspaceId={workspaceId}
          campaignId={campaignId}
          leadId={openLead}
          onClose={() => setOpenLead(null)}
        />
      )}
    </div>
  );
}

function StageChip({
  label,
  count,
  active,
  onClick,
}: {
  label: string;
  count: number;
  active: boolean;
  onClick: () => void;
}) {
  return (
    <button
      onClick={onClick}
      aria-pressed={active}
      className={cx(
        'rounded-full border px-2.5 py-1 text-xs transition-colors',
        active
          ? 'border-line-strong bg-surface-hover text-ink'
          : 'border-line text-ink-muted hover:text-ink',
      )}
    >
      {label}
      <span className={cx('ml-1.5', active ? 'text-ink-muted' : 'text-ink-subtle')}>
        {num(count)}
      </span>
    </button>
  );
}

function SortableHeader({
  label,
  column,
  sort,
  order,
  onSort,
  title,
}: {
  label: string;
  column: string;
  sort: string;
  order: 'asc' | 'desc';
  onSort: (column: string) => void;
  title?: string;
}) {
  const active = sort === column;
  return (
    <th className="px-3 py-2.5 text-left font-medium" title={title}>
      <button
        onClick={() => onSort(column)}
        className={cx(
          'inline-flex items-center gap-1 transition-colors hover:text-ink',
          active && 'text-ink',
        )}
      >
        {label}
        {active &&
          (order === 'asc' ? <ArrowUp size={11} /> : <ArrowDown size={11} />)}
      </button>
    </th>
  );
}

function LeadRow({
  lead,
  columns,
  onOpen,
}: {
  lead: Lead;
  columns: LeadField[];
  onOpen: () => void;
}) {
  return (
    <tr
      onClick={onOpen}
      // Keyboard-reachable: a table whose only affordance is a click is unusable without
      // a mouse, and this row is the entry point to everything about a lead.
      tabIndex={0}
      onKeyDown={(event) => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault();
          onOpen();
        }
      }}
      className="cursor-pointer border-t border-line transition-colors hover:bg-surface-hover"
    >
      <td className="max-w-[240px] px-3 py-2.5">
        <div className="truncate text-ink">{lead.external_key}</div>
        {lead.email && <div className="truncate text-xs text-ink-subtle">{lead.email}</div>}
      </td>
      {columns.map((column) => (
        <td key={column.key} className="max-w-[220px] truncate px-3 py-2.5 text-ink-muted">
          <DataCell value={lead.data?.[column.key]} />
        </td>
      ))}
      <td className="px-3 py-2.5">
        <Badge status={lead.stage} />
      </td>
    </tr>
  );
}

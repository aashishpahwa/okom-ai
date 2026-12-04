/**
 * The human_review gate.
 *
 * This branch has stopped and is waiting on a decision, so this is deliberately loud
 * rather than a subtle badge somewhere. Everything is selected by default: the agent
 * already filtered, and the common case is "yes, these look right, go".
 */
import { useMemo, useState } from 'react';
import { Check, ChevronDown, ChevronRight, UserCheck, X } from 'lucide-react';
import { api, ApiError, type Approval, type Lead } from '@/lib/api';
import { ErrorNote, Spinner } from '@/components/ui';
import { DataCell } from '@/components/DataCell';

const HIDDEN_COLUMNS = new Set(['page_text', 'snippet', 'found_for', 'label', 'seed']);

// What a reviewer is actually deciding on -- who this is, whether it fits, and why -- shown
// by default. Everything else (ids, the URL a scraper crawled, the page title it read) is
// real but not part of the decision, so it waits behind "Show details" rather than crowding
// the columns that matter.
const PRIMARY_KEYWORDS = ['name', 'fit', 'reason', 'evidence'];

/** Which bucket a data column falls in, and where in the primary bucket it sorts. */
function classifyColumn(key: string): { primary: boolean; rank: number } {
  const k = key.toLowerCase();
  const rank = PRIMARY_KEYWORDS.findIndex((word) => k.includes(word));
  return { primary: rank !== -1, rank };
}

export function ApprovalPanel({
  workspaceId,
  campaignId,
  approvals,
  onResolved,
}: {
  workspaceId: string;
  campaignId: string;
  approvals: Approval[];
  onResolved: () => Promise<unknown>;
}) {
  return (
    <div className="space-y-3">
      {approvals.map((approval) => (
        <ApprovalCard
          key={approval.id}
          workspaceId={workspaceId}
          campaignId={campaignId}
          approval={approval}
          onResolved={onResolved}
        />
      ))}
    </div>
  );
}

function ApprovalCard({
  workspaceId,
  campaignId,
  approval,
  onResolved,
}: {
  workspaceId: string;
  campaignId: string;
  approval: Approval;
  onResolved: () => Promise<unknown>;
}) {
  const [selected, setSelected] = useState<Set<string>>(
    () => new Set(approval.leads.map((l) => l.id)),
  );
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [showDetails, setShowDetails] = useState(false);

  // Columns come from the data itself, because the lead shape is decided per campaign.
  // Split into what the decision hinges on (name, fit, reason, evidence) and everything
  // else -- internal keys, the crawled URL, domain, page title -- which stays collapsed
  // until asked for.
  const { primaryColumns, secondaryColumns } = useMemo(() => {
    const keys = new Set<string>();
    for (const lead of approval.leads) {
      for (const key of Object.keys(lead.data || {})) {
        if (!HIDDEN_COLUMNS.has(key)) keys.add(key);
      }
    }
    const primary: { key: string; rank: number }[] = [];
    const secondary: string[] = [];
    for (const key of keys) {
      const { primary: isPrimary, rank } = classifyColumn(key);
      if (isPrimary) primary.push({ key, rank });
      else secondary.push(key);
    }
    primary.sort((a, b) => a.rank - b.rank);
    return { primaryColumns: primary.map((p) => p.key), secondaryColumns: secondary };
  }, [approval.leads]);

  const columns = showDetails ? [...primaryColumns, ...secondaryColumns] : primaryColumns;

  function toggle(id: string) {
    setSelected((current) => {
      const next = new Set(current);
      if (next.has(id)) next.delete(id);
      else next.add(id);
      return next;
    });
  }

  async function resolve(approve: boolean) {
    setBusy(true);
    setError(null);
    try {
      await api.resolveApproval(
        workspaceId,
        campaignId,
        approval.id,
        approve ? [...selected] : [],
        approve,
      );
      await onResolved();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not save your choice');
      setBusy(false);
    }
  }

  const allSelected = selected.size === approval.leads.length;

  return (
    <div
      className="card"
      style={{ borderColor: 'var(--caution-soft)', background: 'var(--caution-soft)' }}
    >
      <div className="p-4 flex items-start gap-3 border-b border-line">
        <UserCheck size={17} className="text-caution mt-0.5 shrink-0" />
        <div className="min-w-0 flex-1">
          <div className="text-sm font-medium text-ink">{approval.title}</div>
          <p className="text-xs text-ink-muted mt-0.5">
            {approval.instructions ||
              'This branch is waiting for your review. Choose which leads continue.'}
          </p>
        </div>
        <div className="text-xs text-ink-muted shrink-0">
          {selected.size} of {approval.leads.length}
        </div>
      </div>

      {secondaryColumns.length > 0 && (
        <div className="flex justify-end px-4 pt-2">
          <button
            type="button"
            onClick={() => setShowDetails((current) => !current)}
            className="flex items-center gap-1 text-xs text-ink-subtle hover:text-ink"
          >
            {showDetails ? <ChevronDown size={13} /> : <ChevronRight size={13} />}
            {showDetails ? 'Hide details' : 'Show details'}
          </button>
        </div>
      )}

      <div className="max-h-80 overflow-auto">
        <table className="w-full text-sm">
          <thead className="sticky top-0 bg-surface text-xs text-ink-subtle">
            <tr>
              <th className="w-10 px-3 py-2">
                <input
                  type="checkbox"
                  aria-label="Select all"
                  checked={allSelected}
                  onChange={() =>
                    setSelected(allSelected ? new Set() : new Set(approval.leads.map((l) => l.id)))
                  }
                  className="accent-[var(--brand)]"
                />
              </th>
              <th className="text-left px-3 py-2 font-medium">Lead</th>
              {columns.map((column) => (
                <th key={column} className="text-left px-3 py-2 font-medium capitalize">
                  {column.replace(/_/g, ' ')}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {approval.leads.map((lead) => (
              <LeadRow
                key={lead.id}
                lead={lead}
                columns={columns}
                checked={selected.has(lead.id)}
                onToggle={() => toggle(lead.id)}
              />
            ))}
          </tbody>
        </table>
      </div>

      {error && <div className="px-4 pt-3"><ErrorNote>{error}</ErrorNote></div>}

      <div className="p-3 flex items-center gap-2 border-t border-line">
        <button
          className="btn-primary"
          onClick={() => void resolve(true)}
          disabled={busy || selected.size === 0}
        >
          {busy ? <Spinner size={14} /> : <Check size={14} />}
          Continue with {selected.size}
        </button>
        <button className="btn-ghost" onClick={() => void resolve(false)} disabled={busy}>
          <X size={14} /> Reject all
        </button>
      </div>
    </div>
  );
}

function LeadRow({
  lead,
  columns,
  checked,
  onToggle,
}: {
  lead: Lead;
  columns: string[];
  checked: boolean;
  onToggle: () => void;
}) {
  return (
    <tr
      className={`border-t border-line cursor-pointer hover:bg-surface-hover ${
        checked ? '' : 'opacity-45'
      }`}
      onClick={onToggle}
    >
      <td className="px-3 py-2">
        <input
          type="checkbox"
          checked={checked}
          onChange={onToggle}
          onClick={(e) => e.stopPropagation()}
          aria-label={`Select ${lead.external_key}`}
          className="accent-[var(--brand)]"
        />
      </td>
      <td className="px-3 py-2 text-ink max-w-[200px] truncate">{lead.external_key}</td>
      {columns.map((column) => (
        <td key={column} className="px-3 py-2 text-ink-muted max-w-[240px] truncate">
          <DataCell value={lead.data?.[column]} />
        </td>
      ))}
    </tr>
  );
}

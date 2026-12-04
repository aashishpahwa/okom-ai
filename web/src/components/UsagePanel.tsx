/**
 * What the platform spent, and what one result cost.
 *
 * This exists to answer a pricing question, not to be a dashboard. Metering says what each
 * vendor operation cost; the funnel says what came out. The table that matters is
 * `cost per result` — a result price has to clear that number, and it is the only panel
 * here that cannot be read off any existing screen.
 *
 * A result with no count reads "none produced", never a zero cost. Spend that produced
 * nothing has an undefined cost per result, and rendering 0 there is how a pricing model
 * talks itself into a number that cannot cover its own inputs.
 */
import { useCallback, useState } from 'react';
import { Coins, FlaskConical, Layers, Users } from 'lucide-react';
import { api, type PlatformUsage } from '@/lib/api';
import { useQuery } from '@/lib/useApi';
import { num } from '@/lib/format';
import { Card, ErrorNote, Meter, SectionHeader, SkeletonTable, StatTile } from '@/components/ui';

const WINDOWS = [7, 30, 90, 365] as const;

/** The funnel, in the order it runs. Anything the API adds later still renders, unlabelled. */
const RESULT_LABELS: Record<string, string> = {
  leads_discovered: 'Leads discovered',
  leads_qualified: 'Leads qualified',
  contacts_found: 'Contacts found',
  leads_enrolled: 'Leads enrolled',
  emails_sent: 'Emails sent',
  leads_replied: 'Leads replied',
  replies_received: 'Replies received',
  replies_interested: 'Replies interested',
};

function label(key: string): string {
  return RESULT_LABELS[key] ?? key.replace(/_/g, ' ');
}

/** Dollars at the precision the number actually has. Credits are $0.0001 each. */
function usd(value: number): string {
  if (value === 0) return '$0';
  if (value < 0.01) return `$${value.toFixed(4)}`;
  if (value < 1) return `$${value.toFixed(3)}`;
  return `$${value.toFixed(2)}`;
}

export default function UsagePanel() {
  const [days, setDays] = useState<number>(30);
  const load = useCallback(() => api.adminUsage(days), [days]);
  const { data, initial, error } = useQuery<PlatformUsage>(load, [days]);

  if (initial) return <SkeletonTable rows={6} columns={4} />;
  if (error) return <ErrorNote>{String(error)}</ErrorNote>;
  if (!data) return null;

  const { totals } = data;
  const priced = data.cost_per_result.filter((row) => row.credits_each !== null);

  return (
    <div className="space-y-8">
      <SectionHeader
        title="Window"
        description="Spend and results across every workspace, for the last"
        actions={
          <div className="flex items-center gap-1">
            {WINDOWS.map((option) => (
              <button
                key={option}
                type="button"
                onClick={() => setDays(option)}
                className={
                  days === option
                    ? 'rounded-full border border-ink bg-ink px-3 py-1 font-mono text-2xs uppercase tracking-widest text-canvas'
                    : 'rounded-full border border-line px-3 py-1 font-mono text-2xs uppercase tracking-widest text-ink-muted transition-colors hover:text-ink'
                }
              >
                {option}d
              </button>
            ))}
          </div>
        }
      />

      <div className="grid grid-cols-2 gap-3 lg:grid-cols-4">
        <StatTile
          label="Charged"
          value={num(totals.charged_credits)}
          sub={`${usd(totals.charged_usd)} across ${num(totals.results_billed)} results`}
          icon={<Coins size={15} />}
        />
        <StatTile
          label="Cost to run"
          value={num(totals.credits)}
          sub={`${usd(totals.usd)} in vendor calls`}
          icon={<FlaskConical size={15} />}
        />
        <StatTile
          label="Margin"
          value={totals.margin_multiple === null ? '—' : `${totals.margin_multiple}x`}
          sub={
            totals.margin_multiple === null
              ? 'nothing was spent in this window'
              : `${usd(totals.margin_credits * data.credit_usd)} over cost`
          }
          tone={
            totals.margin_multiple !== null && totals.margin_multiple < 1 ? 'critical' : 'neutral'
          }
          icon={<Layers size={15} />}
        />
        <StatTile
          label="Workspaces"
          value={num(totals.workspaces)}
          sub={`${num(totals.campaigns)} campaigns, ${num(totals.events)} calls`}
          icon={<Users size={15} />}
        />
      </div>

      {totals.margin_multiple !== null && totals.margin_multiple < 1 && (
        <p className="text-xs leading-relaxed text-ink-muted">
          Results are being sold below what they cost to produce. Either the result price is
          too low, or the campaigns in this window are consuming more per contact than the
          price assumed. The two tables below say which.
        </p>
      )}

      {data.billed_by_result.length > 0 && (
        <div>
          <SectionHeader
            title="What was billed"
            description="Results charged in this window, at the price each currently carries."
          />
          <div className="mt-3 space-y-2.5">
            {data.billed_by_result.map((row) => (
              <div key={row.result} className="flex items-baseline justify-between gap-3">
                <span className="text-sm text-ink">{label(row.result)}</span>
                <span className="font-mono text-2xs text-ink-muted">
                  {num(row.results)} x {num(row.price_each)} = {num(row.credits)} ({usd(row.usd)})
                </span>
              </div>
            ))}
          </div>
        </div>
      )}

      {/* The panel this screen exists for. */}
      <div>
        <SectionHeader
          title="Cost of a result"
          description="Total spend divided by what came out. A result price has to clear these."
        />
        <Card className="mt-3 overflow-hidden p-0">
          <table className="w-full text-sm">
            <thead>
              <tr className="border-b border-line text-left font-mono text-2xs uppercase tracking-widest text-ink-subtle">
                <th className="px-4 py-2.5 font-normal">Result</th>
                <th className="px-4 py-2.5 text-right font-normal">Produced</th>
                <th className="px-4 py-2.5 text-right font-normal">Credits each</th>
                <th className="px-4 py-2.5 text-right font-normal">Cost each</th>
              </tr>
            </thead>
            <tbody>
              {data.cost_per_result.map((row) => (
                <tr key={row.result} className="border-b border-line/60 last:border-0">
                  <td className="px-4 py-2.5 text-ink">{label(row.result)}</td>
                  <td className="px-4 py-2.5 text-right font-mono text-xs text-ink">
                    {num(row.count)}
                  </td>
                  <td className="px-4 py-2.5 text-right font-mono text-xs text-ink">
                    {row.credits_each === null ? (
                      <span className="text-ink-subtle">none produced</span>
                    ) : (
                      num(row.credits_each)
                    )}
                  </td>
                  <td className="px-4 py-2.5 text-right font-mono text-xs text-ink-muted">
                    {row.usd_each === null ? '—' : usd(row.usd_each)}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </Card>
        {priced.length === 0 && (
          <p className="mt-3 text-xs leading-relaxed text-ink-muted">
            Nothing was produced in this window, so no result has a cost yet. A price set
            from an empty funnel is a guess: run a campaign through to sent mail first.
          </p>
        )}
      </div>

      <div className="grid gap-8 lg:grid-cols-2">
        <div>
          <SectionHeader
            title="Where it goes: vendor"
            description="Every metered operation, largest first."
          />
          <div className="mt-3 space-y-2.5">
            {data.by_operation.map((row) => (
              <div key={`${row.provider}/${row.operation}`}>
                <div className="flex items-baseline justify-between gap-3">
                  <span className="font-mono text-xs text-ink">
                    {row.provider}/{row.operation}
                  </span>
                  <span className="font-mono text-2xs text-ink-muted">
                    {num(row.credits)} · {num(row.events)} calls
                  </span>
                </div>
                <Meter className="mt-1" value={row.credits} max={totals.credits} />
              </div>
            ))}
          </div>
        </div>

        <div>
          <SectionHeader
            title="Where it goes: step"
            description="The same spend, attributed to the node that caused it."
          />
          <div className="mt-3 space-y-2.5">
            {data.by_node_kind.map((row) => (
              <div key={row.kind}>
                <div className="flex items-baseline justify-between gap-3">
                  <span className="font-mono text-xs text-ink">{row.kind}</span>
                  <span className="font-mono text-2xs text-ink-muted">
                    {num(row.credits)} · {num(row.campaigns)} campaigns
                  </span>
                </div>
                <Meter className="mt-1" value={row.credits} max={totals.credits} />
              </div>
            ))}
            {data.by_node_kind.length === 0 && (
              <p className="text-xs text-ink-muted">
                No spend could be attributed to a step in this window.
              </p>
            )}
          </div>
        </div>
      </div>

      <div>
        <SectionHeader
          title="By campaign"
          description="Where the variance is. A blended price has to hold across this spread."
        />
        <Card className="mt-3 overflow-x-auto p-0">
          <table className="w-full min-w-[46rem] text-sm">
            <thead>
              <tr className="border-b border-line text-left font-mono text-2xs uppercase tracking-widest text-ink-subtle">
                <th className="px-4 py-2.5 font-normal">Campaign</th>
                <th className="px-4 py-2.5 text-right font-normal">Charged</th>
                <th className="px-4 py-2.5 text-right font-normal">Cost</th>
                <th className="px-4 py-2.5 text-right font-normal">Qualified</th>
                <th className="px-4 py-2.5 text-right font-normal">Contacts</th>
                <th className="px-4 py-2.5 text-right font-normal">Sent</th>
                <th className="px-4 py-2.5 text-right font-normal">Per lead</th>
              </tr>
            </thead>
            <tbody>
              {data.by_campaign.map((row) => (
                <tr key={row.campaign_id} className="border-b border-line/60 last:border-0">
                  <td className="px-4 py-2.5">
                    <div className="truncate text-ink">{row.name}</div>
                    <div className="font-mono text-2xs text-ink-subtle">{row.workspace}</div>
                  </td>
                  <td className="px-4 py-2.5 text-right font-mono text-xs text-ink">
                    {num(row.charged)}
                  </td>
                  <td className="px-4 py-2.5 text-right font-mono text-xs text-ink-muted">
                    {num(row.credits)}
                  </td>
                  <td className="px-4 py-2.5 text-right font-mono text-xs text-ink-muted">
                    {num(row.leads_qualified)}
                  </td>
                  <td className="px-4 py-2.5 text-right font-mono text-xs text-ink-muted">
                    {num(row.contacts_found)}
                  </td>
                  <td className="px-4 py-2.5 text-right font-mono text-xs text-ink-muted">
                    {num(row.emails_sent)}
                  </td>
                  <td className="px-4 py-2.5 text-right font-mono text-xs text-ink">
                    {row.credits_per_qualified_lead === null ? (
                      <span className="text-ink-subtle">—</span>
                    ) : (
                      num(row.credits_per_qualified_lead)
                    )}
                  </td>
                </tr>
              ))}
              {data.by_campaign.length === 0 && (
                <tr>
                  <td colSpan={7} className="px-4 py-6 text-center text-xs text-ink-muted">
                    No campaign spent anything in this window.
                  </td>
                </tr>
              )}
            </tbody>
          </table>
        </Card>
      </div>
    </div>
  );
}

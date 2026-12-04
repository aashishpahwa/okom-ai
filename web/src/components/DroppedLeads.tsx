/**
 * What the run let go, step by step, and why.
 *
 * The canvas edge says "87 in, 24 out" and the inspector, one step at a time, says which.
 * This is the whole run's answer on one screen: each step in reading order, how many it
 * dropped, the reasons with counts, and a few leads by name under each. It is what tells
 * a filter doing its job from a filter throwing the campaign away, and it updates while
 * the run is live, because the nodes record each drop as they decide it.
 *
 * Clicking a step opens its inspector, whose dropped bucket lists every lead with the
 * same reasons.
 */
import { ChevronRight } from 'lucide-react';
import type { DroppedNode, DroppedSummary } from '@/lib/api';
import { num } from '@/lib/format';
import { leadLabel } from '@/lib/nodes';
import { Badge, cx, toneFor } from '@/components/ui';

export function DroppedLeads({
  summary,
  running,
  onSelectNode,
}: {
  summary: DroppedSummary | null;
  running: boolean;
  onSelectNode?: (nodeId: string) => void;
}) {
  if (!summary?.run) return null;
  const steps = summary.nodes.filter((node) => node.dropped > 0 || node.status === 'running');

  if (steps.length === 0) {
    return (
      <p className="px-4 py-3 font-mono text-2xs text-ink-subtle sm:px-6">
        {running ? 'Nothing dropped yet.' : 'Nothing was dropped on this run.'}
      </p>
    );
  }

  return (
    <ol>
      {steps.map((node) => (
        <Step key={node.node_id} node={node} onSelect={onSelectNode} />
      ))}
    </ol>
  );
}

function Step({ node, onSelect }: { node: DroppedNode; onSelect?: (nodeId: string) => void }) {
  const decided = node.leads_in > 0 ? node.leads_in : node.dropped + node.leads_out;
  const share = decided > 0 ? Math.round((node.dropped / decided) * 100) : 0;
  const heading = (
    <>
      <span className="font-medium text-ink">{node.title}</span>
      <span className="text-ink-muted">
        {' '}
        · dropped {num(node.dropped)}
        {decided > 0 ? ` of ${num(decided)}` : ''}
        {share > 0 ? ` (${share}%)` : ''}
      </span>
    </>
  );

  return (
    <li className="border-b border-line last:border-b-0">
      <div className="flex items-center gap-3 px-4 py-2 sm:px-6">
        <Badge tone={toneFor(node.status)} dot={node.status === 'running'}>
          {node.status}
        </Badge>
        {onSelect ? (
          <button
            onClick={() => onSelect(node.node_id)}
            className="group flex min-w-0 flex-1 items-center gap-1 text-left text-xs hover:text-ink"
          >
            <span className="min-w-0 truncate">{heading}</span>
            <ChevronRight
              size={12}
              className="shrink-0 text-ink-subtle opacity-0 transition-opacity group-hover:opacity-100"
            />
          </button>
        ) : (
          <span className="min-w-0 flex-1 truncate text-xs">{heading}</span>
        )}
        {/* A step that drops most of what it sees is the one to look at first. */}
        <span
          className={cx(
            'shrink-0 font-mono text-[10px] tabular-nums',
            share >= 70 ? 'text-critical' : share >= 40 ? 'text-caution' : 'text-ink-subtle',
          )}
        >
          {node.dropped > 0 ? `−${num(node.dropped)}` : ''}
        </span>
      </div>

      {node.reasons.length > 0 && (
        <ul className="space-y-1.5 px-4 pb-2.5 sm:px-6">
          {node.reasons.map((reason) => (
            <li key={reason.reason} className="grid grid-cols-[auto_1fr] items-baseline gap-x-3">
              <span className="font-mono text-[10px] tabular-nums text-ink-subtle">
                {num(reason.count)}
              </span>
              <span className="min-w-0 text-xs">
                <span className="text-ink">{reason.label}</span>
                {reason.examples.length > 0 && (
                  <span className="text-ink-subtle">
                    {' '}
                    · {reason.examples.map((lead) => leadLabel(lead).primary).join(', ')}
                    {reason.count > reason.examples.length
                      ? ` and ${num(reason.count - reason.examples.length)} more`
                      : ''}
                  </span>
                )}
                {reason.examples[0]?.drop_detail && (
                  <span className="block truncate text-[11px] text-ink-subtle">
                    {reason.examples[0].drop_detail}
                  </span>
                )}
              </span>
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}

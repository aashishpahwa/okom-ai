/**
 * The library of steps you can add to a campaign.
 *
 * Driven entirely by the node registry the API returns, so a capability added on the
 * server appears here with its title, description and price without a frontend change —
 * which is the point of the registry in the first place.
 *
 * Drag onto the canvas to place a step exactly, or click to drop one in the middle. Both,
 * because dragging is precise and clicking is faster, and n8n-style editors that only
 * support dragging are miserable on a trackpad.
 */
import { useMemo, useState } from 'react';
import { Search, X } from 'lucide-react';
import type { NodeKind } from '@/lib/api';
import { CATEGORY_META, CATEGORY_ORDER, iconFor } from '@/lib/nodes';
import { num } from '@/lib/format';

export const DRAG_MIME = 'application/x-okom-node-kind';

export function NodePalette({
  kinds,
  onAdd,
  onClose,
}: {
  kinds: NodeKind[];
  onAdd: (kind: NodeKind) => void;
  onClose: () => void;
}) {
  const [query, setQuery] = useState('');

  const grouped = useMemo(() => {
    const needle = query.trim().toLowerCase();
    const matches = kinds.filter((kind) =>
      needle
        ? `${kind.title} ${kind.description} ${kind.kind}`.toLowerCase().includes(needle)
        : true,
    );
    return CATEGORY_ORDER.map((category) => ({
      category,
      items: matches.filter((kind) => kind.category === category),
    })).filter((group) => group.items.length > 0);
  }, [kinds, query]);

  return (
    <aside className="flex w-full shrink-0 flex-col border-r border-line bg-surface lg:w-[264px]">
      <div className="flex items-center gap-2 border-b border-line px-3 py-2.5">
        <Search size={14} className="shrink-0 text-ink-subtle" />
        <input
          value={query}
          autoFocus
          onChange={(event) => setQuery(event.target.value)}
          placeholder="Search steps"
          aria-label="Search steps"
          className="min-w-0 flex-1 bg-transparent text-sm text-ink placeholder:text-ink-subtle focus:outline-none"
        />
        <button
          onClick={onClose}
          aria-label="Close step library"
          className="shrink-0 text-ink-subtle hover:text-ink"
        >
          <X size={15} />
        </button>
      </div>

      <div className="flex-1 overflow-auto p-2.5">
        {grouped.length === 0 && (
          <p className="px-1 py-6 text-center text-xs text-ink-subtle">
            No step matches “{query}”.
          </p>
        )}

        {grouped.map(({ category, items }) => {
          const meta = CATEGORY_META[category];
          return (
            <section key={category} className="mb-4 last:mb-0">
              <div className="mb-1.5 flex items-baseline gap-2 px-1">
                <span className="font-mono text-[10px] uppercase tracking-[0.14em] text-ink">
                  {meta.label}
                </span>
                <span className="truncate text-2xs text-ink-subtle">{meta.blurb}</span>
              </div>

              <div className="space-y-1">
                {items.map((kind) => {
                  const Icon = iconFor(kind.kind, kind.category);
                  return (
                  <button
                    key={kind.kind}
                    draggable
                    onDragStart={(event) => {
                      event.dataTransfer.setData(DRAG_MIME, kind.kind);
                      event.dataTransfer.effectAllowed = 'move';
                    }}
                    onClick={() => onAdd(kind)}
                    title={kind.description}
                    className="w-full cursor-grab rounded-xl border border-line bg-surface-sunken px-2.5 py-2 text-left transition-colors hover:border-line-strong active:cursor-grabbing"
                  >
                    <div className="flex items-center gap-2">
                      <Icon size={13} className="shrink-0 text-ink-muted" />
                      <span className="min-w-0 flex-1 truncate text-xs font-medium text-ink">
                        {kind.title}
                      </span>
                      <Price kind={kind} />
                    </div>
                    <p className="mt-1 line-clamp-2 text-2xs leading-relaxed text-ink-subtle">
                      {kind.description}
                    </p>
                  </button>
                  );
                })}
              </div>
            </section>
          );
        })}
      </div>

      <p className="border-t border-line px-3 py-2 text-2xs leading-relaxed text-ink-subtle">
        Drag onto the canvas, or click to drop one in. Connect steps by dragging from the
        dot beneath a card.
      </p>
    </aside>
  );
}

/**
 * What a step costs, in the unit that matters for it.
 *
 * Per-lead and flat pricing are genuinely different shapes — a node that costs 332 credits
 * per lead is 66,400 credits on a 200-lead campaign — so the label says which, rather than
 * printing one number that means different things on different cards.
 */
function Price({ kind }: { kind: NodeKind }) {
  if (kind.cost_per_lead > 0) {
    return (
      <span className="shrink-0 text-2xs text-ink-subtle">{num(kind.cost_per_lead)}/lead</span>
    );
  }
  if (kind.cost_flat > 0) {
    return <span className="shrink-0 text-2xs text-ink-subtle">{num(kind.cost_flat)} flat</span>;
  }
  return <span className="shrink-0 text-2xs text-ink-subtle">free</span>;
}

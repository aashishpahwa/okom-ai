/**
 * What the architect is doing while it designs.
 *
 * A design is up to eight model turns, most of a minute, and a spinner on a button for that
 * long reads as a hang. This lists each step the architect reports as it happens (it read
 * the step vocabulary, it drafted nine steps, a draft failed a check and is being revised)
 * with the current one timed, so a slow model call looks like work rather than a stall.
 * The wording comes from the server (`core/agents/architect.py`), once.
 */
import { useCallback, useEffect, useState } from 'react';
import { Check, RotateCcw } from 'lucide-react';
import type { DesignStep } from '@/lib/api';
import { iconFor } from '@/lib/nodes';
import { Spinner, cx } from '@/components/ui';

type TimedStep = DesignStep & { at: number };

export type DesignLog = { startedAt: number; steps: TimedStep[] };

/** One design request's steps: `begin` before it, `record` as they stream, `end` after. */
export function useDesignLog() {
  const [log, setLog] = useState<DesignLog | null>(null);
  const begin = useCallback(() => setLog({ startedAt: Date.now(), steps: [] }), []);
  const record = useCallback((step: DesignStep) => {
    setLog((current) => current && { ...current, steps: [...current.steps, { ...step, at: Date.now() }] });
  }, []);
  const end = useCallback(() => setLog(null), []);
  return { log, begin, record, end };
}

/**
 * Re-renders once a second while mounted. A clock, not a poll: it fetches nothing, so
 * usePoll's hidden-tab skip would buy nothing here.
 */
function useClock(): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);
  return now;
}

function duration(ms: number): string {
  const seconds = Math.max(0, Math.floor(ms / 1000));
  return seconds < 60 ? `${seconds}s` : `${Math.floor(seconds / 60)}m ${seconds % 60}s`;
}

export function DesignProgress({
  log,
  pending = 'Starting',
  className,
}: {
  log: DesignLog;
  /** The line shown before the architect has reported anything. */
  pending?: string;
  className?: string;
}) {
  const now = useClock();
  const last = log.steps[log.steps.length - 1];
  const finished = log.steps.filter((step) => step.stage !== 'thinking');
  // Only the newest draft is spelled out; an earlier one that failed a check stays a line.
  const draft = [...finished].reverse().find((step) => step.stage === 'drafted' && step.nodes?.length);
  const current = !last ? { message: pending, at: log.startedAt } : last.stage === 'thinking' ? last : null;

  return (
    <div className={cx('rounded-2xl border border-line bg-surface-sunken px-4 py-3', className)}>
      <div className="mb-2 flex items-center justify-between font-mono text-2xs uppercase tracking-widest text-ink-subtle">
        <span>The agent is designing</span>
        <span aria-hidden>{duration(now - log.startedAt)}</span>
      </div>

      <ol className="space-y-1.5 text-xs" aria-live="polite">
        {finished.map((step, index) => (
          <li key={`${step.at}-${index}`} className="text-ink-muted">
            <div className="flex items-start gap-2">
              {step.ok === false ? (
                <RotateCcw size={12} className="mt-0.5 shrink-0 text-ink-subtle" aria-hidden />
              ) : (
                <Check size={12} className="mt-0.5 shrink-0 text-ink" aria-hidden />
              )}
              <span>{step.message}</span>
            </div>

            {step === draft && (
              <ol className="ml-1.5 mt-1.5 space-y-1 border-l border-line pl-3.5">
                {draft.nodes!.map((node, position) => {
                  const Icon = iconFor(node.kind, node.category);
                  return (
                    <li key={node.id || position} className="flex min-w-0 items-center gap-2 text-ink">
                      <span className="w-4 shrink-0 font-mono text-2xs text-ink-subtle">
                        {String(position + 1).padStart(2, '0')}
                      </span>
                      <Icon size={12} className="shrink-0 text-ink-subtle" aria-hidden />
                      <span className="truncate">{node.title}</span>
                    </li>
                  );
                })}
              </ol>
            )}
          </li>
        ))}

        {current && (
          <li className="flex items-center gap-2 text-ink">
            <Spinner size={12} className="shrink-0" />
            <span>{current.message}</span>
            <span className="font-mono text-2xs text-ink-subtle" aria-hidden>
              {duration(now - current.at)}
            </span>
          </li>
        )}
      </ol>
    </div>
  );
}

/**
 * The follow-up sequence, with what each step actually achieved.
 *
 * The blueprint already says a sequence has three steps. That is not the useful fact. The
 * useful fact is that step two has gone to 180 people and pulled four replies while step
 * three has pulled none — which is the difference between a sequence you keep and one you
 * cut. Those numbers were in `messages` all along.
 *
 * Read-only by design: the steps are authored by the architect agent from the campaign
 * brief, so the way to change them is to tell the agent, not to hand-edit a prompt here
 * and have the next blueprint version silently overwrite it.
 */
import { ArrowDown, Clock, Mail, MailCheck, MailOpen, Sparkles } from 'lucide-react';
import { api } from '@/lib/api';
import { useQuery } from '@/lib/useApi';
import { num, pct } from '@/lib/format';
import {
  Badge,
  Button,
  Card,
  EmptyState,
  ErrorNote,
  Meter,
  Skeleton,
  cx,
} from '@/components/ui';

export function SequenceView({
  workspaceId,
  campaignId,
  onPreview,
}: {
  workspaceId: string;
  campaignId: string;
  onPreview: () => void;
}) {
  const sequences = useQuery(
    () => api.campaignSequences(workspaceId, campaignId),
    [workspaceId, campaignId],
  );

  if (sequences.initial) {
    return (
      <div className="mx-auto max-w-3xl space-y-3">
        {Array.from({ length: 3 }).map((_, index) => (
          <Skeleton key={index} className="h-28 rounded-xl" />
        ))}
      </div>
    );
  }

  if (sequences.error) {
    return <ErrorNote onRetry={() => void sequences.refetch()}>{sequences.error}</ErrorNote>;
  }

  const data = sequences.data ?? [];

  if (data.length === 0) {
    return (
      <EmptyState
        icon={<Mail size={18} />}
        title="No sequence yet"
        description="A sequence is created when the campaign runs an enrol step. Ask the architect for follow-up emails and it will add one to the flow."
      />
    );
  }

  return (
    <div className="mx-auto max-w-3xl space-y-8">
      {data.map((sequence) => (
        <section key={sequence.id} className="space-y-3">
          <div className="flex flex-wrap items-start justify-between gap-3">
            <div className="min-w-0">
              <h2 className="text-sm font-semibold text-ink">
                {sequence.name || 'Follow-up sequence'}
              </h2>
              <p className="mt-0.5 text-xs text-ink-muted">
                {sequence.mailbox_email
                  ? `Sending from ${sequence.mailbox_email}${
                      sequence.mailbox_is_fallback ? ' (workspace fallback)' : ''
                    }`
                  : 'No active mailbox. Connect one in Settings'}
              </p>
            </div>
            <Button size="sm" icon={<Sparkles size={14} />} onClick={onPreview}>
              Preview an email
            </Button>
          </div>

          <div className="flex flex-wrap gap-2 text-xs">
            {sequence.enrolled.total === 0 && <Badge tone="neutral">No leads enrolled</Badge>}
            {sequence.enrolled.active > 0 && (
              <Badge tone="brand">{num(sequence.enrolled.active)} sending or scheduled</Badge>
            )}
            {sequence.enrolled.held > 0 && (
              <Badge tone="waiting">{num(sequence.enrolled.held)} waiting for your yes</Badge>
            )}
            {sequence.enrolled.completed > 0 && (
              <Badge tone="positive">{num(sequence.enrolled.completed)} completed</Badge>
            )}
            {sequence.enrolled.replied > 0 && (
              <Badge tone="positive">{num(sequence.enrolled.replied)} replied</Badge>
            )}
            {sequence.enrolled.bounced > 0 && (
              <Badge tone="critical">{num(sequence.enrolled.bounced)} bounced</Badge>
            )}
            {sequence.enrolled.unsubscribed > 0 && (
              <Badge tone="neutral">{num(sequence.enrolled.unsubscribed)} unsubscribed</Badge>
            )}
            {sequence.enrolled.failed > 0 && (
              <Badge tone="critical">{num(sequence.enrolled.failed)} failed</Badge>
            )}
            {(sequence.enrolled.declined ?? 0) > 0 && (
              <Badge tone="neutral">{num(sequence.enrolled.declined ?? 0)} declined</Badge>
            )}
          </div>

          <ol className="space-y-0">
            {sequence.steps.map((step, index) => (
              <li key={step.step_number}>
                {index > 0 && (
                  <div className="flex items-center gap-2 py-2 pl-4 text-2xs text-ink-subtle">
                    <ArrowDown size={12} />
                    <Clock size={12} />
                    {step.delay_days === 0
                      ? 'immediately after'
                      : `wait ${step.delay_days} day${step.delay_days === 1 ? '' : 's'}`}
                  </div>
                )}

                <Card className="p-4">
                  <div className="flex flex-wrap items-start justify-between gap-3">
                    <div className="min-w-0">
                      <div className="flex items-center gap-2">
                        <span className="flex h-5 w-5 items-center justify-center rounded-full bg-surface-hover text-2xs font-medium text-ink-muted">
                          {step.step_number}
                        </span>
                        <span className="truncate text-sm font-medium text-ink">
                          {step.label || `Email ${step.step_number}`}
                        </span>
                      </div>
                      {step.subject_hint && (
                        <p className="mt-1.5 text-xs text-ink-muted">
                          Subject direction: {step.subject_hint}
                        </p>
                      )}
                    </div>

                    {step.sent > 0 && (
                      <div className="flex shrink-0 gap-4 text-xs">
                        <StepMetric icon={<Mail size={12} />} label="Sent" value={num(step.sent)} />
                        <StepMetric
                          icon={<MailOpen size={12} />}
                          label="Opened"
                          value={pct((step.opened / step.sent) * 100)}
                        />
                        <StepMetric
                          icon={<MailCheck size={12} />}
                          label="Replied"
                          value={pct((step.replied / step.sent) * 100)}
                          tone="positive"
                        />
                      </div>
                    )}
                  </div>

                  {step.prompt && (
                    <p className="mt-3 whitespace-pre-wrap border-t border-line pt-3 text-xs leading-relaxed text-ink-muted">
                      {step.prompt}
                    </p>
                  )}

                  {step.sent > 0 && (
                    <Meter
                      className="mt-3"
                      value={step.replied}
                      max={Math.max(1, step.sent)}
                      tone="positive"
                    />
                  )}
                </Card>
              </li>
            ))}
          </ol>

          <p className="text-2xs leading-relaxed text-ink-subtle">
            Every email is written per recipient at send time from this instruction plus that
            lead's researched fields. There is no shared template to drift out of date.
          </p>
        </section>
      ))}
    </div>
  );
}

function StepMetric({
  icon,
  label,
  value,
  tone = 'neutral',
}: {
  icon: React.ReactNode;
  label: string;
  value: string;
  tone?: 'neutral' | 'positive';
}) {
  return (
    <div className="text-right">
      <div className="flex items-center justify-end gap-1 text-2xs text-ink-subtle">
        {icon} {label}
      </div>
      <div className={cx('mt-0.5 font-medium', tone === 'positive' ? 'text-positive' : 'text-ink')}>
        {value}
      </div>
    </div>
  );
}

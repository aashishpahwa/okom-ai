/**
 * Read the email a lead would actually receive, before anyone receives it.
 *
 * This runs the real writer against a real lead, so it costs credits and takes a moment.
 * That is deliberate: a preview that skipped the model would tell you nothing about what
 * the model writes, which is the only question worth asking here.
 *
 * Defaults to a random lead. The first lead is the one you have already read, and it is
 * rarely the one that exposes a bad template.
 */
import { useCallback, useEffect, useState } from 'react';
import { Mail, RefreshCw, Send, UserCheck, X } from 'lucide-react';
import {
  api,
  ApiError,
  type EmailPreview as Preview,
  type SendingStatus,
} from '@/lib/api';
import { ErrorNote, Spinner } from '@/components/ui';

export function EmailPreviewPanel({
  workspaceId,
  campaignId,
  onClose,
  onReview,
  onSendingStarted,
}: {
  workspaceId: string;
  campaignId: string;
  onClose: () => void;
  /** Takes the person to the send review, where held people are approved one by one. */
  onReview?: () => void;
  onSendingStarted?: () => void;
}) {
  const [preview, setPreview] = useState<Preview | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [step, setStep] = useState(1);
  const [sending, setSending] = useState<SendingStatus | null>(null);
  const [starting, setStarting] = useState(false);
  const [confirming, setConfirming] = useState(false);

  const draft = useCallback(
    async (which: number) => {
      setLoading(true);
      setError(null);
      try {
        setPreview(await api.previewEmail(workspaceId, campaignId, { step: which }));
      } catch (e) {
        setError(e instanceof ApiError ? e.message : 'Could not draft a preview.');
        setPreview(null);
      } finally {
        setLoading(false);
      }
    },
    [workspaceId, campaignId],
  );

  useEffect(() => {
    void draft(step);
  }, [draft, step]);

  const refreshSending = useCallback(async () => {
    try {
      setSending(await api.sendingStatus(workspaceId, campaignId));
    } catch {
      setSending(null);
    }
  }, [workspaceId, campaignId]);

  useEffect(() => {
    void refreshSending();
  }, [refreshSending]);

  // Escape closes, and the page behind stops scrolling. Both were missing, which made
  // this panel feel like a page that had gone wrong rather than a dialog.
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => event.key === 'Escape' && onClose();
    document.addEventListener('keydown', onKey);
    const overflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    return () => {
      document.removeEventListener('keydown', onKey);
      document.body.style.overflow = overflow;
    };
  }, [onClose]);

  const sendAction = sendingAction(sending);

  async function sendAgain() {
    setStarting(true);
    setError(null);
    try {
      await api.restartSending(workspaceId, campaignId);
      setConfirming(false);
      await refreshSending();
      onSendingStarted?.();
    } catch (e) {
      setError(e instanceof ApiError ? e.message : 'Could not send this sequence again.');
    } finally {
      setStarting(false);
    }
  }

  const total = preview?.step.total ?? 1;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-4 sm:p-6"
      role="dialog"
      aria-modal="true"
      aria-label="Sample email"
    >
      <div className="absolute inset-0 animate-fade-in bg-black/60 backdrop-blur-[2px]" onClick={onClose} />
      <div className="relative flex max-h-full w-full max-w-2xl animate-scale-in flex-col rounded-xl border border-line bg-surface shadow-overlay">
        <header className="flex items-center justify-between gap-3 p-4 border-b border-line">
          <div className="flex items-center gap-2 min-w-0">
            <Mail size={15} className="text-ink-subtle shrink-0" />
            <h2 className="text-sm font-medium text-ink">Sample email</h2>
            {preview && (
              <span className="text-xs text-ink-subtle truncate">
                to {String(preview.lead.domain ?? preview.lead.email ?? '')}
              </span>
            )}
          </div>
          <button onClick={onClose} className="text-ink-subtle hover:text-ink" aria-label="Close">
            <X size={16} />
          </button>
        </header>

        <div className="flex items-center gap-2 px-4 py-2.5 border-b border-line">
          {Array.from({ length: total }, (_, i) => i + 1).map((n) => (
            <button
              key={n}
              onClick={() => setStep(n)}
              className={`px-2 py-1 text-xs rounded ${
                step === n ? 'bg-surface-hover text-ink' : 'text-ink-subtle hover:text-ink-muted'
              }`}
            >
              Step {n}
            </button>
          ))}
          <button
            onClick={() => void draft(step)}
            disabled={loading}
            className="ml-auto flex items-center gap-1.5 px-2 py-1 text-xs text-ink-muted hover:text-ink disabled:opacity-50"
            // Re-drafting picks another random lead, which is how you spot a template that
            // only reads well for one of them.
            title="Draft again for a different lead"
          >
            <RefreshCw size={12} className={loading ? 'animate-spin' : ''} />
            Another lead
          </button>
        </div>

        <div className="flex-1 overflow-auto p-4">
          {error && <ErrorNote>{error}</ErrorNote>}

          {loading && !preview && (
            <div className="flex items-center justify-center py-16">
              <Spinner size={18} />
            </div>
          )}

          {preview && (
            <article className="rounded border border-line bg-surface/40">
              <div className="px-4 py-3 border-b border-line">
                <p className="text-[11px] text-ink-subtle">Subject</p>
                <p className="text-sm text-ink">{preview.subject}</p>
              </div>
              <div
                className="px-4 py-3 text-sm text-ink-muted [&_a]:text-ink [&_a]:underline [&_p]:mb-3"
                // Our own writer produced this and the API sanitises it; rendering it is
                // the only way to see what the recipient sees.
                dangerouslySetInnerHTML={{ __html: preview.body_html }}
              />
              <footer className="px-4 py-2 border-t border-line flex gap-4">
                <span className="text-[11px] text-ink-subtle">{preview.words} words</span>
                {preview.sender_name && (
                  <span className="text-[11px] text-ink-subtle">from {preview.sender_name}</span>
                )}
              </footer>
            </article>
          )}
        </div>

        <footer className="p-4 border-t border-line flex items-center justify-between gap-3">
          <p className="text-xs text-ink-subtle">
            {sendingSummary(sending)}
            {sending && sendAction === 'restart' && !sending.has_mailbox &&
              ' Connect an active mailbox in Settings first.'}
          </p>
          {/*
            Held people are not started from here. This button used to email every one of
            them at once, next to a preview of one person's email; now it points at the send
            review, where each of them gets a yes or a no. Sending a finished sequence again
            keeps its two steps, because it is the other action here that cannot be undone.
          */}
          {sendAction === 'review' ? (
            <button
              onClick={onReview ?? onClose}
              className="btn-primary h-8 shrink-0 px-2.5 text-xs"
            >
              <UserCheck size={12} />
              Approve who gets it
            </button>
          ) : sendAction === 'restart' && confirming ? (
            <div className="flex shrink-0 items-center gap-2">
              <button
                onClick={() => setConfirming(false)}
                disabled={starting}
                className="btn-ghost h-8 px-2.5 text-xs"
              >
                Cancel
              </button>
              <button
                onClick={() => void sendAgain()}
                disabled={starting}
                className="btn-primary h-8 px-2.5 text-xs"
              >
                {starting ? <Spinner size={12} /> : <Send size={12} />}
                {`Yes, email ${sending?.completed} ${sending?.completed === 1 ? 'person' : 'people'} again`}
              </button>
            </div>
          ) : sendAction === 'restart' ? (
            <button
              onClick={() => setConfirming(true)}
              disabled={!sending?.has_mailbox}
              className="btn-primary h-8 shrink-0 px-2.5 text-xs"
            >
              <Send size={12} />
              Send again
            </button>
          ) : null}
        </footer>
      </div>
    </div>
  );
}

/**
 * What the preview may offer. Held people go through the send review, a yes or a no
 * each, so the preview only points there; it never starts them itself.
 */
export function sendingAction(status: SendingStatus | null): 'review' | 'restart' | null {
  if (!status || status.total === 0) return null;
  if (status.paused > 0) return 'review';
  // A declined person was never in the sequence, so they neither count toward "all
  // completed" nor stand in its way.
  const live = status.total - (status.declined ?? 0);
  if (live > 0 && status.completed === live) return 'restart';
  return null;
}

export function sendingSummary(status: SendingStatus | null): string {
  if (!status) return '';
  if (status.total === 0) return 'No leads are enrolled yet.';
  const declined = status.declined ?? 0;
  const live = status.total - declined;
  if (live > 0 && status.paused === live) {
    return `All ${live} enrolled lead${live === 1 ? ' is' : 's are'} waiting for your approval.`;
  }
  if (status.active > 0) {
    const waiting = status.paused > 0 ? ` ${status.paused} more waiting for your approval.` : '';
    return `${status.active} lead${status.active === 1 ? ' is' : 's are'} sending or scheduled.${waiting}`;
  }
  if (live > 0 && status.completed === live) {
    return `All ${live} enrolled lead${live === 1 ? ' has' : 's have'} completed the sequence.`;
  }

  const parts = [
    status.completed > 0 && `${status.completed} completed`,
    status.replied > 0 && `${status.replied} replied`,
    status.bounced > 0 && `${status.bounced} bounced`,
    status.unsubscribed > 0 && `${status.unsubscribed} unsubscribed`,
    status.failed > 0 && `${status.failed} failed`,
    declined > 0 && `${declined} declined`,
    status.paused > 0 && `${status.paused} waiting for your approval`,
  ].filter(Boolean);
  return `${parts.join(' · ')}.`;
}

/**
 * A drafted reply waiting for a person.
 *
 * Same shape as the human_review gate in ApprovalPanel: loud, editable, and biased
 * towards "yes, send it". The text is editable in place because the common correction is
 * one sentence, and a round trip through a mail client loses the threading headers that
 * make the reply land under the original.
 */
import { useState } from 'react';
import { Check, Clock, Send, X } from 'lucide-react';
import { api, ApiError, type ReplyDraft } from '@/lib/api';
import { labelText, labelTone } from '@/lib/replies';
import { Badge, ErrorNote, Spinner } from '@/components/ui';

export function ReplyDraftPanel({
  workspaceId,
  draft,
  onResolved,
}: {
  workspaceId: string;
  draft: ReplyDraft;
  onResolved: () => Promise<unknown>;
}) {
  const [subject, setSubject] = useState(draft.payload.subject);
  const [body, setBody] = useState(htmlToText(draft.payload.body_html));
  const [busy, setBusy] = useState<'send' | 'discard' | null>(null);
  const [error, setError] = useState<string | null>(null);

  const edited = subject !== draft.payload.subject || body !== htmlToText(draft.payload.body_html);

  async function resolve(approve: boolean) {
    setBusy(approve ? 'send' : 'discard');
    setError(null);
    try {
      await api.resolveReplyDraft(workspaceId, draft.id, {
        approve,
        subject: edited ? subject : undefined,
        body_html: edited ? textToHtml(body) : undefined,
      });
      await onResolved();
    } catch (err) {
      setError(err instanceof ApiError ? err.message : 'Could not save your choice');
      setBusy(null);
    }
  }

  return (
    <div
      className="card"
      style={{ borderColor: 'var(--caution-soft)', background: 'var(--caution-soft)' }}
    >
      <div className="flex items-start gap-3 border-b border-line p-4">
        <Send size={17} className="mt-0.5 shrink-0 text-caution" />
        <div className="min-w-0 flex-1">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm font-medium text-ink">Drafted reply</span>
            <Badge tone={labelTone(draft.payload.label)}>{labelText(draft.payload.label)}</Badge>
          </div>
          <p className="mt-0.5 text-xs text-ink-muted">{draft.instructions}</p>
        </div>
        <div className="shrink-0 text-2xs text-ink-subtle">
          {draft.payload.words} words
        </div>
      </div>

      <div className="space-y-3 p-4">
        <label className="label" htmlFor={`draft-subject-${draft.id}`}>
          Subject
        </label>
        <input
          id={`draft-subject-${draft.id}`}
          className="input"
          value={subject}
          onChange={(event) => setSubject(event.target.value)}
        />
        <label className="label" htmlFor={`draft-body-${draft.id}`}>
          Reply
        </label>
        <textarea
          id={`draft-body-${draft.id}`}
          className="input min-h-[180px] resize-y font-sans leading-relaxed"
          value={body}
          onChange={(event) => setBody(event.target.value)}
        />

        {draft.payload.meeting_slots.length > 0 && (
          <div className="flex flex-wrap items-center gap-2 text-2xs text-ink-subtle">
            <Clock size={12} />
            <span>Times offered, inside your sending window:</span>
            {draft.payload.meeting_slots.map((slot) => (
              <span key={slot} className="rounded-full bg-surface px-2 py-0.5 text-ink-muted">
                {slot}
              </span>
            ))}
          </div>
        )}
        {draft.payload.objection_answered && draft.payload.objection_answered !== 'none' && (
          <p className="text-2xs text-ink-subtle">
            Answers: &ldquo;{draft.payload.objection_answered}&rdquo;
          </p>
        )}
      </div>

      {error && (
        <div className="px-4 pb-3">
          <ErrorNote>{error}</ErrorNote>
        </div>
      )}

      <div className="flex items-center gap-2 border-t border-line p-3">
        <button
          className="btn-primary"
          onClick={() => void resolve(true)}
          disabled={busy !== null || !subject.trim() || !body.trim()}
        >
          {busy === 'send' ? <Spinner size={14} /> : <Check size={14} />}
          {edited ? 'Send my edit' : 'Send'}
        </button>
        <button className="btn-ghost" onClick={() => void resolve(false)} disabled={busy !== null}>
          {busy === 'discard' ? <Spinner size={14} /> : <X size={14} />}
          Discard
        </button>
        <span className="ml-auto text-2xs text-ink-subtle">
          Goes out in the next sending tick, inside your window and daily cap.
        </span>
      </div>
    </div>
  );
}

/** Paragraph HTML to editable text: one blank line between paragraphs. */
export function htmlToText(html: string): string {
  if (!html) return '';
  const parsed = new DOMParser().parseFromString(html, 'text/html');
  const paragraphs = Array.from(parsed.body.querySelectorAll('p')).map((p) =>
    (p.textContent || '').trim(),
  );
  if (paragraphs.length === 0) return (parsed.body.textContent || '').trim();
  return paragraphs.filter(Boolean).join('\n\n');
}

/** Editable text back to the paragraph HTML the sender expects. Escapes, never trusts. */
export function textToHtml(text: string): string {
  return text
    .split(/\n{2,}/)
    .map((paragraph) => paragraph.trim())
    .filter(Boolean)
    .map((paragraph) => `<p>${escapeHtml(paragraph).replace(/\n/g, ' ')}</p>`)
    .join('');
}

function escapeHtml(value: string): string {
  return value
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

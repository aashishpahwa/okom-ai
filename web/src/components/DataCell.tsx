/**
 * One jsonb value in a table cell.
 *
 * Lead data is whatever the agent gathered: a sentence, a URL, a number, a nested
 * object of evidence. A cell that calls `String()` on that shows `[object Object]` for
 * the evidence and dead text for the URL, which is the one value in the row the person
 * most wants to open. This renders a link for a URL and the formatter's text for
 * anything else, and stops the click so the row underneath does not toggle.
 */
import { ExternalLink } from 'lucide-react';
import { cellValue } from '@/lib/format';

const URL_RE = /^https?:\/\/\S+$/i;

export function isUrl(value: unknown): value is string {
  return typeof value === 'string' && URL_RE.test(value.trim());
}

/** `linkedin.com/posts/acme_ai-training…` rather than the whole address. */
export function shortUrl(url: string, limit = 48): string {
  const bare = url.trim().replace(/^https?:\/\/(www\.)?/i, '').replace(/\/$/, '');
  return bare.length <= limit ? bare : `${bare.slice(0, limit - 1)}…`;
}

export function DataCell({ value }: { value: unknown }) {
  if (isUrl(value)) {
    const href = value.trim();
    return (
      <a
        href={href}
        target="_blank"
        rel="noreferrer noopener"
        title={href}
        onClick={(event) => event.stopPropagation()}
        className="inline-flex max-w-full items-center gap-1 text-ink underline decoration-line underline-offset-2 hover:decoration-ink"
      >
        <span className="truncate">{shortUrl(href)}</span>
        <ExternalLink size={11} className="shrink-0 text-ink-subtle" />
      </a>
    );
  }
  const text = cellValue(value);
  return <span title={text.length > 60 ? text : undefined}>{text}</span>;
}

/**
 * Display formatting.
 *
 * Centralised because the same number was being rendered three ways on three screens.
 * A metric that reads "1,240" in one panel and "1240" in the next looks like two different
 * numbers at a glance.
 */

/** 1240 → "1,240". Compact above ten thousand, so a stat tile never wraps. */
export function num(value: number | null | undefined): string {
  if (value === null || value === undefined || Number.isNaN(value)) return '0';
  if (Math.abs(value) >= 10_000) {
    return new Intl.NumberFormat(undefined, {
      notation: 'compact',
      maximumFractionDigits: 1,
    }).format(value);
  }
  return value.toLocaleString();
}

/** Always the exact figure, for tooltips and table cells where precision matters. */
export function exact(value: number | null | undefined): string {
  return (value ?? 0).toLocaleString();
}

export function pct(value: number | null | undefined): string {
  return `${(value ?? 0).toFixed(value && value % 1 !== 0 ? 1 : 0)}%`;
}

/** "3m ago", "yesterday", "12 Mar". Absolute past a week: "6 days ago" is harder to read. */
export function relativeTime(input: string | Date | null | undefined): string {
  if (!input) return '';
  const date = typeof input === 'string' ? new Date(input) : input;
  if (Number.isNaN(date.getTime())) return '';

  const seconds = Math.round((Date.now() - date.getTime()) / 1000);
  if (seconds < 45) return 'just now';
  if (seconds < 90) return 'a minute ago';

  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes}m ago`;

  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours}h ago`;
  if (hours < 48) return 'yesterday';

  const days = Math.round(hours / 24);
  if (days < 7) return `${days}d ago`;

  return date.toLocaleDateString(undefined, {
    day: 'numeric',
    month: 'short',
    year: date.getFullYear() === new Date().getFullYear() ? undefined : 'numeric',
  });
}

export function dateTime(input: string | Date | null | undefined): string {
  if (!input) return '';
  const date = typeof input === 'string' ? new Date(input) : input;
  if (Number.isNaN(date.getTime())) return '';
  return date.toLocaleString(undefined, {
    day: 'numeric',
    month: 'short',
    hour: '2-digit',
    minute: '2-digit',
  });
}

/** "awaiting_review" → "Awaiting review". Agent-defined keys arrive in snake_case. */
export function humanise(value: string): string {
  if (!value) return '';
  const spaced = value.replace(/_/g, ' ');
  return spaced.charAt(0).toUpperCase() + spaced.slice(1);
}

/**
 * What a balance buys, in the one thing it is spent on. "500,000 credits" means nothing
 * to a person; "about 250 contacts" is a plan.
 */
export function contactsFor(credits: number, resultPrice: number): string {
  if (!resultPrice || resultPrice <= 0) return '';
  const contacts = Math.floor(Math.max(0, credits) / resultPrice);
  if (contacts === 0) return 'less than one contact';
  return `about ${num(contacts)} contact${contacts === 1 ? '' : 's'}`;
}

/**
 * A cell value from a lead's agent-defined jsonb blob.
 *
 * These columns are whatever the architect decided the campaign needed, so the renderer
 * has to cope with a string, a number, a list of tags or a nested object without knowing
 * which it will get.
 */
export function cellValue(value: unknown): string {
  if (value === null || value === undefined) return '';
  if (Array.isArray(value)) return value.map((v) => cellValue(v)).filter(Boolean).join(', ');
  // A nested object reads as its fields, not as JSON: `identity: a bank · location: Pune`.
  if (typeof value === 'object') {
    return Object.entries(value as Record<string, unknown>)
      .map(([key, inner]) => [key.replace(/_/g, ' '), cellValue(inner)])
      .filter(([, text]) => text)
      .map(([key, text]) => `${key}: ${text}`)
      .join(' · ');
  }
  if (typeof value === 'boolean') return value ? 'Yes' : 'No';
  return String(value);
}

/**
 * A stated lead target inside free text, e.g. "find 200 companies hiring for growth roles"
 * → 200. Lets the run dialog default to what the brief actually asked for instead of a
 * fixed number that ignores it.
 */
export function parseLeadCount(text: string | null | undefined): number | null {
  if (!text) return null;
  const match = text.match(
    /(\d[\d,]{0,6})\s*(?:leads?|companies|company|contacts?|prospects?|businesses?|accounts?|people)\b/i,
  );
  if (!match) return null;
  const value = Number(match[1].replace(/,/g, ''));
  if (!Number.isFinite(value) || value <= 0) return null;
  return Math.min(1000, Math.round(value));
}

/** Two-letter monogram for an avatar, from a name or an email. */
export function initials(input: string): string {
  const source = (input || '').trim();
  if (!source) return '?';
  const name = source.includes('@') ? source.split('@')[0] : source;
  const parts = name.split(/[\s._-]+/).filter(Boolean);
  if (parts.length >= 2) return (parts[0][0] + parts[1][0]).toUpperCase();
  return name.slice(0, 2).toUpperCase();
}

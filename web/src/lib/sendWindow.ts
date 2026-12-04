/**
 * The sending window, on the client side.
 *
 * Mirrors the rule in `core/mail/window.py`. The server stays the authority on when mail
 * actually goes out; this exists so the settings screen can say, in words, what the two
 * hour pickers just did. A user setting 20 to 04 needs to be told it crosses midnight
 * before they save it, not after their first overnight send.
 */

/** Every hour of the clock, as picker options: 0 → "00:00". */
export const HOURS = Array.from({ length: 24 }, (_, hour) => hour);

export function hourLabel(hour: number): string {
  return `${String(hour).padStart(2, '0')}:00`;
}

/** How many hours the window covers. 24 when the two hours are the same. */
export function windowSpan(start: number, end: number): number {
  const span = (((end - start) % 24) + 24) % 24;
  return span === 0 ? 24 : span;
}

export function crossesMidnight(start: number, end: number): boolean {
  return start > end;
}

export function isAllDay(start: number, end: number): boolean {
  return start === end;
}

/**
 * The window in one plain sentence, for the hint under the pickers.
 *
 * "Weekdays, 09:00 to 17:00. 8 hours a day."
 * "Every day, 20:00 to 04:00, crossing midnight. 8 hours a day."
 * "Weekdays, around the clock. 24 hours a day."
 */
export function describeWindow(start: number, end: number, weekends: boolean): string {
  const days = weekends ? 'Every day' : 'Weekdays';
  const span = windowSpan(start, end);
  const hours = `${span} ${span === 1 ? 'hour' : 'hours'} a day.`;

  if (isAllDay(start, end)) return `${days}, around the clock. ${hours}`;
  const range = `${hourLabel(start)} to ${hourLabel(end)}`;
  if (crossesMidnight(start, end)) return `${days}, ${range}, crossing midnight. ${hours}`;
  return `${days}, ${range}. ${hours}`;
}

/**
 * Every timezone the browser knows, newest engines first, with the shortlist as a floor.
 *
 * `Intl.supportedValuesOf` has been in every evergreen browser since 2022 but is missing
 * from older Safari and from some test environments, and a settings screen that silently
 * offers no zones is worse than one that offers sixteen.
 */
const FALLBACK_ZONES = [
  'UTC',
  'America/New_York',
  'America/Chicago',
  'America/Denver',
  'America/Los_Angeles',
  'America/Sao_Paulo',
  'Europe/London',
  'Europe/Dublin',
  'Europe/Berlin',
  'Europe/Paris',
  'Europe/Madrid',
  'Asia/Dubai',
  'Asia/Kolkata',
  'Asia/Singapore',
  'Asia/Tokyo',
  'Australia/Sydney',
];

export function allTimezones(): string[] {
  const supported = (
    Intl as unknown as { supportedValuesOf?: (key: string) => string[] }
  ).supportedValuesOf;
  try {
    const zones = supported?.('timeZone');
    if (zones && zones.length) return zones;
  } catch {
    // Fall through to the shortlist.
  }
  return FALLBACK_ZONES;
}

/** The browser's own zone, or UTC where it cannot be read. */
export function detectedTimezone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'UTC';
  } catch {
    return 'UTC';
  }
}

/**
 * The zone list to render: every known zone, with the saved and detected ones guaranteed
 * present. A workspace saved from another machine must not lose its zone just because
 * this browser does not list it.
 */
export function timezoneOptions(saved: string, detected: string): string[] {
  const zones = allTimezones();
  const missing = [detected, saved].filter((zone) => zone && !zones.includes(zone));
  return missing.length ? [...new Set([...missing, ...zones])] : zones;
}

/** "14:32" right now in that zone, so a picker can show the consequence of the choice. */
export function timeIn(zone: string, at: Date = new Date()): string {
  try {
    return new Intl.DateTimeFormat('en-GB', {
      hour: '2-digit',
      minute: '2-digit',
      hour12: false,
      timeZone: zone,
    }).format(at);
  } catch {
    return '';
  }
}

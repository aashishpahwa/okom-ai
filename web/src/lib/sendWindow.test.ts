import { describe, expect, it } from 'vitest';

import {
  crossesMidnight,
  describeWindow,
  hourLabel,
  isAllDay,
  timeIn,
  timezoneOptions,
  windowSpan,
} from './sendWindow';

describe('windowSpan', () => {
  it('measures a plain working day', () => {
    expect(windowSpan(9, 17)).toBe(8);
  });

  it('measures a window that crosses midnight', () => {
    expect(windowSpan(20, 4)).toBe(8);
  });

  it('reads two identical hours as the whole day, not as nothing', () => {
    expect(windowSpan(9, 9)).toBe(24);
    expect(windowSpan(0, 0)).toBe(24);
  });

  it('measures the shortest window there is', () => {
    expect(windowSpan(9, 10)).toBe(1);
  });
});

describe('describeWindow', () => {
  it('names the days and the range', () => {
    expect(describeWindow(9, 17, false)).toBe('Weekdays, 09:00 to 17:00. 8 hours a day.');
    expect(describeWindow(9, 17, true)).toBe('Every day, 09:00 to 17:00. 8 hours a day.');
  });

  it('says so when the window crosses midnight', () => {
    expect(describeWindow(20, 4, true)).toBe(
      'Every day, 20:00 to 04:00, crossing midnight. 8 hours a day.',
    );
    expect(crossesMidnight(20, 4)).toBe(true);
    expect(crossesMidnight(9, 17)).toBe(false);
  });

  it('says so when there is no window at all', () => {
    expect(describeWindow(0, 0, true)).toBe('Every day, around the clock. 24 hours a day.');
    expect(isAllDay(13, 13)).toBe(true);
  });

  it('keeps the hour singular when the window is one hour long', () => {
    expect(describeWindow(9, 10, false)).toBe('Weekdays, 09:00 to 10:00. 1 hour a day.');
  });
});

describe('hourLabel', () => {
  it('pads to a 24 hour clock', () => {
    expect(hourLabel(0)).toBe('00:00');
    expect(hourLabel(9)).toBe('09:00');
    expect(hourLabel(23)).toBe('23:00');
  });
});

describe('timezoneOptions', () => {
  it('offers far more than the old shortlist', () => {
    expect(timezoneOptions('UTC', 'UTC').length).toBeGreaterThan(100);
  });

  it('keeps a saved zone this browser does not list, rather than dropping it', () => {
    const zones = timezoneOptions('Mars/Olympus', 'Europe/London');

    expect(zones).toContain('Mars/Olympus');
    expect(zones).toContain('Europe/London');
    expect(zones.indexOf('Mars/Olympus')).toBeLessThan(zones.indexOf('Europe/London'));
  });

  it('does not duplicate a saved zone that is already listed', () => {
    const zones = timezoneOptions('Europe/London', 'Europe/London');

    expect(zones.filter((zone) => zone === 'Europe/London')).toHaveLength(1);
  });
});

describe('timeIn', () => {
  it('reads the same instant in two zones', () => {
    const noonUtc = new Date('2026-01-15T12:00:00Z');

    expect(timeIn('UTC', noonUtc)).toBe('12:00');
    expect(timeIn('Asia/Kolkata', noonUtc)).toBe('17:30');
  });

  it('returns nothing for a zone it cannot read, rather than throwing', () => {
    expect(timeIn('Mars/Olympus')).toBe('');
  });
});

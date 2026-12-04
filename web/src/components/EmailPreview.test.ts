import { describe, expect, it } from 'vitest';
import type { SendingStatus } from '@/lib/api';
import { sendingAction, sendingSummary } from './EmailPreview';

const base: SendingStatus = {
  total: 0,
  active: 0,
  paused: 0,
  completed: 0,
  replied: 0,
  bounced: 0,
  unsubscribed: 0,
  failed: 0,
  has_mailbox: true,
};

describe('sending lifecycle copy', () => {
  it.each([
    [base, 'No leads are enrolled yet.', null],
    [
      { ...base, total: 3, paused: 3 },
      'All 3 enrolled leads are waiting for your approval.',
      'review',
    ],
    [
      { ...base, total: 3, completed: 2, declined: 1 },
      'All 2 enrolled leads have completed the sequence.',
      'restart',
    ],
    [
      { ...base, total: 3, active: 3 },
      '3 leads are sending or scheduled.',
      null,
    ],
    [
      { ...base, total: 3, completed: 3 },
      'All 3 enrolled leads have completed the sequence.',
      'restart',
    ],
  ] as const)('describes the state without treating paused as the total', (state, copy, action) => {
    expect(sendingSummary(state)).toBe(copy);
    expect(sendingAction(state)).toBe(action);
  });

  it('reports terminal states instead of saying nothing is waiting', () => {
    const state = { ...base, total: 4, completed: 1, replied: 2, bounced: 1 };

    expect(sendingSummary(state)).toBe('1 completed · 2 replied · 1 bounced.');
    expect(sendingAction(state)).toBeNull();
  });
});

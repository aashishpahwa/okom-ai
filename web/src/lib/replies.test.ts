import { describe, expect, it } from 'vitest';
import {
  AUTO_SEND_LABELS,
  REPLY_LABELS,
  describeOutcome,
  escalationText,
  labelText,
  labelTone,
  replyState,
} from './replies';

describe('outcome sentences', () => {
  const base = { reply_label: null, reply_escalation: '', draft_id: null, reply_status: null };

  it('tells a first-time reader what to do in every state', () => {
    const states = [
      base,
      { ...base, reply_label: 'interested' as const, draft_id: 'a1' },
      { ...base, reply_label: 'interested' as const, reply_status: 'pending' },
      { ...base, reply_label: 'interested' as const, reply_status: 'sent' },
      { ...base, reply_label: 'interested' as const, reply_status: 'failed' },
      { ...base, reply_label: 'interested' as const, reply_escalation: 'legal' },
      { ...base, reply_escalation: 'budget' },
      ...REPLY_LABELS.map((label) => ({ ...base, reply_label: label })),
    ];
    for (const state of states) {
      const sentence = describeOutcome(state);
      expect(sentence.length).toBeGreaterThan(20);
      expect(sentence).not.toContain('—');
      expect(sentence.toLowerCase()).not.toMatch(/leverage|seamless/);
    }
  });

  it('never claims a draft was sent while it is still waiting', () => {
    expect(describeOutcome({ ...base, reply_label: 'objection', draft_id: 'a1' })).toContain(
      'Nothing goes out until you do',
    );
    expect(describeOutcome({ ...base, reply_label: 'objection', reply_status: 'sent' })).toContain(
      'has been sent',
    );
  });

  it('explains suppression for unsubscribes and bounces', () => {
    expect(describeOutcome({ ...base, reply_label: 'unsubscribe' })).toContain('suppression list');
    expect(describeOutcome({ ...base, reply_label: 'bounce' })).toContain('suppression list');
  });
});

describe('reply labels', () => {
  it('has copy and a tone for every label the API can return', () => {
    for (const label of REPLY_LABELS) {
      expect(labelText(label)).not.toBe('Not classified yet');
      expect(labelTone(label)).toBeTruthy();
    }
  });

  it('never celebrates an unsubscribe or a bounce', () => {
    expect(labelTone('unsubscribe')).toBe('critical');
    expect(labelTone('bounce')).toBe('critical');
    expect(labelTone('interested')).toBe('positive');
  });

  it('reads an unclassified reply as pending, not as a label', () => {
    expect(labelText(null)).toBe('Not classified yet');
    expect(labelTone(undefined)).toBe('neutral');
  });

  it('only offers auto-send for labels the agent drafts for', () => {
    expect(AUTO_SEND_LABELS.map((entry) => entry.label)).toEqual([
      'interested',
      'objection',
      'not_now',
    ]);
  });
});

describe('escalation copy', () => {
  it('explains each reason the agent stops', () => {
    for (const reason of ['legal', 'refund', 'anger', 'budget', 'credits', 'unmatched']) {
      expect(escalationText(reason)).not.toBe('');
      expect(escalationText(reason)).not.toContain('—');
    }
    expect(escalationText('')).toBe('');
    expect(escalationText('other')).toContain('other');
  });
});

describe('reply state', () => {
  const base = { reply_label: 'interested' as const, reply_escalation: '', draft_id: null, reply_status: null };

  it.each([
    [{ ...base, reply_status: 'sent' }, 'Replied'],
    [{ ...base, reply_status: 'pending' }, 'Reply scheduled'],
    [{ ...base, reply_status: 'failed' }, 'Reply failed'],
    [{ ...base, draft_id: 'a1' }, 'Draft ready'],
    [{ ...base, reply_escalation: 'legal' }, 'Needs you'],
  ])('%o reads as %s', (message, text) => {
    expect(replyState(message)?.text).toBe(text);
  });

  it('shows nothing for a reply that needs no action', () => {
    expect(replyState({ ...base, reply_label: 'out_of_office' })).toBeNull();
  });

  it('prefers the sent state over a stale draft flag', () => {
    expect(replyState({ ...base, draft_id: 'a1', reply_status: 'sent' })?.text).toBe('Replied');
  });
});

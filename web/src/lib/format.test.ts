import { describe, expect, it } from 'vitest';
import { parseLeadCount } from './format';

describe('parseLeadCount', () => {
  it('reads a stated count ahead of a recognised noun', () => {
    expect(parseLeadCount('Find 200 companies hiring for growth roles')).toBe(200);
    expect(parseLeadCount('reach out to 1,250 contacts this quarter')).toBe(1000);
    expect(parseLeadCount('Find 75 prospects in fintech')).toBe(75);
  });

  it('returns null when the brief states no count', () => {
    expect(parseLeadCount('Find B2B SaaS companies hiring for growth roles')).toBeNull();
    expect(parseLeadCount('')).toBeNull();
    expect(parseLeadCount(null)).toBeNull();
    expect(parseLeadCount(undefined)).toBeNull();
  });

  it('ignores a number with no matching noun nearby', () => {
    expect(parseLeadCount('Send the 3rd follow-up after 9 days')).toBeNull();
  });

  it('clamps to the backend limit of 1000', () => {
    expect(parseLeadCount('Find 5000 leads')).toBe(1000);
  });
});

describe('cellValue', () => {
  it('reads a nested object as its fields rather than JSON', async () => {
    const { cellValue } = await import('./format');
    expect(cellValue({ identity_evidence: 'A pharmacy', location: 'Pune', empty: '' })).toBe(
      'identity evidence: A pharmacy · location: Pune',
    );
    expect(cellValue(['a', { b: 1 }])).toBe('a, b: 1');
  });
});

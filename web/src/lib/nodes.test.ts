import { describe, expect, it } from 'vitest';
import type { Graph, Lead } from './api';
import { leadLabel, ordinals, summarise } from './nodes';

function lead(data: Record<string, unknown>, extra: Partial<Lead> = {}): Lead {
  return {
    id: 'l1',
    external_key: 'company-candidate:abc',
    email: '',
    stage: 'discovered',
    score: null,
    data,
    created_at: '2026-09-09T00:00:00Z',
    ...extra,
  };
}

describe('leadLabel', () => {
  it('names a company candidate by its name when the domain is still empty', () => {
    // Discovery writes empty strings for the fields the homepage step fills in later;
    // the old lookup took "" as an answer and rendered forty blank rows.
    const label = leadLabel(
      lead({ company_name: 'Tudip Technologies', domain: '', url: '', company_evidence: 'Hiring for AI upskilling' }),
    );
    expect(label.primary).toBe('Tudip Technologies');
    expect(label.secondary).toBe('Hiring for AI upskilling');
  });

  it('shows the domain under the name once it is resolved', () => {
    const label = leadLabel(lead({ organisation_name: 'Tudip', domain: 'tudip.com', title: 'About' }));
    expect(label).toEqual({ primary: 'Tudip', secondary: 'tudip.com' });
  });

  it('falls back to the host of a url, then the email, then the bare key', () => {
    expect(leadLabel(lead({ url: 'https://www.acme.test/blog/post' })).primary).toBe('acme.test');
    expect(leadLabel(lead({}, { email: 'sam@acme.test' })).primary).toBe('sam@acme.test');
    expect(leadLabel(lead({})).primary).toBe('abc');
  });
});

describe('ordinals', () => {
  it('numbers steps in reading order: top to bottom, then left to right', () => {
    const graph: Graph = {
      nodes: [
        { id: 'join', kind: 'k', config: {}, inputs: ['l', 'r'], position: { x: 200, y: 300 } },
        { id: 'r', kind: 'k', config: {}, inputs: ['top'], position: { x: 400, y: 150 } },
        { id: 'l', kind: 'k', config: {}, inputs: ['top'], position: { x: 0, y: 150 } },
        { id: 'top', kind: 'k', config: {}, inputs: [], position: { x: 200, y: 0 } },
      ],
    };
    expect(ordinals(graph.nodes)).toEqual({ top: 1, l: 2, r: 3, join: 4 });
  });
});

describe('summarise', () => {
  it('says what a step is set to do in one line', () => {
    expect(summarise('serp_discovery', { queries: ['b2b saas india'] })).toBe('b2b saas india');
    expect(summarise('serp_discovery', { queries: ['a', 'b', 'c'] })).toBe('3 searches');
    expect(summarise('company_discovery', { target_count: 50, adapters: ['jobs', 'funding'] })).toBe(
      '50 companies from 2 sources',
    );
    expect(summarise('enroll_sequence', { steps: [{ label: 'a' }, { label: 'b' }] })).toBe('2 emails');
    expect(summarise('research_entity', { fields: [{ key: 'ai_adoption_signal' }] })).toBe(
      'ai adoption signal',
    );
    expect(summarise('dedupe', {})).toBe('by domain');
    expect(summarise('scrape_page', {})).toBe('');
  });
});

describe('dropReason', () => {
  const dropped = (data: Record<string, unknown>): Lead => ({
    id: 'x', external_key: 'x', email: '', stage: 'rejected', score: null, data, created_at: '',
  });

  it('says a machine reason in words and shortens a model sentence to a label', async () => {
    const { dropReason, reasonCounts } = await import('./nodes');
    expect(dropReason(dropped({ company_gate_reason: 'target_already_met' }))).toBe('target already met');
    expect(dropReason(dropped({ resolution_reason: 'unresolved' }))).toBe('no homepage found');
    expect(
      dropReason(dropped({ fit_reason: 'Sells AI training itself. Competes with the sender.' })),
    ).toBe('Sells AI training itself');
    expect(dropReason(dropped({}))).toBe('no reason recorded');
    // A reason the step recorded as it decided wins over anything written on the lead:
    // the gate's reason for keeping a lead is not why the sequence step dropped it.
    expect(
      dropReason({
        ...dropped({ company_gate_reason: 'Clear fit for the brief.' }),
        drop_reason: 'no_usable_email',
        drop_label: 'no email address was found',
      }),
    ).toBe('no email address was found');
    expect(
      reasonCounts([
        dropped({ company_gate_reason: 'duplicate_domain' }),
        dropped({ company_gate_reason: 'duplicate_domain' }),
        dropped({ company_gate_reason: 'unresolved' }),
      ]),
    ).toEqual([
      { reason: 'same company twice', count: 2 },
      { reason: 'no homepage found', count: 1 },
    ]);
  });
});

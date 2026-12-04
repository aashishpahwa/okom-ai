import { cleanup, fireEvent, render, screen, within } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { api, type Approval } from '@/lib/api';
import { ApprovalPanel } from './ApprovalPanel';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const approval: Approval = {
  id: 'a1',
  node_id: 'n1',
  title: 'Review these companies',
  instructions: '',
  status: 'pending',
  leads: [
    {
      id: 'l1',
      external_key: 'acme.test',
      email: '',
      stage: 'researched',
      score: null,
      data: {
        name: 'Acme Test Co',
        fit_score: 'high',
        fit_reason: 'Matches ICP',
        evidence: 'Hiring page mentions growth roles',
        url: 'https://acme.test/careers',
        domain: 'acme.test',
        page_title: 'Careers at Acme Test',
        internal_gate_id: 'g-42',
      },
      created_at: '2026-09-05T00:00:00Z',
    },
  ],
};

function renderPanel() {
  render(
    <ApprovalPanel
      workspaceId="w"
      campaignId="c"
      approvals={[approval]}
      onResolved={vi.fn()}
    />,
  );
}

it('shows name, fit, reason and evidence by default and hides the rest behind a toggle', () => {
  renderPanel();

  const table = screen.getByRole('table');
  expect(within(table).getByText('name')).toBeTruthy();
  expect(within(table).getByText('fit score')).toBeTruthy();
  expect(within(table).getByText('fit reason')).toBeTruthy();
  expect(within(table).getByText('evidence')).toBeTruthy();

  expect(within(table).queryByText('url')).toBeNull();
  expect(within(table).queryByText('domain')).toBeNull();
  expect(within(table).queryByText('page title')).toBeNull();
  expect(within(table).queryByText('internal gate id')).toBeNull();

  fireEvent.click(screen.getByRole('button', { name: 'Show details' }));

  expect(within(table).getByText('url')).toBeTruthy();
  expect(within(table).getByText('domain')).toBeTruthy();
  expect(within(table).getByText('page title')).toBeTruthy();
  expect(within(table).getByText('internal gate id')).toBeTruthy();
});

it('resolves with the selected leads', async () => {
  const resolve = vi.spyOn(api, 'resolveApproval').mockResolvedValue({} as never);
  renderPanel();
  fireEvent.click(screen.getByRole('button', { name: /Continue with/ }));
  expect(resolve).toHaveBeenCalledWith('w', 'c', 'a1', ['l1'], true);
});

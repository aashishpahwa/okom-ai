import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { api, type Approval, type CampaignDetail, type NodeRun } from '@/lib/api';
import { ToastProvider } from '@/components/ui';
import CampaignPage from './Campaign';

// A single shared instance, so a test can assert on calls made from any of the several
// components on this page that read `refreshUsage` off the context.
const { refreshUsage } = vi.hoisted(() => ({ refreshUsage: vi.fn() }));
vi.mock('@/context/WorkspaceContext', () => ({
  useWorkspaces: () => ({ refreshUsage }),
}));
vi.mock('@/components/FlowEditor', () => ({
  FlowEditor: ({ nodeRuns }: { nodeRuns: NodeRun[] }) => (
    <>
      <p>Design canvas</p>
      <p data-testid="node-runs-count">{nodeRuns.length}</p>
    </>
  ),
}));

beforeEach(() => {
  Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: vi.fn() });
});

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  refreshUsage.mockClear();
  Reflect.deleteProperty(HTMLElement.prototype, 'scrollIntoView');
});

function Location() {
  return <output data-testid="location">{useLocation().search}</output>;
}

it('keeps the design canvas visible when the run starts', async () => {
  Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: vi.fn() });
  const detail: CampaignDetail = {
    campaign: {
      id: 'c', workspace_id: 'w', name: 'Podcasts', goal_prompt: 'Find podcasts',
      status: 'ready', budget_credits: 0, spent_credits: 0, created_at: '2026-09-05T00:00:00Z',
    },
    blueprint: {
      id: 'b', campaign_id: 'c', version: 1, graph: { nodes: [] }, authored_by: 'agent',
      note: '', estimated_credits: 0, created_at: '2026-09-05T00:00:00Z',
    },
    run: null, node_runs: [], lead_schema: [], lead_count: 0,
  };
  vi.spyOn(api, 'getCampaign').mockImplementation(async () => ({ ...detail }));
  vi.spyOn(api, 'listApprovals').mockResolvedValue([]);
  vi.spyOn(api, 'nodeKinds').mockResolvedValue({ kinds: [] });
  vi.spyOn(api, 'getChat').mockResolvedValue([]);
  vi.spyOn(api, 'estimate').mockResolvedValue({
    total_credits: 0, per_node: {}, assumed_leads: 50, balance: 500, affordable: true, result_price: 2000, covers_results: 0,
  });
  const run = vi.spyOn(api, 'runCampaign').mockImplementation(async () => {
    detail.run = { id: 'r', status: 'running', started_at: '2026-09-05T00:00:00Z' };
    return { run: { id: 'r' }, estimated_credits: 0 };
  });
  render(
    <MemoryRouter initialEntries={['/w/w/campaigns/c?tab=design']}>
      <ToastProvider>
        <Location />
        <Routes><Route path="/w/:workspaceId/campaigns/:campaignId" element={<CampaignPage />} /></Routes>
      </ToastProvider>
    </MemoryRouter>,
  );
  fireEvent.click(await screen.findByRole('button', { name: 'Run campaign' }));
  fireEvent.click(await screen.findByRole('button', { name: 'Start run' }));
  await waitFor(() => expect(run).toHaveBeenCalledTimes(1));
  await screen.findByRole('button', { name: 'Pause' });
  expect(screen.getByText('Design canvas')).toBeTruthy();
  expect(screen.getByTestId('location').textContent).toBe('?tab=design');
});

it('defaults the run dialog to the lead count stated in the brief, and lets it be typed', async () => {
  Object.defineProperty(HTMLElement.prototype, 'scrollIntoView', { configurable: true, value: vi.fn() });
  const detail: CampaignDetail = {
    campaign: {
      id: 'c', workspace_id: 'w', name: 'Growth roles',
      goal_prompt: 'Find 200 companies hiring for growth roles and pitch them',
      status: 'ready', budget_credits: 0, spent_credits: 0, created_at: '2026-09-05T00:00:00Z',
    },
    blueprint: {
      id: 'b', campaign_id: 'c', version: 1, graph: { nodes: [] }, authored_by: 'agent',
      note: '', estimated_credits: 0, created_at: '2026-09-05T00:00:00Z',
    },
    run: null, node_runs: [], lead_schema: [], lead_count: 0,
  };
  vi.spyOn(api, 'getCampaign').mockImplementation(async () => ({ ...detail }));
  vi.spyOn(api, 'listApprovals').mockResolvedValue([]);
  vi.spyOn(api, 'nodeKinds').mockResolvedValue({ kinds: [] });
  vi.spyOn(api, 'getChat').mockResolvedValue([]);
  const estimate = vi.spyOn(api, 'estimate').mockResolvedValue({
    total_credits: 0, per_node: {}, assumed_leads: 200, balance: 500, affordable: true, result_price: 2000, covers_results: 0,
  });
  render(
    <MemoryRouter initialEntries={['/w/w/campaigns/c?tab=design']}>
      <ToastProvider>
        <Routes><Route path="/w/:workspaceId/campaigns/:campaignId" element={<CampaignPage />} /></Routes>
      </ToastProvider>
    </MemoryRouter>,
  );
  fireEvent.click(await screen.findByRole('button', { name: 'Run campaign' }));
  await waitFor(() => expect(estimate).toHaveBeenCalledWith('w', 'c', 200));

  const count = screen.getByLabelText('How many leads should it aim for?') as HTMLInputElement;
  expect(count.value).toBe('200');

  fireEvent.change(count, { target: { value: '350' } });
  await waitFor(() => expect(estimate).toHaveBeenLastCalledWith('w', 'c', 350));
});

function baseCampaign(overrides: Partial<CampaignDetail['campaign']> = {}) {
  return {
    id: 'c', workspace_id: 'w', name: 'Growth roles', goal_prompt: 'Find companies',
    status: 'ready' as const, budget_credits: 0, spent_credits: 0,
    created_at: '2026-09-05T00:00:00Z', ...overrides,
  };
}

it('clears stale per-node status once a newer blueprint version has never itself run', async () => {
  const staleRun: NodeRun = {
    node_id: 'n1', kind: 'serp_discovery', status: 'completed',
    leads_in: 10, leads_out: 9, credits_spent: 5, stats: {}, error: '',
  };
  const detail: CampaignDetail = {
    campaign: baseCampaign(),
    blueprint: {
      id: 'b2', campaign_id: 'c', version: 2, graph: { nodes: [] }, authored_by: 'agent',
      note: '', estimated_credits: 0, created_at: '2026-09-05T01:00:00Z',
    },
    // This run belongs to version 1 -- it started before version 2 was proposed, so its
    // per-node ticks must not carry over onto the new, never-yet-run version.
    run: { id: 'r1', status: 'completed', started_at: '2026-09-05T00:00:00Z' },
    node_runs: [staleRun],
    lead_schema: [],
    lead_count: 0,
  };
  vi.spyOn(api, 'getCampaign').mockImplementation(async () => ({ ...detail }));
  vi.spyOn(api, 'listApprovals').mockResolvedValue([]);
  vi.spyOn(api, 'nodeKinds').mockResolvedValue({ kinds: [] });
  vi.spyOn(api, 'getChat').mockResolvedValue([]);
  vi.spyOn(api, 'estimate').mockResolvedValue({
    total_credits: 0, per_node: {}, assumed_leads: 50, balance: 500, affordable: true, result_price: 2000, covers_results: 0,
  });

  render(
    <MemoryRouter initialEntries={['/w/w/campaigns/c?tab=design']}>
      <ToastProvider>
        <Routes><Route path="/w/:workspaceId/campaigns/:campaignId" element={<CampaignPage />} /></Routes>
      </ToastProvider>
    </MemoryRouter>,
  );

  expect((await screen.findByTestId('node-runs-count')).textContent).toBe('0');
});

it('keeps per-node status when the run belongs to the current version', async () => {
  const run: NodeRun = {
    node_id: 'n1', kind: 'serp_discovery', status: 'completed',
    leads_in: 10, leads_out: 9, credits_spent: 5, stats: {}, error: '',
  };
  const detail: CampaignDetail = {
    campaign: baseCampaign(),
    blueprint: {
      id: 'b1', campaign_id: 'c', version: 1, graph: { nodes: [] }, authored_by: 'agent',
      note: '', estimated_credits: 0, created_at: '2026-09-05T00:00:00Z',
    },
    run: { id: 'r1', status: 'completed', started_at: '2026-09-05T01:00:00Z' },
    node_runs: [run],
    lead_schema: [],
    lead_count: 0,
  };
  vi.spyOn(api, 'getCampaign').mockImplementation(async () => ({ ...detail }));
  vi.spyOn(api, 'listApprovals').mockResolvedValue([]);
  vi.spyOn(api, 'nodeKinds').mockResolvedValue({ kinds: [] });
  vi.spyOn(api, 'getChat').mockResolvedValue([]);
  vi.spyOn(api, 'estimate').mockResolvedValue({
    total_credits: 0, per_node: {}, assumed_leads: 50, balance: 500, affordable: true, result_price: 2000, covers_results: 0,
  });

  render(
    <MemoryRouter initialEntries={['/w/w/campaigns/c?tab=design']}>
      <ToastProvider>
        <Routes><Route path="/w/:workspaceId/campaigns/:campaignId" element={<CampaignPage />} /></Routes>
      </ToastProvider>
    </MemoryRouter>,
  );

  expect((await screen.findByTestId('node-runs-count')).textContent).toBe('1');
});

it('refreshes the sidebar credit balance when a review completes', async () => {
  const approval: Approval = {
    id: 'a1', node_id: 'n1', title: 'Review these', instructions: '', status: 'pending',
    leads: [{
      id: 'l1', external_key: 'x.test', email: '', stage: 'researched', score: null,
      data: { name: 'X Co' }, created_at: '2026-09-05T00:00:00Z',
    }],
  };
  const detail: CampaignDetail = {
    campaign: baseCampaign(),
    blueprint: {
      id: 'b1', campaign_id: 'c', version: 1, graph: { nodes: [] }, authored_by: 'agent',
      note: '', estimated_credits: 0, created_at: '2026-09-05T00:00:00Z',
    },
    run: { id: 'r1', status: 'running', started_at: '2026-09-05T00:00:00Z' },
    node_runs: [], lead_schema: [], lead_count: 0,
  };
  vi.spyOn(api, 'getCampaign').mockImplementation(async () => ({ ...detail }));
  vi.spyOn(api, 'listApprovals').mockResolvedValue([approval]);
  vi.spyOn(api, 'nodeKinds').mockResolvedValue({ kinds: [] });
  vi.spyOn(api, 'getChat').mockResolvedValue([]);
  vi.spyOn(api, 'estimate').mockResolvedValue({
    total_credits: 0, per_node: {}, assumed_leads: 50, balance: 500, affordable: true, result_price: 2000, covers_results: 0,
  });
  vi.spyOn(api, 'resolveApproval').mockResolvedValue({} as never);

  render(
    <MemoryRouter initialEntries={['/w/w/campaigns/c?tab=design']}>
      <ToastProvider>
        <Routes><Route path="/w/:workspaceId/campaigns/:campaignId" element={<CampaignPage />} /></Routes>
      </ToastProvider>
    </MemoryRouter>,
  );

  refreshUsage.mockClear(); // drop the mount-time call so only the resolve-triggered one counts
  fireEvent.click(await screen.findByRole('button', { name: /Continue with/ }));
  await waitFor(() => expect(refreshUsage).toHaveBeenCalled());
});

it('refreshes the sidebar credit balance when a paused campaign resumes', async () => {
  const detail: CampaignDetail = {
    campaign: baseCampaign({ status: 'paused' }),
    blueprint: {
      id: 'b1', campaign_id: 'c', version: 1, graph: { nodes: [] }, authored_by: 'agent',
      note: '', estimated_credits: 0, created_at: '2026-09-05T00:00:00Z',
    },
    run: { id: 'r1', status: 'paused', started_at: '2026-09-05T00:00:00Z' },
    node_runs: [], lead_schema: [], lead_count: 0,
  };
  vi.spyOn(api, 'getCampaign').mockImplementation(async () => ({ ...detail }));
  vi.spyOn(api, 'listApprovals').mockResolvedValue([]);
  vi.spyOn(api, 'nodeKinds').mockResolvedValue({ kinds: [] });
  vi.spyOn(api, 'getChat').mockResolvedValue([]);
  vi.spyOn(api, 'estimate').mockResolvedValue({
    total_credits: 0, per_node: {}, assumed_leads: 50, balance: 500, affordable: true, result_price: 2000, covers_results: 0,
  });
  const resume = vi.spyOn(api, 'resumeCampaign').mockResolvedValue(undefined as never);

  render(
    <MemoryRouter initialEntries={['/w/w/campaigns/c?tab=design']}>
      <ToastProvider>
        <Routes><Route path="/w/:workspaceId/campaigns/:campaignId" element={<CampaignPage />} /></Routes>
      </ToastProvider>
    </MemoryRouter>,
  );

  refreshUsage.mockClear();
  fireEvent.click(await screen.findByRole('button', { name: 'Resume' }));
  await waitFor(() => expect(resume).toHaveBeenCalledTimes(1));
  await waitFor(() => expect(refreshUsage).toHaveBeenCalled());
});

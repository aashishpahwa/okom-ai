import { cleanup, render, screen } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { api, type NodeLeads } from '@/lib/api';
import { NodeInspector } from './NodeInspector';

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

const base: NodeLeads = {
  node_id: 'n1',
  kind: 'serp_discovery',
  status: 'running',
  leads_in: 12,
  leads_out: 0,
  credits_spent: 3,
  stats: {},
  error: null,
  schema: [],
  inputs: [],
  in: [],
  out: [],
  dropped: [],
  progress: {},
};

it('shows an in-progress state instead of "0 out" while a node is still running', async () => {
  vi.spyOn(api, 'nodeLeads').mockResolvedValue({ ...base });
  render(<NodeInspector workspaceId="w" campaignId="c" nodeId="n1" onClose={vi.fn()} />);

  await screen.findByText(/working/);
  expect(screen.queryByText(/0 out/)).toBeNull();
});

it('shows the real in/out counts once the node has finished', async () => {
  vi.spyOn(api, 'nodeLeads').mockResolvedValue({
    ...base,
    status: 'completed',
    leads_in: 12,
    leads_out: 9,
  });
  render(<NodeInspector workspaceId="w" campaignId="c" nodeId="n1" onClose={vi.fn()} />);

  await screen.findByText(/12 in → 9 out/);
});

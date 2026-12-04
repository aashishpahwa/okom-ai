import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, expect, it, vi } from 'vitest';
import { api, type Workspace } from '@/lib/api';
import { ToastProvider } from '@/components/ui';
import Settings from './Settings';

const { refresh } = vi.hoisted(() => ({ refresh: vi.fn(async () => undefined) }));

const workspace: Workspace = {
  id: 'w',
  name: 'Acme',
  slug: 'acme',
  plan: 'free',
  credit_balance: 900,
  timezone: 'UTC',
  send_window_start: 9,
  send_window_end: 17,
  send_on_weekends: false,
  reply_auto_send_labels: [],
  role: 'owner',
  created_at: '2026-09-01T00:00:00Z',
};

vi.mock('@/context/WorkspaceContext', () => ({
  useWorkspaces: () => ({ workspace, refresh, refreshUsage: vi.fn(), mailboxes: [] }),
}));
vi.mock('@/components/BrandEditor', () => ({
  BrandEditor: () => <p>Brand editor</p>,
}));

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  refresh.mockClear();
});

function mount(search: string) {
  return render(
    <MemoryRouter initialEntries={[`/w/w/settings${search}`]}>
      <ToastProvider>
        <Routes>
          <Route path="/w/:workspaceId/settings" element={<Settings />} />
        </Routes>
      </ToastProvider>
    </MemoryRouter>,
  );
}

it('falls back to the brand panel on an unknown tab', async () => {
  vi.spyOn(api, 'getBrand').mockResolvedValue({
    id: 'b', workspace_id: 'w', is_default: true, website_url: '', company_name: 'Acme',
    summary: '', what_we_sell: '', icp: '', tone_notes: '', proof_points: [], source: 'auto',
    research_status: 'ready', research_error: '', use_in_emails: true, researched_at: null,
  });
  mount('?tab=nonsense');
  expect(await screen.findByText('Brand editor')).toBeTruthy();
});

it('lets an owner remove a teammate, never themselves', async () => {
  vi.spyOn(api, 'me').mockResolvedValue({
    id: 'me', email: 'sam@acme.test', name: 'Sam', is_admin: false, beta_pending: 0,
  });
  vi.spyOn(api, 'listMembers').mockResolvedValue([
    { user_id: 'me', email: 'sam@acme.test', name: 'Sam', role: 'owner', created_at: '' },
    { user_id: 'u2', email: 'eve@acme.test', name: 'Eve', role: 'member', created_at: '' },
  ]);
  const remove = vi.spyOn(api, 'removeMember').mockResolvedValue(undefined);
  mount('?tab=team');

  const buttons = await screen.findAllByRole('button', { name: 'Remove' });
  expect(buttons).toHaveLength(1);
  fireEvent.click(buttons[0]);

  // The confirmation names the person, and its Remove is the one that calls the API.
  expect(await screen.findByText('Remove Eve?')).toBeTruthy();
  const all = screen.getAllByRole('button', { name: 'Remove' });
  const confirm = all[all.length - 1];
  fireEvent.click(confirm);

  await waitFor(() => expect(remove).toHaveBeenCalledWith('w', 'u2'));
  await waitFor(() => expect(screen.queryByText('Eve')).toBeNull());
});

it('saves the sending window with the timezone', async () => {
  const update = vi.spyOn(api, 'updateWorkspace').mockResolvedValue(workspace);
  vi.spyOn(api, 'listSuppressions').mockResolvedValue([]);
  mount('?tab=sending');

  fireEvent.change(await screen.findByLabelText('Sending starts at'), { target: { value: '8' } });
  fireEvent.change(screen.getByLabelText('Sending ends at'), { target: { value: '18' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));

  await waitFor(() =>
    expect(update).toHaveBeenCalledWith('w', {
      timezone: 'UTC',
      send_window_start: 8,
      send_window_end: 18,
      send_on_weekends: false,
      reply_auto_send_labels: [],
    }),
  );
  expect(refresh).toHaveBeenCalled();
});

it('accepts an overnight window that crosses midnight', async () => {
  const update = vi.spyOn(api, 'updateWorkspace').mockResolvedValue(workspace);
  vi.spyOn(api, 'listSuppressions').mockResolvedValue([]);
  mount('?tab=sending');

  // Start stays at the default 9; an end before it models a window that runs overnight,
  // which the new window rule accepts rather than rejecting as "backwards".
  fireEvent.change(await screen.findByLabelText('Sending ends at'), { target: { value: '7' } });
  expect(screen.getByText(/crossing midnight/)).toBeTruthy();
  expect((screen.getByRole('button', { name: 'Save changes' }) as HTMLButtonElement).disabled).toBe(
    false,
  );

  fireEvent.click(screen.getByRole('button', { name: 'Save changes' }));

  await waitFor(() =>
    expect(update).toHaveBeenCalledWith('w', {
      timezone: 'UTC',
      send_window_start: 9,
      send_window_end: 7,
      send_on_weekends: false,
      reply_auto_send_labels: [],
    }),
  );
});

it('blocks an address or a domain from the sending panel', async () => {
  vi.spyOn(api, 'listSuppressions').mockResolvedValue([]);
  const add = vi.spyOn(api, 'addSuppression').mockResolvedValue([
    { id: 's1', email: '', domain: 'competitor.example', reason: 'manual', note: 'rival', created_at: '2026-09-07T00:00:00Z' },
  ]);
  mount('?tab=sending');

  fireEvent.change(await screen.findByLabelText('Email address or domain to block'), {
    target: { value: 'competitor.example' },
  });
  fireEvent.change(screen.getByLabelText('Note'), { target: { value: 'rival' } });
  fireEvent.click(screen.getByRole('button', { name: 'Block' }));

  await waitFor(() =>
    expect(add).toHaveBeenCalledWith('w', { domain: 'competitor.example', note: 'rival' }),
  );
  expect(await screen.findByText('@competitor.example')).toBeTruthy();
  expect(screen.getByText('Domain')).toBeTruthy();
});

it('shows credits without a price and without a top-up', async () => {
  vi.spyOn(api, 'getCredits').mockResolvedValue({ balance: 900, result_price: 2000, recent: [] });
  mount('?tab=billing');

  expect(await screen.findByText('900')).toBeTruthy();
  expect(screen.queryByText(/\$/)).toBeNull();
  expect(screen.queryByText(/top up/i)).toBeNull();
  expect(screen.getByText('hello@okom.ai')).toBeTruthy();
});

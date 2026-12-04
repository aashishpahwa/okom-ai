import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { api, type Campaign, type ChatReply, type DesignStep } from '@/lib/api';
import { ToastProvider } from '@/components/ui';
import { Composer } from './Campaigns';

const campaign: Campaign = {
  id: 'campaign-1', workspace_id: 'workspace-1', name: 'Find podcasts',
  goal_prompt: 'Find podcasts in my niche', status: 'draft', budget_credits: 0,
  spent_credits: 0, created_at: '2026-09-05T00:00:00Z',
};

const reply: ChatReply = {
  reply: 'Designed', blueprint: null, graph: null, estimate: null, questions: [], credits_spent: 0,
};

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function renderComposer() {
  render(
    <MemoryRouter>
      <ToastProvider>
        <Routes>
          <Route path="/" element={<Composer workspaceId="workspace-1" onClose={vi.fn()} />} />
          <Route path="/w/workspace-1/campaigns/campaign-1" element={<p>Campaign destination</p>} />
        </Routes>
      </ToastProvider>
    </MemoryRouter>,
  );
  fireEvent.change(screen.getByLabelText('What are you trying to do?'), {
    target: { value: campaign.goal_prompt },
  });
  fireEvent.click(screen.getByRole('button', { name: 'Design it' }));
}

describe('new campaign brief', () => {
  it('sends the saved brief before opening the campaign and prevents duplicate submissions', async () => {
    const create = vi.spyOn(api, 'createCampaign').mockResolvedValue(campaign);
    let finish!: () => void;
    const chat = vi.spyOn(api, 'sendChat').mockImplementation(() => new Promise((resolve) => {
      finish = () => resolve(reply);
    }));
    renderComposer();
    await waitFor(() => expect(chat).toHaveBeenCalledWith(
      'workspace-1', campaign.id, campaign.goal_prompt, 50, expect.any(Function),
    ));
    expect(screen.queryByText('Campaign destination')).toBeNull();
    fireEvent.keyDown(screen.getByLabelText('What are you trying to do?'), { key: 'Enter', ctrlKey: true });
    expect(create).toHaveBeenCalledTimes(1);
    expect(chat).toHaveBeenCalledTimes(1);
    finish();
    await screen.findByText('Campaign destination');
  });

  it('shows each step the architect reports while it designs', async () => {
    vi.spyOn(api, 'createCampaign').mockResolvedValue(campaign);
    let report!: (step: DesignStep) => void;
    vi.spyOn(api, 'sendChat').mockImplementation((_ws, _id, _message, _leads, onProgress) => {
      report = onProgress!;
      return new Promise(() => {});
    });
    renderComposer();
    await screen.findByText('Saving your brief');
    await waitFor(() => expect(report).toBeDefined());

    report({ stage: 'thinking', message: 'Reading your brief' });
    await screen.findByText('Reading your brief');

    report({ stage: 'looked', message: 'Looked over the 24 kinds of step it can use' });
    report({ stage: 'thinking', message: 'Sketching the flow' });
    report({
      stage: 'drafted', message: 'Drafted 2 steps', ok: true,
      nodes: [
        { id: 'find', kind: 'serp_discovery', title: 'Search the web', category: 'source' },
        { id: 'review', kind: 'human_review', title: 'Human review', category: 'decide' },
      ],
    });
    report({ stage: 'thinking', message: 'Writing up what it built' });

    await screen.findByText('Writing up what it built');
    expect(screen.getByText('Looked over the 24 kinds of step it can use')).toBeTruthy();
    expect(screen.getByText('Drafted 2 steps')).toBeTruthy();
    expect(screen.getByText('Search the web')).toBeTruthy();
    expect(screen.getByText('Human review')).toBeTruthy();
    // A thinking line is replaced by the next one, not kept as history.
    expect(screen.queryByText('Sketching the flow')).toBeNull();
  });

  it('keeps the brief and reuses the saved campaign after an architect failure', async () => {
    const create = vi.spyOn(api, 'createCampaign').mockResolvedValue(campaign);
    const chat = vi.spyOn(api, 'sendChat').mockRejectedValueOnce(new Error('Not enough credits'));
    renderComposer();
    await screen.findByText(/Your campaign and brief are saved/);
    expect((screen.getByLabelText('What are you trying to do?') as HTMLTextAreaElement).value).toBe(campaign.goal_prompt);
    chat.mockResolvedValue(reply);
    fireEvent.click(screen.getByRole('button', { name: 'Retry design' }));
    await screen.findByText('Campaign destination');
    expect(create).toHaveBeenCalledTimes(1);
    expect(chat).toHaveBeenNthCalledWith(2, 'workspace-1', campaign.id, campaign.goal_prompt, 50, expect.any(Function));
  });
});

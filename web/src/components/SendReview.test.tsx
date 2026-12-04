import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, expect, it, vi } from 'vitest';
import { api, type HeldPerson, type SendReview } from '@/lib/api';
import { ToastProvider } from '@/components/ui';
import { SendReviewPanel, followUpDays, windowText } from './SendReview';

beforeEach(() => localStorage.clear());

afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
});

function person(id: string, name: string, email: string): HeldPerson {
  return {
    id,
    external_key: id,
    email,
    stage: 'enrolled',
    score: null,
    data: {
      contact_name: name,
      contact_role: 'Head of Learning',
      organisation_name: 'Acme Textiles',
      email_status: 'valid',
      fit_reason: 'Family owned, 400 staff, rolling out a new ERP this year',
    },
    created_at: '2026-09-10T00:00:00Z',
    node_id: 'send',
    current_step: 0,
    stopped_reason: '',
  };
}

const review: SendReview = {
  people: [person('l1', 'Asha Rao', 'asha@acme.test'), person('l2', 'Ravi Iyer', 'ravi@acme.test')],
  steps: {
    send: [
      { step_number: 1, label: 'Intro', delay_days: 0 },
      { step_number: 2, label: 'Nudge', delay_days: 3 },
      { step_number: 3, label: 'Last note', delay_days: 6 },
    ],
  },
  mailbox: { email: 'me@koso.ai', display_name: 'Me' },
  window: { timezone: 'Asia/Kolkata', start_hour: 9, end_hour: 17, weekends: false },
};

function renderPanel(onDone = vi.fn().mockResolvedValue(undefined)) {
  render(
    <MemoryRouter>
      <ToastProvider>
        <SendReviewPanel workspaceId="w" campaignId="c" held={2} onDone={onDone} />
      </ToastProvider>
    </MemoryRouter>,
  );
  return onDone;
}

it('names everyone, says what happens next, and will not send until each has an answer', async () => {
  vi.spyOn(api, 'sendReview').mockResolvedValue(review);
  const decide = vi.spyOn(api, 'decideSending').mockResolvedValue({ released: 1, declined: 1 });
  const onDone = renderPanel();

  expect(await screen.findByText('We found 2 people who could use this.')).toBeTruthy();
  expect(screen.getByText('Asha Rao')).toBeTruthy();
  expect(screen.getByText('Ravi Iyer')).toBeTruthy();
  expect(screen.getByText(/Follow-ups on day 3 and day 9/)).toBeTruthy();

  const waiting = screen.getByRole('button', { name: 'Answer for 2 more' });
  expect((waiting as HTMLButtonElement).disabled).toBe(true);

  fireEvent.click(screen.getByRole('button', { name: 'Approve Asha Rao' }));
  expect((screen.getByRole('button', { name: 'Answer for 1 more' }) as HTMLButtonElement).disabled).toBe(true);

  fireEvent.click(screen.getByRole('button', { name: 'Decline Ravi Iyer' }));
  fireEvent.click(screen.getByRole('button', { name: 'Email 1 person' }));
  expect(screen.getByText(/This emails 1 person from me@koso.ai and drops 1/)).toBeTruthy();
  expect(decide).not.toHaveBeenCalled();

  // Arms a moment after it appears, so the double click that opened it cannot also send.
  const yes = screen.getByRole('button', { name: 'Yes, email 1 person' }) as HTMLButtonElement;
  expect(yes.disabled).toBe(true);
  fireEvent.click(yes);
  expect(decide).not.toHaveBeenCalled();
  await waitFor(() => expect(yes.disabled).toBe(false));
  fireEvent.click(yes);
  await waitFor(() =>
    expect(decide).toHaveBeenCalledWith('w', 'c', { approve: ['l1'], decline: ['l2'] }),
  );
  await waitFor(() => expect(onDone).toHaveBeenCalled());
});

it('approves the rest only for the people still without an answer', async () => {
  vi.spyOn(api, 'sendReview').mockResolvedValue(review);
  const decide = vi.spyOn(api, 'decideSending').mockResolvedValue({ released: 1, declined: 1 });
  renderPanel();

  fireEvent.click(await screen.findByRole('button', { name: 'Decline Asha Rao' }));
  fireEvent.click(screen.getByRole('button', { name: 'Approve the 1 left' }));
  fireEvent.click(screen.getByRole('button', { name: 'Email 1 person' }));
  const yes = screen.getByRole('button', { name: 'Yes, email 1 person' }) as HTMLButtonElement;
  await waitFor(() => expect(yes.disabled).toBe(false));
  fireEvent.click(yes);

  await waitFor(() =>
    expect(decide).toHaveBeenCalledWith('w', 'c', { approve: ['l2'], decline: ['l1'] }),
  );
});

it('will not approve anyone without a mailbox to send from', async () => {
  vi.spyOn(api, 'sendReview').mockResolvedValue({ ...review, mailbox: null });
  renderPanel();

  fireEvent.click(await screen.findByRole('button', { name: 'Approve Asha Rao' }));
  fireEvent.click(screen.getByRole('button', { name: 'Approve Ravi Iyer' }));

  expect((screen.getByRole('button', { name: 'Email 2 people' }) as HTMLButtonElement).disabled).toBe(true);
  expect(screen.getByText('Connect a mailbox before approving anyone.')).toBeTruthy();
});

it('describes the window and the follow-ups in the words a person uses', () => {
  expect(windowText(review.window)).toBe('between 09:00 and 17:00 Asia/Kolkata, weekdays only');
  expect(windowText({ ...review.window, start_hour: 13, end_hour: 13, weekends: true })).toBe(
    'at any hour',
  );
  expect(followUpDays(review.steps.send)).toEqual([3, 9]);
});

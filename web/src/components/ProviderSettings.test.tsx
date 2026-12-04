import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, expect, it, vi } from 'vitest';
import { api } from '@/lib/api';
import { ProviderSettings } from './ProviderSettings';

afterEach(() => { cleanup(); vi.restoreAllMocks(); });

it('saves a complete Tomba credential and clears secret fields', async () => {
  vi.spyOn(api, 'providerKeys').mockResolvedValue([
    { provider: 'exa', configured: true, source: 'deployment' },
    { provider: 'tomba', configured: false, source: 'none' },
  ]);
  const save = vi.spyOn(api, 'saveProviderKey').mockResolvedValue([{ provider: 'tomba', configured: true, source: 'workspace' }]);
  render(<ProviderSettings workspaceId="a" canManage />);
  await screen.findByText('exa: deployment');
  fireEvent.change(screen.getByLabelText('Provider'), { target: { value: 'tomba' } });
  fireEvent.change(screen.getByLabelText('API key'), { target: { value: 'test-key' } });
  expect((screen.getByRole('button', { name: 'Save key' }) as HTMLButtonElement).disabled).toBe(true);
  fireEvent.change(screen.getByLabelText('Tomba secret'), { target: { value: 'test-secret' } });
  fireEvent.click(screen.getByRole('button', { name: 'Save key' }));
  await waitFor(() => expect(save).toHaveBeenCalledWith('a', 'tomba', 'test-key', 'test-secret'));
  await screen.findByText('tomba: workspace');
  expect((screen.getByLabelText('API key') as HTMLInputElement).value).toBe('');
  expect((screen.getByLabelText('Tomba secret') as HTMLInputElement).value).toBe('');
});

it('drives the add-a-key dropdown from the API list rather than a hardcoded one', async () => {
  vi.spyOn(api, 'providerKeys').mockResolvedValue([
    { provider: 'exa', configured: true, source: 'deployment' },
    { provider: 'apollo', configured: false, source: 'none' },
  ]);
  render(<ProviderSettings workspaceId="a" canManage />);
  await screen.findByText('exa: deployment');

  const select = screen.getByLabelText('Provider') as HTMLSelectElement;
  const options = Array.from(select.options).map((option) => option.value);
  expect(options).toEqual(['exa', 'apollo']);
  expect(select.value).toBe('exa');
  // Deployment-selected LLM vendors, and any provider the API simply didn't return,
  // must not be selectable just because they used to be hardcoded here.
  for (const unexpected of ['openai', 'anthropic', 'openai_compatible', 'tomba', 'tavily', 'reoon']) {
    expect(options).not.toContain(unexpected);
  }
});

it('clears typed secrets on workspace changes and gives members read-only status', async () => {
  vi.spyOn(api, 'providerKeys').mockResolvedValue([]);
  const { rerender } = render(<ProviderSettings workspaceId="a" canManage />);
  fireEvent.change(screen.getByLabelText('API key'), { target: { value: 'test-key' } });
  rerender(<ProviderSettings workspaceId="b" canManage />);
  expect((screen.getByLabelText('API key') as HTMLInputElement).value).toBe('');
  rerender(<ProviderSettings workspaceId="b" canManage={false} />);
  expect(screen.queryByLabelText('API key')).toBeNull();
  await screen.findByText('Only workspace owners and admins can add provider keys.');
});

it('does not echo a failed request or submit twice while saving', async () => {
  vi.spyOn(api, 'providerKeys').mockResolvedValue([]);
  let reject!: (error: Error) => void;
  const save = vi.spyOn(api, 'saveProviderKey').mockImplementation(() => new Promise((_, r) => { reject = r; }));
  render(<ProviderSettings workspaceId="a" canManage />);
  fireEvent.change(screen.getByLabelText('API key'), { target: { value: 'test-key' } });
  const form = screen.getByLabelText('API key').closest('form')!;
  fireEvent.submit(form); fireEvent.submit(form);
  expect(save).toHaveBeenCalledTimes(1);
  reject(new Error('test-key'));
  await screen.findByText(/Could not save the key/);
  expect(screen.queryByText('test-key')).toBeNull();
});

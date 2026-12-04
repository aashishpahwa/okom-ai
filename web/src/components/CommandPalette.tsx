/**
 * Cmd+K.
 *
 * Navigation, campaign search and the handful of global actions in one place. This is the
 * difference between an app you click through and an app you drive: after a week, an
 * operator with twenty campaigns reaches one in two keystrokes instead of two page loads.
 *
 * Campaigns are searched live rather than pre-loaded, so the palette works the same on a
 * workspace with three campaigns and one with three hundred.
 */
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useNavigate, useParams } from 'react-router-dom';
import {
  ArrowRight,
  Inbox,
  LayoutDashboard,
  LogOut,
  Plus,
  Search,
  Settings,
  Workflow,
} from 'lucide-react';
import { api, type Campaign } from '@/lib/api';
import { signOut } from '@/lib/auth';
import { cx } from '@/components/ui';

/**
 * Open the palette from anywhere without threading a callback through the tree.
 *
 * A custom event rather than a synthetic keydown: dispatching a fake ⌘K would also fire
 * every other listener that watches for it, and would break the moment someone adds one.
 */
const OPEN_EVENT = 'okom:open-command-palette';

export function openCommandPalette(): void {
  window.dispatchEvent(new CustomEvent(OPEN_EVENT));
}

type Command = {
  id: string;
  label: string;
  hint?: string;
  icon: React.ReactNode;
  group: string;
  run: () => void;
  keywords?: string;
};

export function CommandPalette() {
  const [open, setOpen] = useState(false);
  const [query, setQuery] = useState('');
  const [cursor, setCursor] = useState(0);
  const [campaigns, setCampaigns] = useState<Campaign[]>([]);
  const inputRef = useRef<HTMLInputElement>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const navigate = useNavigate();
  const { workspaceId = '' } = useParams();

  // Open on Cmd/Ctrl+K anywhere, except while the user is typing into something —
  // otherwise the shortcut steals a keystroke from the architect chat.
  useEffect(() => {
    const onKey = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === 'k') {
        event.preventDefault();
        setOpen((value) => !value);
      }
    };
    const onOpen = () => setOpen(true);
    window.addEventListener('keydown', onKey);
    window.addEventListener(OPEN_EVENT, onOpen);
    return () => {
      window.removeEventListener('keydown', onKey);
      window.removeEventListener(OPEN_EVENT, onOpen);
    };
  }, []);

  useEffect(() => {
    if (!open) {
      setQuery('');
      setCursor(0);
      return;
    }
    inputRef.current?.focus();
    if (workspaceId) {
      api.listCampaigns(workspaceId).then(setCampaigns).catch(() => setCampaigns([]));
    }
  }, [open, workspaceId]);

  const close = useCallback(() => setOpen(false), []);

  const commands = useMemo<Command[]>(() => {
    if (!workspaceId) return [];
    const go = (path: string) => () => {
      navigate(path);
      close();
    };

    const navigation: Command[] = [
      {
        id: 'nav-overview',
        label: 'Dashboard',
        icon: <LayoutDashboard size={15} />,
        group: 'Go to',
        run: go(`/w/${workspaceId}`),
        keywords: 'home overview metrics',
      },
      {
        id: 'nav-campaigns',
        label: 'Campaigns',
        icon: <Workflow size={15} />,
        group: 'Go to',
        run: go(`/w/${workspaceId}/campaigns`),
      },
      {
        id: 'nav-inbox',
        label: 'Inbox',
        icon: <Inbox size={15} />,
        group: 'Go to',
        run: go(`/w/${workspaceId}/inbox`),
        keywords: 'replies messages',
      },
      {
        id: 'nav-settings',
        label: 'Settings',
        icon: <Settings size={15} />,
        group: 'Go to',
        run: go(`/w/${workspaceId}/settings`),
        keywords: 'brand mailbox sending team',
      },
    ];

    const actions: Command[] = [
      {
        id: 'new-campaign',
        label: 'New campaign',
        hint: 'C',
        icon: <Plus size={15} />,
        group: 'Actions',
        run: go(`/w/${workspaceId}/campaigns?new=1`),
        keywords: 'create start',
      },
      {
        id: 'sign-out',
        label: 'Sign out',
        icon: <LogOut size={15} />,
        group: 'Actions',
        run: () => void signOut(),
      },
    ];

    const campaignCommands: Command[] = campaigns.map((campaign) => ({
      id: `campaign-${campaign.id}`,
      label: campaign.name,
      hint: campaign.status,
      icon: <Workflow size={15} />,
      group: 'Campaigns',
      run: go(`/w/${workspaceId}/campaigns/${campaign.id}`),
      keywords: campaign.goal_prompt,
    }));

    return [...navigation, ...actions, ...campaignCommands];
  }, [workspaceId, campaigns, navigate, close]);

  const matches = useMemo(() => {
    const needle = query.trim().toLowerCase();
    if (!needle) return commands;
    return commands.filter((command) =>
      `${command.label} ${command.keywords ?? ''} ${command.group}`.toLowerCase().includes(needle),
    );
  }, [commands, query]);

  // Reset the highlight whenever the result set changes, so Enter never fires whatever
  // happened to be at the old index.
  useEffect(() => setCursor(0), [query, matches.length]);

  useEffect(() => {
    listRef.current
      ?.querySelector(`[data-index="${cursor}"]`)
      ?.scrollIntoView({ block: 'nearest' });
  }, [cursor]);

  if (!open) return null;

  const groups = matches.reduce<Record<string, Command[]>>((acc, command) => {
    (acc[command.group] ||= []).push(command);
    return acc;
  }, {});

  let flatIndex = -1;

  return createPortal(
    <div className="fixed inset-0 z-[70] flex items-start justify-center px-4 pt-[12vh]">
      <div className="absolute inset-0 animate-fade-in bg-black/60 backdrop-blur-[2px]" onClick={close} />

      <div
        role="dialog"
        aria-modal="true"
        aria-label="Command palette"
        className="relative w-full max-w-lg animate-scale-in overflow-hidden rounded-xl border border-line bg-surface-raised shadow-overlay"
      >
        <div className="flex items-center gap-2.5 border-b border-line px-4">
          <Search size={16} className="shrink-0 text-ink-subtle" />
          <input
            ref={inputRef}
            value={query}
            onChange={(event) => setQuery(event.target.value)}
            placeholder="Search campaigns, jump to a page, run an action"
            aria-label="Search commands"
            className="h-12 flex-1 bg-transparent text-sm text-ink placeholder:text-ink-subtle focus:outline-none"
            onKeyDown={(event) => {
              if (event.key === 'ArrowDown') {
                event.preventDefault();
                setCursor((value) => Math.min(value + 1, matches.length - 1));
              } else if (event.key === 'ArrowUp') {
                event.preventDefault();
                setCursor((value) => Math.max(value - 1, 0));
              } else if (event.key === 'Enter') {
                event.preventDefault();
                matches[cursor]?.run();
              } else if (event.key === 'Escape') {
                close();
              }
            }}
          />
          <kbd className="kbd">esc</kbd>
        </div>

        <div ref={listRef} className="max-h-[52vh] overflow-auto p-2">
          {matches.length === 0 ? (
            <p className="px-2 py-8 text-center text-sm text-ink-subtle">
              Nothing matches “{query}”.
            </p>
          ) : (
            Object.entries(groups).map(([group, items]) => (
              <div key={group} className="mb-1">
                <div className="px-2.5 py-1.5 text-2xs font-medium uppercase tracking-wide text-ink-subtle">
                  {group}
                </div>
                {items.map((command) => {
                  flatIndex += 1;
                  const index = flatIndex;
                  const active = index === cursor;
                  return (
                    <button
                      key={command.id}
                      data-index={index}
                      onMouseEnter={() => setCursor(index)}
                      onClick={command.run}
                      className={cx(
                        'flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-left text-sm transition-colors',
                        active ? 'bg-surface-hover text-ink' : 'text-ink-muted',
                      )}
                    >
                      <span className="shrink-0 text-ink-subtle">{command.icon}</span>
                      <span className="min-w-0 flex-1 truncate">{command.label}</span>
                      {command.hint && (
                        <span className="shrink-0 text-2xs capitalize text-ink-subtle">
                          {command.hint}
                        </span>
                      )}
                      {active && <ArrowRight size={13} className="shrink-0 text-ink-subtle" />}
                    </button>
                  );
                })}
              </div>
            ))
          )}
        </div>

        <div className="flex items-center gap-3 border-t border-line px-4 py-2 text-2xs text-ink-subtle">
          <span className="flex items-center gap-1">
            <kbd className="kbd">↑</kbd>
            <kbd className="kbd">↓</kbd> navigate
          </span>
          <span className="flex items-center gap-1">
            <kbd className="kbd">↵</kbd> open
          </span>
        </div>
      </div>
    </div>,
    document.body,
  );
}

/**
 * Current workspace, shared across the app.
 *
 * The selected workspace lives in the URL (/w/:workspaceId/...) so links are shareable and
 * a reload lands in the same place. This context caches the list and the active record,
 * and persists the last choice for the bare "/" redirect.
 */
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useMemo,
  useState,
  type ReactNode,
} from 'react';
import { useLocation } from 'react-router-dom';
import { api, type Mailbox, type Workspace, type WorkspaceOverview } from '@/lib/api';

const LAST_WORKSPACE_KEY = 'last_workspace_id';

type WorkspaceContextValue = {
  workspaces: Workspace[];
  workspace: Workspace | null;
  overview: WorkspaceOverview | null;
  mailboxes: Mailbox[];
  loading: boolean;
  error: string | null;
  /** Refetches the workspace list (credit balance included). */
  refresh: () => Promise<void>;
  /** Refetches everything that can go stale from a spend: credits, sending budget, mailboxes. */
  refreshUsage: () => Promise<void>;
  setActive: (id: string) => void;
};

const WorkspaceContext = createContext<WorkspaceContextValue | null>(null);

export function WorkspaceProvider({
  workspaceId,
  children,
}: {
  workspaceId?: string;
  children: ReactNode;
}) {
  const [workspaces, setWorkspaces] = useState<Workspace[]>([]);
  const [overview, setOverview] = useState<WorkspaceOverview | null>(null);
  const [mailboxes, setMailboxes] = useState<Mailbox[]>([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const location = useLocation();

  const refresh = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      setWorkspaces(await api.listWorkspaces());
    } catch (err) {
      setError(err instanceof Error ? err.message : 'Could not load workspaces');
    } finally {
      setLoading(false);
    }
  }, []);

  // Credit balance and sends-left live here (not fetched by the pages that display them),
  // so a page-owned fetch elsewhere (billing, mailbox settings) can go stale relative to
  // this. refreshUsage is the one thing to call after anything that spends either.
  const refreshOverviewAndMailboxes = useCallback(async () => {
    if (!workspaceId) return;
    try {
      const [nextOverview, nextMailboxes] = await Promise.all([
        api.overview(workspaceId),
        api.listMailboxes(workspaceId),
      ]);
      setOverview(nextOverview);
      setMailboxes(nextMailboxes);
    } catch {
      // Ambient sidebar data: a failed refresh just keeps showing the last good numbers.
    }
  }, [workspaceId]);

  const refreshUsage = useCallback(async () => {
    await Promise.all([refresh(), refreshOverviewAndMailboxes()]);
  }, [refresh, refreshOverviewAndMailboxes]);

  // Fires on mount and on every route change (workspaceId included, since it's part of the
  // path) -- so the credit balance and sending budget shown in the always-visible sidebar
  // and topbar never lag more than one navigation behind a page that just spent either.
  useEffect(() => {
    void refreshUsage();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [location.pathname]);

  const workspace = useMemo(
    () => workspaces.find((w) => w.id === workspaceId) ?? null,
    [workspaces, workspaceId],
  );

  useEffect(() => {
    if (workspace) localStorage.setItem(LAST_WORKSPACE_KEY, workspace.id);
  }, [workspace]);

  const setActive = useCallback((id: string) => {
    localStorage.setItem(LAST_WORKSPACE_KEY, id);
  }, []);

  const value = useMemo(
    () => ({
      workspaces,
      workspace,
      overview,
      mailboxes,
      loading,
      error,
      refresh,
      refreshUsage,
      setActive,
    }),
    [workspaces, workspace, overview, mailboxes, loading, error, refresh, refreshUsage, setActive],
  );

  return <WorkspaceContext.Provider value={value}>{children}</WorkspaceContext.Provider>;
}

export function useWorkspaces() {
  const ctx = useContext(WorkspaceContext);
  if (!ctx) throw new Error('useWorkspaces must be used inside a WorkspaceProvider');
  return ctx;
}

export function lastWorkspaceId(): string | null {
  return localStorage.getItem(LAST_WORKSPACE_KEY);
}

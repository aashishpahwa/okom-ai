/**
 * The application frame.
 *
 * Three jobs: navigation that survives a narrow window, a persistent read on the two
 * numbers that stop work when they run out (credits and today's sending budget), and a
 * home for the global keyboard layer.
 *
 * The rail is the Koso tab rail: numbered `/01` items, hairline rules, and the active item
 * inverted to paper on ink. Below `lg` it becomes a drawer.
 */
import { useEffect, useState } from 'react';
import { Link, NavLink, Outlet, useLocation, useNavigate, useParams } from 'react-router-dom';
import {
  ChevronsUpDown,
  Coins,
  Inbox,
  LayoutDashboard,
  LogOut,
  Menu as MenuIcon,
  PanelLeftClose,
  PanelLeftOpen,
  Plus,
  Search,
  ShieldCheck,
  Settings as SettingsIcon,
  User,
  Workflow,
} from 'lucide-react';
import { useWorkspaces } from '@/context/WorkspaceContext';
import { signOut, useSession } from '@/lib/auth';
import { api, type Mailbox } from '@/lib/api';
import { usePersistentState, usePoll } from '@/lib/useApi';
import { exact, initials, num } from '@/lib/format';
import { CommandPalette, openCommandPalette } from '@/components/CommandPalette';
import { ErrorBoundary } from '@/components/ErrorBoundary';
import { Logo, Ordinal } from '@/components/Brand';
import { Badge, Menu, MenuItem, Meter, cx } from '@/components/ui';

const NAV = [
  { to: '', label: 'Dashboard', icon: LayoutDashboard, end: true },
  { to: 'campaigns', label: 'Campaigns', icon: Workflow, end: false },
  { to: 'inbox', label: 'Inbox', icon: Inbox, end: false },
  { to: 'settings', label: 'Settings', icon: SettingsIcon, end: false },
];

// The badges refresh on a slow tick. They are ambient information, not a live feed.
const BADGE_POLL_MS = 60_000;

export function Shell() {
  const { workspaceId = '' } = useParams();
  const location = useLocation();
  const [collapsed, setCollapsed] = usePersistentState('okom_nav_collapsed', false);
  const [drawerOpen, setDrawerOpen] = useState(false);

  // Credits, sends-left and mailboxes are refetched by WorkspaceContext on every
  // navigation already; the poll here is just an ambient top-up between navigations
  // while someone sits on one screen watching a run.
  const { overview, mailboxes, refreshUsage } = useWorkspaces();
  usePoll(() => void refreshUsage(), BADGE_POLL_MS, Boolean(workspaceId));

  // A route change closes the mobile drawer; leaving it open over the new page is the
  // single most common mobile navigation bug.
  useEffect(() => setDrawerOpen(false), [location.pathname]);

  // Inbox counts what needs a person: unread replies plus replies stopped on an
  // escalation or a draft. Counting leads at stage `replied` never went down as you read.
  const badges: Record<string, number> = {
    campaigns: overview?.campaigns.running ?? 0,
    inbox: (overview?.inbox?.unread ?? 0) + (overview?.inbox?.waiting ?? 0),
  };

  return (
    <div className="flex h-screen overflow-hidden bg-canvas">
      {/* Desktop rail */}
      <aside
        className={cx(
          'hidden shrink-0 flex-col border-r border-line bg-canvas transition-[width] duration-200 lg:flex',
          collapsed ? 'w-[64px]' : 'w-[236px]',
        )}
      >
        <SidebarContent
          workspaceId={workspaceId}
          collapsed={collapsed}
          badges={badges}
          remainingToday={overview?.mailboxes.remaining_today}
          mailboxes={mailboxes}
        />
        <button
          onClick={() => setCollapsed(!collapsed)}
          className="flex items-center gap-2.5 border-t border-line px-4 py-2.5 font-mono text-2xs uppercase tracking-widest text-ink-subtle transition-colors hover:text-ink"
          aria-label={collapsed ? 'Expand sidebar' : 'Collapse sidebar'}
        >
          {collapsed ? <PanelLeftOpen size={15} /> : <PanelLeftClose size={15} />}
          {!collapsed && 'Collapse'}
        </button>
      </aside>

      {/* Mobile drawer */}
      {drawerOpen && (
        <div className="fixed inset-0 z-50 lg:hidden">
          <div className="absolute inset-0 animate-fade-in bg-black/70" onClick={() => setDrawerOpen(false)} />
          <aside className="relative flex h-full w-[268px] animate-slide-in-right flex-col border-r border-line bg-canvas">
            <SidebarContent
              workspaceId={workspaceId}
              collapsed={false}
              badges={badges}
              remainingToday={overview?.mailboxes.remaining_today}
              mailboxes={mailboxes}
              onNavigate={() => setDrawerOpen(false)}
            />
          </aside>
        </div>
      )}

      <div className="flex min-w-0 flex-1 flex-col">
        <TopBar onOpenNav={() => setDrawerOpen(true)} />
        <main className="min-w-0 flex-1 overflow-auto">
          {/* Keyed on the path so navigating away from a crashed screen recovers. */}
          <ErrorBoundary resetKey={location.pathname}>
            <Outlet />
          </ErrorBoundary>
        </main>
      </div>

      <CommandPalette />
    </div>
  );
}

function SidebarContent({
  workspaceId,
  collapsed,
  badges,
  remainingToday,
  mailboxes,
  onNavigate,
}: {
  workspaceId: string;
  collapsed: boolean;
  badges: Record<string, number>;
  remainingToday?: number;
  mailboxes: Mailbox[];
  onNavigate?: () => void;
}) {
  return (
    <>
      <div className={cx('flex h-14 items-center border-b border-line', collapsed ? 'justify-center' : 'px-4')}>
        {collapsed ? (
          <Link to="/" aria-label="Okom by Koso, home" className="font-display text-2xl font-bold leading-none text-ink">
            O
          </Link>
        ) : (
          <Logo size="sm" />
        )}
      </div>

      <WorkspaceSwitcher collapsed={collapsed} />

      <nav className="flex-1 overflow-y-auto py-2">
        {NAV.map(({ to, label, icon: Icon, end }, index) => {
          const count = badges[to] ?? 0;
          return (
            <NavLink
              key={label}
              to={to ? `/w/${workspaceId}/${to}` : `/w/${workspaceId}`}
              end={end}
              onClick={onNavigate}
              title={collapsed ? label : undefined}
              className={({ isActive }) =>
                cx(
                  'group mx-2.5 my-0.5 flex items-center gap-3 rounded-xl px-3 py-2.5 text-sm transition-colors',
                  collapsed && 'justify-center px-0',
                  isActive
                    ? 'bg-ink font-medium text-canvas'
                    : 'text-ink-muted hover:bg-surface-hover hover:text-ink',
                )
              }
            >
              {!collapsed && <Ordinal n={index + 1} className="group-[.active]:opacity-70" />}
              <Icon size={16} className="shrink-0" />
              {!collapsed && (
                <>
                  <span className="min-w-0 flex-1 truncate">{label}</span>
                  {count > 0 && (
                    <span className="shrink-0 font-mono text-[10px] tabular-nums opacity-70">
                      {count > 99 ? '99+' : count}
                    </span>
                  )}
                </>
              )}
            </NavLink>
          );
        })}
      </nav>

      {!collapsed && remainingToday !== undefined && (
        <SendingBudget remaining={remainingToday} mailboxes={mailboxes} workspaceId={workspaceId} />
      )}
    </>
  );
}

/** A mailbox whose daily cap hasn't finished ramping up yet. */
function isRamping(mailbox: Mailbox): boolean {
  return (
    mailbox.warmup_days != null && mailbox.warmup_days * mailbox.warmup_daily_increment < mailbox.daily_cap
  );
}

/**
 * Today's remaining send capacity.
 *
 * Deliberately always on screen. Every mailbox has a daily cap and a warmup ramp, so a
 * campaign of 500 leads and one new mailbox will take a fortnight, and the only thing
 * worse than that constraint is discovering it on day three. "Sends left today" alone
 * doesn't say why that number is 15 instead of the cap, so the line beneath it spells out
 * the ramp: warmup_days x warmup_daily_increment, climbing toward daily_cap. warmup_days
 * counts the days the mailbox actually sent on, not the days since it was connected.
 */
function SendingBudget({
  remaining,
  mailboxes,
  workspaceId,
}: {
  remaining: number;
  mailboxes: Mailbox[];
  workspaceId: string;
}) {
  if (mailboxes.length === 0) {
    return (
      <Link
        to={`/w/${workspaceId}/settings?tab=mailboxes`}
        className="block border-t border-line px-4 py-3 transition-colors hover:bg-surface-hover"
      >
        <div className="font-mono text-2xs uppercase tracking-widest text-ink">No mailbox connected</div>
        <p className="mt-1 text-2xs text-ink-subtle">Connect one before you can send.</p>
      </Link>
    );
  }

  const active = mailboxes.filter((m) => m.status === 'active');
  const cap = active.reduce((sum, m) => sum + m.daily_cap, 0);
  const ramping = active.filter(isRamping);

  const rampNote =
    ramping.length === 0
      ? null
      : ramping.length === 1 && active.length === 1
        ? `Warm-up day ${ramping[0].warmup_days}: +${num(ramping[0].warmup_daily_increment)} per sending day, toward the ${num(ramping[0].daily_cap)}/day cap`
        : `${ramping.length} of ${active.length} mailboxes still ramping up toward their daily cap`;

  return (
    <div className="border-t border-line px-4 py-3">
      <div className="flex items-baseline justify-between">
        <span className="font-mono text-2xs uppercase tracking-widest text-ink-subtle">Sends left today</span>
        <span className="font-display text-xl leading-none text-ink">{num(remaining)}</span>
      </div>
      <Meter
        value={remaining}
        max={Math.max(remaining, cap)}
        tone={remaining === 0 ? 'caution' : 'live'}
        className="mt-2"
      />
      <p className="mt-1.5 text-2xs text-ink-subtle">
        {rampNote ?? `Across ${mailboxes.length} mailbox${mailboxes.length === 1 ? '' : 'es'}`}
      </p>
    </div>
  );
}

function WorkspaceSwitcher({ collapsed }: { collapsed: boolean }) {
  const { workspaces, workspace, setActive } = useWorkspaces();
  const navigate = useNavigate();

  function choose(id: string, close: () => void) {
    setActive(id);
    close();
    navigate(`/w/${id}`);
  }

  return (
    <div className="border-b border-line">
      <Menu
        trigger={({ toggle }) => (
          <button
            onClick={toggle}
            title={collapsed ? workspace?.name : undefined}
            className={cx(
              'flex w-full items-center gap-2.5 px-4 py-3 text-left transition-colors hover:bg-surface-hover',
              collapsed && 'justify-center px-0',
            )}
          >
            <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-lg bg-lime font-display text-xs text-ink">
              {initials(workspace?.name ?? 'O')}
            </span>
            {!collapsed && (
              <>
                <span className="min-w-0 flex-1">
                  <span className="block truncate text-sm font-medium text-ink">
                    {workspace?.name ?? 'Select workspace'}
                  </span>
                  <span className="block truncate font-mono text-2xs text-ink-subtle">
                    {workspace ? `${exact(workspace.credit_balance)} credits` : ''}
                  </span>
                </span>
                <ChevronsUpDown size={14} className="shrink-0 text-ink-subtle" />
              </>
            )}
          </button>
        )}
      >
        {(close) => (
          <>
            <div className="px-2.5 py-1.5 font-mono text-2xs uppercase tracking-widest text-ink-subtle">
              Workspaces
            </div>
            {workspaces.map((item) => (
              <MenuItem
                key={item.id}
                selected={item.id === workspace?.id}
                onClick={() => choose(item.id, close)}
              >
                {item.name}
              </MenuItem>
            ))}
            <div className="my-1 h-px bg-line" />
            <MenuItem icon={<Plus size={14} />} onClick={() => { close(); navigate('/onboarding'); }}>
              New workspace
            </MenuItem>
          </>
        )}
      </Menu>
    </div>
  );
}

/** Page-level chrome: nav toggle on mobile, search shortcut, credits, account. */
function TopBar({ onOpenNav }: { onOpenNav: () => void }) {
  const { workspace } = useWorkspaces();
  const { data: session } = useSession();
  const navigate = useNavigate();
  const { workspaceId = '' } = useParams();
  // Asked once per mount rather than kept in a store: it decides one menu item and one
  // pill, and a stale answer would offer a link the API refuses anyway. `pending` rides
  // along on the same call so a new access request is visible without polling.
  const [operator, setOperator] = useState({ isAdmin: false, pending: 0 });

  useEffect(() => {
    let cancelled = false;
    void api
      .me()
      .then((me) => {
        if (!cancelled) setOperator({ isAdmin: me.is_admin, pending: me.beta_pending });
      })
      .catch(() => undefined);
    return () => {
      cancelled = true;
    };
  }, []);

  const user = session?.user;
  const lowCredits = (workspace?.credit_balance ?? 0) < 500;

  return (
    <header className="flex h-14 shrink-0 items-center gap-3 border-b border-line bg-canvas px-4">
      <button
        className="btn-ghost h-9 w-9 lg:hidden"
        onClick={onOpenNav}
        aria-label="Open navigation"
      >
        <MenuIcon size={18} />
      </button>

      {/* A visible affordance for Cmd+K. A shortcut nobody can discover is not a feature. */}
      <button
        onClick={openCommandPalette}
        className="flex h-9 min-w-0 flex-1 items-center gap-2 rounded-xl border border-line bg-surface px-3 text-sm text-ink-subtle transition-colors hover:border-line-strong sm:max-w-xs"
      >
        <Search size={14} className="shrink-0" />
        <span className="min-w-0 flex-1 truncate text-left">Search</span>
        <kbd className="kbd hidden sm:inline-flex">⌘K</kbd>
      </button>

      <div className="flex-1" />

      {/* For an operator this slot is the beta queue rather than a label: periwinkle is
          "stopped until you look at it", which is exactly what a pending request is. */}
      {operator.isAdmin ? (
        <Link
          to="/admin"
          title="Closed-beta requests"
          className={cx(
            'hidden items-center gap-1.5 rounded-md px-2 py-1 font-mono text-2xs uppercase tracking-widest transition-colors md:inline-flex',
            operator.pending > 0
              ? 'bg-peri text-ink hover:opacity-90'
              : 'border border-line text-ink-muted hover:border-line-strong hover:text-ink',
          )}
        >
          <ShieldCheck size={12} />
          {operator.pending > 0 ? `${num(operator.pending)} waiting` : 'Closed beta'}
        </Link>
      ) : (
        <span className="hidden items-center rounded-md bg-peri px-2 py-1 font-mono text-2xs uppercase tracking-widest text-ink md:inline-flex">
          Closed beta
        </span>
      )}

      <Link
        to={`/w/${workspaceId}/settings?tab=billing`}
        className={cx(
          'hidden items-center gap-1.5 px-2.5 py-1.5 text-xs transition-colors sm:flex',
          lowCredits ? 'text-caution hover:bg-caution-soft' : 'text-ink-muted hover:bg-surface-hover',
        )}
        title="Credit balance"
      >
        <Coins size={14} />
        {exact(workspace?.credit_balance ?? 0)}
        {lowCredits && <Badge tone="caution">Low</Badge>}
      </Link>

      <Menu
        align="right"
        trigger={({ toggle }) => (
          <button
            onClick={toggle}
            aria-label="Account menu"
            className="flex h-8 w-8 items-center justify-center rounded-full bg-ink text-2xs font-semibold text-canvas transition-colors hover:bg-brand-hover"
          >
            {initials(user?.name || user?.email || '?')}
          </button>
        )}
      >
        {(close) => (
          <>
            <div className="border-b border-line px-2.5 pb-2 pt-1.5">
              <div className="truncate text-sm font-medium text-ink">{user?.name || 'Account'}</div>
              <div className="truncate text-2xs text-ink-subtle">{user?.email}</div>
            </div>
            <MenuItem
              icon={<User size={14} />}
              onClick={() => {
                close();
                navigate(`/w/${workspaceId}/settings?tab=team`);
              }}
            >
              Team
            </MenuItem>
            {operator.isAdmin && (
              <MenuItem
                icon={<ShieldCheck size={14} />}
                onClick={() => {
                  close();
                  navigate('/admin');
                }}
              >
                <span className="flex items-center justify-between gap-2">
                  Beta console
                  {/* The pill above is hidden below md; this is how the count reaches a phone. */}
                  {operator.pending > 0 && <Badge tone="waiting">{num(operator.pending)}</Badge>}
                </span>
              </MenuItem>
            )}
            <MenuItem icon={<LogOut size={14} />} danger onClick={() => void signOut()}>
              Sign out
            </MenuItem>
          </>
        )}
      </Menu>
    </header>
  );
}

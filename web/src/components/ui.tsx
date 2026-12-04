/**
 * The primitive library.
 *
 * Everything visual that appears more than once lives here, so a screen is written in
 * terms of Button, Card and StatTile rather than in terms of padding values. The old file
 * held four helpers and every page reimplemented the rest inline, which is why no two
 * loading states, empty states or tables in the app looked alike.
 */
import {
  createContext,
  useCallback,
  useContext,
  useEffect,
  useId,
  useMemo,
  useRef,
  useState,
  type ButtonHTMLAttributes,
  type ReactNode,
} from 'react';
import { createPortal } from 'react-dom';
import { AlertCircle, Check, ChevronDown, Info, Loader2, X } from 'lucide-react';

export function cx(...parts: (string | false | null | undefined)[]): string {
  return parts.filter(Boolean).join(' ');
}

// ─── Loading ─────────────────────────────────────────────────────────────────

export function Spinner({ size = 16, className }: { size?: number; className?: string }) {
  return <Loader2 size={size} className={cx('animate-spin', className)} aria-hidden />;
}

export function FullPageSpinner({ label = 'Loading' }: { label?: string }) {
  return (
    <div className="min-h-screen flex flex-col items-center justify-center gap-3 text-ink-subtle">
      <Spinner size={22} />
      <span className="text-sm">{label}</span>
    </div>
  );
}

/**
 * A grey block the shape of the content that is coming.
 *
 * Preferred over a spinner wherever the layout is known in advance: the page paints its
 * final shape immediately and then fills in, instead of collapsing to a centred spinner
 * and jumping when the data lands.
 */
export function Skeleton({ className }: { className?: string }) {
  return <div className={cx('skeleton', className)} aria-hidden />;
}

export function SkeletonText({ lines = 3, className }: { lines?: number; className?: string }) {
  return (
    <div className={cx('space-y-2', className)}>
      {Array.from({ length: lines }).map((_, index) => (
        <Skeleton
          key={index}
          className={cx('h-3', index === lines - 1 ? 'w-2/3' : 'w-full')}
        />
      ))}
    </div>
  );
}

export function SkeletonTable({ rows = 6, columns = 5 }: { rows?: number; columns?: number }) {
  return (
    <div className="card overflow-hidden" aria-busy>
      <div className="flex gap-4 border-b border-line bg-surface-sunken px-3 py-2.5">
        {Array.from({ length: columns }).map((_, index) => (
          <Skeleton key={index} className="h-3 flex-1" />
        ))}
      </div>
      {Array.from({ length: rows }).map((_, row) => (
        <div key={row} className="flex gap-4 border-b border-line/60 px-3 py-3 last:border-0">
          {Array.from({ length: columns }).map((_, column) => (
            <Skeleton key={column} className="h-3 flex-1" />
          ))}
        </div>
      ))}
    </div>
  );
}

// ─── Buttons ─────────────────────────────────────────────────────────────────

type ButtonProps = ButtonHTMLAttributes<HTMLButtonElement> & {
  variant?: 'primary' | 'secondary' | 'ghost' | 'danger';
  size?: 'sm' | 'md' | 'lg';
  loading?: boolean;
  icon?: ReactNode;
};

const SIZES = {
  sm: 'h-8 px-2.5 text-xs',
  md: 'h-9 px-3.5',
  lg: 'h-10 px-4',
};

/**
 * Written out rather than built as `btn-${variant}`.
 *
 * Tailwind only emits a components-layer class it can actually see in the source, and an
 * interpolated name is invisible to that scan. `btn-danger` was the one variant that
 * appears nowhere else in the app, so it was being purged: every destructive button in
 * the product rendered with no fill and ink text, looking like a link.
 */
const VARIANTS = {
  primary: 'btn-primary',
  secondary: 'btn-secondary',
  ghost: 'btn-ghost',
  danger: 'btn-danger',
} as const;

export function Button({
  variant = 'secondary',
  size = 'md',
  loading = false,
  icon,
  children,
  className,
  disabled,
  ...rest
}: ButtonProps) {
  return (
    <button
      className={cx(VARIANTS[variant], SIZES[size], className)}
      disabled={disabled || loading}
      // Announced to screen readers, which otherwise see only a disabled button.
      aria-busy={loading || undefined}
      {...rest}
    >
      {loading ? <Spinner size={size === 'sm' ? 12 : 14} /> : icon}
      {children}
    </button>
  );
}

/** A square button that is only an icon. Needs a label, since it has no text. */
export function IconButton({
  label,
  icon,
  size = 'md',
  variant = 'ghost',
  className,
  ...rest
}: Omit<ButtonProps, 'children' | 'icon'> & { label: string; icon: ReactNode }) {
  return (
    <button
      className={cx(
        VARIANTS[variant],
        size === 'sm' ? 'h-7 w-7' : 'h-9 w-9',
        'shrink-0',
        className,
      )}
      title={label}
      aria-label={label}
      {...rest}
    >
      {icon}
    </button>
  );
}

// ─── Surfaces ────────────────────────────────────────────────────────────────

export function Card({
  children,
  className,
  interactive = false,
}: {
  children: ReactNode;
  className?: string;
  interactive?: boolean;
}) {
  return <div className={cx(interactive ? 'card-interactive' : 'card', className)}>{children}</div>;
}

export function SectionHeader({
  title,
  description,
  actions,
}: {
  title: string;
  description?: string;
  actions?: ReactNode;
}) {
  return (
    <div className="flex items-start justify-between gap-4 flex-wrap">
      <div className="min-w-0">
        <h2 className="font-mono text-xs uppercase tracking-widest text-ink">{title}</h2>
        {description && <p className="text-xs text-ink-muted mt-0.5 max-w-prose">{description}</p>}
      </div>
      {actions && <div className="flex items-center gap-2 shrink-0">{actions}</div>}
    </div>
  );
}

export function PageHeader({
  title,
  description,
  actions,
  meta,
}: {
  title: ReactNode;
  description?: ReactNode;
  actions?: ReactNode;
  meta?: ReactNode;
}) {
  return (
    <header className="flex items-start justify-between gap-4 flex-wrap">
      <div className="min-w-0">
        <h1 className="font-display text-3xl leading-none text-ink">{title}</h1>
        {description && <p className="text-sm text-ink-muted mt-1 max-w-prose">{description}</p>}
        {meta && (
          <div className="flex items-center gap-x-4 gap-y-1 mt-2 flex-wrap text-xs text-ink-subtle">
            {meta}
          </div>
        )}
      </div>
      {actions && <div className="flex items-center gap-2 shrink-0">{actions}</div>}
    </header>
  );
}

/**
 * The screen shown when there is nothing yet.
 *
 * Always carries an action. An empty state that only says "no data" leaves the user to
 * work out what to do next, which is the moment most trials end.
 */
export function EmptyState({
  icon,
  title,
  description,
  action,
  compact = false,
}: {
  icon?: ReactNode;
  title: string;
  description?: string;
  action?: ReactNode;
  compact?: boolean;
}) {
  return (
    <div
      className={cx(
        'card flex flex-col items-center text-center',
        compact ? 'px-6 py-8' : 'px-6 py-14',
      )}
    >
      {icon && (
        <div className="mb-3 flex h-10 w-10 items-center justify-center rounded-full bg-peri text-ink">
          {icon}
        </div>
      )}
      <p className="text-sm font-medium text-ink">{title}</p>
      {description && (
        <p className="mt-1.5 max-w-sm text-xs leading-relaxed text-ink-muted">{description}</p>
      )}
      {action && <div className="mt-4">{action}</div>}
    </div>
  );
}

// ─── Feedback ────────────────────────────────────────────────────────────────

export function ErrorNote({
  children,
  onRetry,
}: {
  children: ReactNode;
  onRetry?: () => void;
}) {
  if (!children) return null;
  return (
    <div
      role="alert"
      className="flex items-start gap-2 rounded-lg border px-3 py-2 text-sm"
      style={{
        color: 'var(--critical)',
        background: 'var(--critical-soft)',
        borderColor: 'var(--critical-soft)',
      }}
    >
      <AlertCircle size={15} className="mt-0.5 shrink-0" />
      <span className="min-w-0 flex-1">{children}</span>
      {onRetry && (
        <button className="shrink-0 font-medium underline underline-offset-2" onClick={onRetry}>
          Retry
        </button>
      )}
    </div>
  );
}

export function InfoNote({ children }: { children: ReactNode }) {
  return (
    <div
      className="flex items-start gap-2 rounded-lg border px-3 py-2 text-xs"
      style={{
        color: 'var(--info)',
        background: 'var(--info-soft)',
        borderColor: 'var(--info-soft)',
      }}
    >
      <Info size={14} className="mt-0.5 shrink-0" />
      <span>{children}</span>
    </div>
  );
}

// ─── Form ────────────────────────────────────────────────────────────────────

export function Field({
  label,
  hint,
  error,
  required,
  children,
}: {
  label: string;
  hint?: ReactNode;
  error?: string | null;
  required?: boolean;
  children: ReactNode;
}) {
  return (
    <div>
      <label className="label">
        {label}
        {required && <span className="ml-0.5 text-critical">*</span>}
      </label>
      {children}
      {error ? (
        <p className="mt-1.5 text-xs text-critical">{error}</p>
      ) : (
        hint && <div className="mt-1.5 text-xs text-ink-subtle leading-relaxed">{hint}</div>
      )}
    </div>
  );
}

export function Toggle({
  checked,
  onChange,
  label,
  description,
  disabled,
}: {
  checked: boolean;
  onChange: (value: boolean) => void;
  label: string;
  description?: string;
  disabled?: boolean;
}) {
  return (
    <div className="flex items-start justify-between gap-4">
      <div className="min-w-0">
        <div className="text-sm font-medium text-ink">{label}</div>
        {description && <p className="text-xs text-ink-muted mt-0.5">{description}</p>}
      </div>
      <button
        type="button"
        role="switch"
        aria-checked={checked}
        aria-label={label}
        disabled={disabled}
        onClick={() => onChange(!checked)}
        className={cx(
          'relative h-6 w-11 shrink-0 rounded-full border transition-colors disabled:opacity-50',
          checked ? 'border-ink bg-ink' : 'border-line-strong bg-surface-sunken',
        )}
      >
        <span
          className={cx(
            'absolute left-0.5 top-0.5 h-[18px] w-[18px] rounded-full transition-transform',
            checked ? 'translate-x-5 bg-lime' : 'bg-ink-muted',
          )}
        />
      </button>
    </div>
  );
}

/** A styled native select — keeps keyboard and mobile behaviour for free. */
export function Select({
  value,
  onChange,
  options,
  className,
  'aria-label': ariaLabel,
}: {
  value: string;
  onChange: (value: string) => void;
  options: { value: string; label: string }[];
  className?: string;
  'aria-label'?: string;
}) {
  return (
    <div className={cx('relative', className)}>
      <select
        className="input appearance-none pr-8"
        value={value}
        aria-label={ariaLabel}
        onChange={(event) => onChange(event.target.value)}
      >
        {options.map((option) => (
          <option key={option.value} value={option.value}>
            {option.label}
          </option>
        ))}
      </select>
      <ChevronDown
        size={14}
        className="pointer-events-none absolute right-2.5 top-1/2 -translate-y-1/2 text-ink-subtle"
      />
    </div>
  );
}

// ─── Status ──────────────────────────────────────────────────────────────────

export type Tone =
  | 'live'
  | 'waiting'
  | 'positive'
  | 'caution'
  | 'critical'
  | 'info'
  | 'neutral'
  | 'brand';

/**
 * The two accents carry meaning, and only these two things:
 *
 *   live    (lime)        something is moving right now, without you
 *   waiting (periwinkle)  something is stopped until you look at it
 *
 * Everything else stays functional: green for a good outcome, amber for a warning, red
 * for a failure, ink for plain information. Reserving the accents for those two states is
 * what makes a lime badge mean something at a glance instead of being decoration.
 *
 * `color` is the text colour drawn on `background`; `solid` is the colour to fill a shape
 * with (a meter bar, a chart series, an icon). They differ for the accents, because lime
 * and periwinkle are tints: their text is ink, and the accent itself does the filling.
 */
const TONE_VARS: Record<Tone, { color: string; background: string; solid: string }> = {
  live: { color: 'var(--ink)', background: 'var(--lime)', solid: 'var(--lime)' },
  waiting: { color: 'var(--ink)', background: 'var(--peri)', solid: 'var(--peri)' },
  positive: {
    color: 'var(--positive)',
    background: 'var(--positive-soft)',
    solid: 'var(--positive)',
  },
  caution: { color: 'var(--caution)', background: 'var(--caution-soft)', solid: 'var(--caution)' },
  critical: {
    color: 'var(--critical)',
    background: 'var(--critical-soft)',
    solid: 'var(--critical)',
  },
  info: { color: 'var(--info)', background: 'var(--info-soft)', solid: 'var(--info)' },
  brand: { color: 'var(--brand)', background: 'var(--brand-soft)', solid: 'var(--brand)' },
  neutral: {
    color: 'var(--ink-muted)',
    background: 'var(--surface-hover)',
    solid: 'var(--ink-muted)',
  },
};

/**
 * Every status string the API can produce, mapped to a tone.
 *
 * One table rather than a `stageStyle` helper per component — the lead table, the canvas
 * and the campaign list were each classifying the same strings differently, so a lead
 * could be amber in one place and grey in another.
 */
const STATUS_TONES: Record<string, Tone> = {
  // Campaign and run
  draft: 'neutral',
  ready: 'info',
  running: 'live',
  paused: 'caution',
  completed: 'positive',
  failed: 'critical',
  // Node runs
  pending: 'neutral',
  waiting: 'waiting',
  skipped: 'neutral',
  // Lead stages
  discovered: 'neutral',
  researching: 'live',
  awaiting_review: 'waiting',
  approved: 'positive',
  rejected: 'critical',
  enrolled: 'info',
  contacted: 'live',
  replied: 'positive',
  closed: 'neutral',
  // Beta access requests. `pending` is shared with node runs above and stays neutral:
  // one string, two domains, and recolouring it here would repaint every queued node.
  invited: 'info',
  redeemed: 'positive',
  declined: 'neutral',
  // Brand research
  auto: 'caution',
  edited: 'positive',
  // Mailboxes and messages
  active: 'live',
  error: 'critical',
  sent: 'live',
  bounced: 'critical',
  received: 'waiting',
  unsubscribed: 'neutral',
};

export function toneFor(status: string): Tone {
  return STATUS_TONES[status] ?? 'neutral';
}

export function Badge({
  status,
  tone,
  children,
  dot = false,
}: {
  status?: string;
  tone?: Tone;
  children?: ReactNode;
  dot?: boolean;
}) {
  const resolved = tone ?? toneFor(status ?? '');
  const vars = TONE_VARS[resolved];
  return (
    <span
      className="inline-flex items-center gap-1.5 whitespace-nowrap rounded-md px-1.5 py-0.5 font-mono text-2xs uppercase tracking-wider"
      style={{ color: vars.color, background: vars.background }}
    >
      {dot && (
        <span
          className={cx('h-1.5 w-1.5 rounded-full', resolved === 'brand' && 'animate-pulse')}
          style={{ background: vars.color }}
        />
      )}
      {children ?? (status ? status.replace(/_/g, ' ') : null)}
    </span>
  );
}

/** A labelled number. The unit of a dashboard. */
export function StatTile({
  label,
  value,
  sub,
  icon,
  tone = 'neutral',
  trend,
}: {
  label: string;
  value: ReactNode;
  sub?: ReactNode;
  icon?: ReactNode;
  tone?: Tone;
  trend?: ReactNode;
}) {
  return (
    <div className="card p-4">
      <div className="flex items-center justify-between gap-2">
        <span className="font-mono text-2xs uppercase tracking-widest text-ink-subtle">
          {label}
        </span>
        {icon && <span style={{ color: TONE_VARS[tone].color }}>{icon}</span>}
      </div>
      <div className="mt-2 flex items-baseline gap-2">
        <span className="font-display text-3xl leading-none text-ink">{value}</span>
        {trend}
      </div>
      {sub && <p className="mt-1 text-xs text-ink-muted">{sub}</p>}
    </div>
  );
}

/** A horizontal bar. Used for funnels, quotas and per-step sequence performance. */
export function Meter({
  value,
  max,
  tone = 'brand',
  className,
}: {
  value: number;
  max: number;
  tone?: Tone;
  className?: string;
}) {
  const share = max > 0 ? Math.min(100, (value / max) * 100) : 0;
  return (
    <div
      className={cx('h-1.5 w-full overflow-hidden rounded-full bg-surface-hover', className)}
      role="progressbar"
      aria-valuenow={value}
      aria-valuemin={0}
      aria-valuemax={max}
    >
      <div
        className="h-full rounded-full transition-[width] duration-500"
        style={{ width: `${share}%`, background: TONE_VARS[tone].solid }}
      />
    </div>
  );
}

/**
 * A 14- or 30-point bar chart, small enough to sit inside a card.
 *
 * Hand-drawn with divs rather than pulling in a charting library: two series of daily
 * counts do not justify 40kb of JavaScript, and this stays theme-aware for free.
 */
export function Sparkbars({
  data,
  height = 44,
}: {
  data: { day: string; sent: number; replied: number }[];
  height?: number;
}) {
  const peak = Math.max(1, ...data.map((point) => point.sent));
  return (
    <div className="flex items-end gap-[3px]" style={{ height }}>
      {data.map((point) => (
        <div
          key={point.day}
          className="group relative flex-1 rounded-sm bg-surface-hover"
          style={{ height: '100%' }}
          title={`${point.day}: ${point.sent} sent, ${point.replied} replied`}
        >
          <div
            className="absolute bottom-0 w-full rounded-sm transition-all"
            style={{ height: `${(point.sent / peak) * 100}%`, background: 'var(--lime)' }}
          />
          <div
            className="absolute bottom-0 w-full rounded-sm"
            style={{
              height: `${(point.replied / peak) * 100}%`,
              background: 'var(--ink)',
            }}
          />
        </div>
      ))}
    </div>
  );
}

// ─── Overlays ────────────────────────────────────────────────────────────────

/**
 * Shared behaviour for anything that floats above the page.
 *
 * Escape closes it, the background stops scrolling, and focus moves into the panel so a
 * keyboard user is not left tabbing through the page behind it.
 */
function useOverlay(onClose: () => void) {
  const ref = useRef<HTMLDivElement>(null);

  // Held in a ref, and the effect runs exactly once. Callers pass an inline arrow for
  // `onClose`, which is a new function on every render -- depending on it directly would
  // tear the effect down and re-run it constantly, and the `focus()` inside would pull
  // focus off whatever input the user was typing into.
  const close = useRef(onClose);
  close.current = onClose;

  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        event.stopPropagation();
        close.current();
      }
    };
    document.addEventListener('keydown', onKey);
    const overflow = document.body.style.overflow;
    document.body.style.overflow = 'hidden';
    ref.current?.focus();

    return () => {
      document.removeEventListener('keydown', onKey);
      document.body.style.overflow = overflow;
      previous?.focus?.();
    };
  }, []);

  return ref;
}

export function Modal({
  title,
  description,
  onClose,
  children,
  footer,
  width = 'md',
}: {
  title: string;
  description?: string;
  onClose: () => void;
  children?: ReactNode;
  footer?: ReactNode;
  width?: 'sm' | 'md' | 'lg';
}) {
  const ref = useOverlay(onClose);
  const titleId = useId();
  const widths = { sm: 'max-w-sm', md: 'max-w-lg', lg: 'max-w-2xl' };

  return createPortal(
    <div className="fixed inset-0 z-50 flex items-center justify-center p-4">
      <div
        className="absolute inset-0 animate-fade-in bg-black/60 backdrop-blur-[2px]"
        onClick={onClose}
      />
      <div
        ref={ref}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        aria-labelledby={titleId}
        className={cx(
          'relative w-full animate-scale-in rounded-xl border border-line bg-surface-raised shadow-overlay',
          widths[width],
        )}
      >
        <div className="flex items-start justify-between gap-4 border-b border-line px-5 py-4">
          <div className="min-w-0">
            <h2 id={titleId} className="text-sm font-semibold text-ink">
              {title}
            </h2>
            {description && <p className="mt-1 text-xs text-ink-muted">{description}</p>}
          </div>
          <IconButton label="Close" size="sm" icon={<X size={15} />} onClick={onClose} />
        </div>
        {children && <div className="max-h-[70vh] overflow-auto px-5 py-4">{children}</div>}
        {footer && (
          <div className="flex items-center justify-end gap-2 border-t border-line px-5 py-3">
            {footer}
          </div>
        )}
      </div>
    </div>,
    document.body,
  );
}

/** A panel that slides in from the right. For detail views that keep their context. */
export function Drawer({
  title,
  subtitle,
  onClose,
  children,
  footer,
  width = 'w-full sm:w-[520px]',
}: {
  title: ReactNode;
  subtitle?: ReactNode;
  onClose: () => void;
  children: ReactNode;
  footer?: ReactNode;
  width?: string;
}) {
  const ref = useOverlay(onClose);

  return createPortal(
    <div className="fixed inset-0 z-50 flex justify-end">
      <div className="absolute inset-0 animate-fade-in bg-black/50" onClick={onClose} />
      <div
        ref={ref}
        tabIndex={-1}
        role="dialog"
        aria-modal="true"
        className={cx(
          'relative flex animate-slide-in-right flex-col border-l border-line bg-surface shadow-overlay',
          width,
        )}
      >
        <div className="flex items-start justify-between gap-3 border-b border-line px-5 py-4">
          <div className="min-w-0">
            <div className="truncate text-sm font-semibold text-ink">{title}</div>
            {subtitle && <div className="mt-0.5 truncate text-xs text-ink-muted">{subtitle}</div>}
          </div>
          <IconButton label="Close" size="sm" icon={<X size={15} />} onClick={onClose} />
        </div>
        <div className="flex-1 overflow-auto px-5 py-4">{children}</div>
        {footer && <div className="border-t border-line px-5 py-3">{footer}</div>}
      </div>
    </div>,
    document.body,
  );
}

/** A dropdown anchored to its trigger, closing on outside click or Escape. */
export function Menu({
  trigger,
  children,
  align = 'left',
  className,
}: {
  trigger: (props: { open: boolean; toggle: () => void }) => ReactNode;
  children: (close: () => void) => ReactNode;
  align?: 'left' | 'right';
  className?: string;
}) {
  const [open, setOpen] = useState(false);
  const container = useRef<HTMLDivElement>(null);
  const close = useCallback(() => setOpen(false), []);

  useEffect(() => {
    if (!open) return;
    const onPointer = (event: MouseEvent) => {
      if (!container.current?.contains(event.target as Node)) setOpen(false);
    };
    const onKey = (event: KeyboardEvent) => event.key === 'Escape' && setOpen(false);
    document.addEventListener('mousedown', onPointer);
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('mousedown', onPointer);
      document.removeEventListener('keydown', onKey);
    };
  }, [open]);

  return (
    <div className={cx('relative', className)} ref={container}>
      {trigger({ open, toggle: () => setOpen((value) => !value) })}
      {open && (
        <div
          role="menu"
          className={cx(
            'absolute top-full z-40 mt-1 min-w-[200px] animate-slide-up rounded-xl border border-line bg-surface-raised p-1 shadow-overlay',
            align === 'right' ? 'right-0' : 'left-0',
          )}
        >
          {children(close)}
        </div>
      )}
    </div>
  );
}

export function MenuItem({
  children,
  onClick,
  icon,
  danger = false,
  selected = false,
}: {
  children: ReactNode;
  onClick?: () => void;
  icon?: ReactNode;
  danger?: boolean;
  selected?: boolean;
}) {
  return (
    <button
      role="menuitem"
      onClick={onClick}
      className={cx(
        'flex w-full items-center gap-2.5 rounded-lg px-2.5 py-2 text-left text-sm transition-colors',
        danger ? 'text-critical hover:bg-critical-soft' : 'text-ink-muted hover:bg-surface-hover hover:text-ink',
      )}
    >
      {icon && <span className="shrink-0">{icon}</span>}
      <span className="min-w-0 flex-1 truncate">{children}</span>
      {selected && <Check size={14} className="shrink-0 text-ink" />}
    </button>
  );
}

// ─── Tabs ────────────────────────────────────────────────────────────────────

export function Tabs<T extends string>({
  value,
  onChange,
  tabs,
}: {
  value: T;
  onChange: (value: T) => void;
  tabs: { value: T; label: string; count?: number; icon?: ReactNode }[];
}) {
  return (
    <div role="tablist" className="flex gap-1 overflow-x-auto border-b border-line">
      {tabs.map((tab) => {
        const active = tab.value === value;
        return (
          <button
            key={tab.value}
            role="tab"
            aria-selected={active}
            onClick={() => onChange(tab.value)}
            className={cx(
              '-mb-px flex shrink-0 items-center gap-2 border-b-2 px-3 py-2.5 text-sm transition-colors',
              active
                ? 'border-ink text-ink'
                : 'border-transparent text-ink-muted hover:text-ink',
            )}
          >
            {tab.icon}
            {tab.label}
            {tab.count !== undefined && tab.count > 0 && (
              <span
                className={cx(
                  'rounded-md px-1.5 py-0.5 font-mono text-[10px] tabular-nums',
                  active ? 'bg-lime text-ink' : 'bg-surface-hover text-ink-subtle',
                )}
              >
                {tab.count}
              </span>
            )}
          </button>
        );
      })}
    </div>
  );
}

// ─── Toasts ──────────────────────────────────────────────────────────────────

type Toast = { id: number; message: string; tone: Tone; action?: { label: string; onClick: () => void } };

type ToastApi = {
  success: (message: string) => void;
  error: (message: string) => void;
  info: (message: string, action?: Toast['action']) => void;
};

const ToastContext = createContext<ToastApi | null>(null);

/**
 * Transient confirmation for actions that succeeded.
 *
 * The app previously reported success by silently changing something on screen, which
 * left the user unsure whether a click registered. Errors still surface inline where the
 * failure happened; toasts are for "that worked".
 */
export function ToastProvider({ children }: { children: ReactNode }) {
  const [toasts, setToasts] = useState<Toast[]>([]);
  const nextId = useRef(1);

  const push = useCallback((message: string, tone: Tone, action?: Toast['action']) => {
    const id = nextId.current++;
    setToasts((current) => [...current, { id, message, tone, action }]);
    // Errors linger; a success message that outstays its welcome is noise.
    setTimeout(() => setToasts((current) => current.filter((t) => t.id !== id)),
      tone === 'critical' ? 7000 : 4000);
  }, []);

  // Stable, because `push` is: a changing context value would re-render every consumer
  // in the app each time a toast appears or expires.
  const api = useMemo<ToastApi>(
    () => ({
      success: (message) => push(message, 'positive'),
      error: (message) => push(message, 'critical'),
      info: (message, action) => push(message, 'info', action),
    }),
    [push],
  );

  return (
    <ToastContext.Provider value={api}>
      {children}
      <div
        className="pointer-events-none fixed bottom-4 right-4 z-[60] flex w-[min(360px,calc(100vw-2rem))] flex-col gap-2"
        // Announced without stealing focus.
        role="status"
        aria-live="polite"
      >
        {toasts.map((toast) => (
          <div
            key={toast.id}
            className="pointer-events-auto flex animate-slide-up items-start gap-2.5 rounded-xl border border-line bg-surface-raised px-3.5 py-3 shadow-overlay"
          >
            <span className="mt-0.5 shrink-0" style={{ color: TONE_VARS[toast.tone].color }}>
              {toast.tone === 'critical' ? <AlertCircle size={15} /> : <Check size={15} />}
            </span>
            <span className="min-w-0 flex-1 text-sm text-ink">{toast.message}</span>
            {toast.action && (
              <button
                className="shrink-0 text-xs font-medium text-ink underline underline-offset-2"
                onClick={() => {
                  toast.action?.onClick();
                  setToasts((current) => current.filter((t) => t.id !== toast.id));
                }}
              >
                {toast.action.label}
              </button>
            )}
            <button
              className="shrink-0 text-ink-subtle hover:text-ink"
              aria-label="Dismiss"
              onClick={() => setToasts((current) => current.filter((t) => t.id !== toast.id))}
            >
              <X size={14} />
            </button>
          </div>
        ))}
      </div>
    </ToastContext.Provider>
  );
}

export function useToast(): ToastApi {
  const context = useContext(ToastContext);
  // A no-op fallback so a component rendered outside the provider (a test, a stray
  // portal) does not crash the page over a status message.
  return (
    context ?? {
      success: () => undefined,
      error: () => undefined,
      info: () => undefined,
    }
  );
}

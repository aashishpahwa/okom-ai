/**
 * The Okom by Koso identity, as components.
 *
 * The wordmark, the mono eyebrow, the `/01` ordinal and the live-state chip live here so
 * a page never hand-writes them. Okom is a Koso product; the Koso mark sits beside the
 * wordmark as a byline, never recoloured.
 */
import type { ReactNode } from 'react';
import { Link } from 'react-router-dom';
import kosoLogo from '@/assets/koso-logo.svg';
import { cx } from '@/components/ui';

/**
 * The wordmark: "okom" in cream on an ink pill, with "by" and the Koso mark beside it.
 *
 * The mark is built from the design tokens rather than shipped as artwork, so the word
 * stays real text: selectable, set in Bricolage at whatever size the caller asks for, and
 * made of the same pill the buttons in `ui.tsx` are. The static files in `web/public`
 * (favicon, touch icon, social card) are the only places the mark is a picture, because
 * a browser tab cannot wait for a webfont.
 */
export function Logo({
  to = '/',
  size = 'md',
  inverted = false,
  className,
}: {
  to?: string;
  size?: 'sm' | 'md' | 'lg';
  /** On an ink surface: the pill flips to cream, the word to ink. */
  inverted?: boolean;
  className?: string;
}) {
  const wordmark = { sm: 'text-xl', md: 'text-2xl', lg: 'text-4xl' }[size];
  const pad = { sm: 'px-3 py-1', md: 'px-3.5 py-1.5', lg: 'px-5 py-2.5' }[size];
  const dot = { sm: 'h-1.5 w-1.5', md: 'h-2 w-2', lg: 'h-3 w-3' }[size];
  const gap = { sm: 'gap-1', md: 'gap-1.5', lg: 'gap-2' }[size];
  const mark = { sm: 'h-2.5', md: 'h-3', lg: 'h-4' }[size];
  const by = { sm: 'text-[9px]', md: 'text-[10px]', lg: 'text-xs' }[size];

  return (
    <Link
      to={to}
      aria-label="Okom by Koso, home"
      className={cx('inline-flex items-center gap-2.5 leading-none', className)}
    >
      <span
        className={cx(
          'inline-flex items-baseline rounded-full',
          gap,
          pad,
          inverted ? 'bg-canvas text-ink' : 'bg-brand text-brand-ink',
        )}
      >
        {/* `font-sans` and not `font-display`, though both resolve to Bricolage: the
            `.font-display` utility in index.css pins font-weight to 600 and, being in the
            same layer, silently beats `font-bold`. The wordmark is drawn at 700 in
            web/public/og.png, so it has to be 700 here too. The tracking that
            `.font-display` would have supplied is set explicitly instead. */}
        <span className={cx('font-sans font-bold tracking-[-0.03em]', wordmark)}>okom</span>
        {/* The lime is the full stop of "okom.", not a status lamp. Lime means `live`
            everywhere else in the product and is never decoration, so the one place it
            sits permanently is a letterform: leave it, or the wordmark loses its period. */}
        <span className={cx('shrink-0 rounded-full bg-lime', dot)} aria-hidden="true" />
      </span>
      {/* Baseline, not centre: an image centred on the byline's line box sits visibly
          below "BY", because the line box carries descender space the caps do not use.
          An image's baseline is its bottom edge, so this puts the Koso mark and "BY" on
          one line. */}
      <span
        className={cx(
          'inline-flex items-baseline gap-1.5 font-mono uppercase tracking-widest',
          by,
          inverted ? 'text-canvas/60' : 'text-ink-subtle',
        )}
      >
        by
        <img src={kosoLogo} alt="Koso" className={cx('w-auto', mark, inverted ? 'invert' : 'opacity-80')} />
      </span>
    </Link>
  );
}

/** `01 ── CAPABILITIES`. Ordinal, hairline, label, all in mono. */
export function Eyebrow({
  n,
  center = false,
  className,
  children,
}: {
  n: string;
  center?: boolean;
  className?: string;
  children: ReactNode;
}) {
  return (
    <p className={cx('eyebrow mb-5', center && 'justify-center', className)}>
      <span className="font-bold">{n}</span>
      <span className="h-px w-8 bg-current opacity-40" aria-hidden="true" />
      {children}
    </p>
  );
}

/** `/01`, `/02`: the ordinal that indexes list items, steps and cards. */
export function Ordinal({ n, className }: { n: number; className?: string }) {
  return (
    <span className={cx('font-mono text-[10px] tabular-nums opacity-50', className)}>
      /{String(n).padStart(2, '0')}
    </span>
  );
}

/** The live-state chip: periwinkle, mono, a dot that pulses because the state is true now. */
export function StatusPill({
  children,
  inverted = false,
  className,
}: {
  children: ReactNode;
  /** For use inside an ink section. */
  inverted?: boolean;
  className?: string;
}) {
  return (
    <div className={cx('chip', inverted ? 'bg-canvas/10 text-canvas' : 'bg-peri text-ink', className)}>
      <span
        className={cx('h-2 w-2 animate-pulse rounded-full', inverted ? 'bg-lime' : 'bg-ink')}
        aria-hidden="true"
      />
      {children}
    </div>
  );
}
